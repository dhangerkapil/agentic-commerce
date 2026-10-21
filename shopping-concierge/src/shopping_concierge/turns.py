"""A durable record of which shopper a turn belonged to, and where its trace is.

## Why this exists

:func:`telemetry.owns_turn` answers "is this turn yours" from two tiers, and both of them
are *process-local*: the ``_recent`` deque lives in one interpreter, and ``event_log()``
reads a JSONL file under ``AC_TELEMETRY_DIR`` on the container's own filesystem. Neither
is shared with another replica, and the hosted deployment mounts no volume, so neither
survives a restart either.

With one replica that is invisible -- every request reaches the process holding the state.
With two it is a coin toss. Measured on 2026-09-30 against the deployed release, asking
``GET /api/turn/{id}/trace`` eight times about one unchanged turn id: shopping answered
found five times and not-found three, travel four and four. The same question about the
same id, seconds apart, with two different answers.

The consequence that outlives the request is in the annotation corpus. A rating whose turn
cannot be shown to belong to the caller is recorded with its correlation dropped -- by
design, because an unverifiable id must not become a join key -- so a shopper rating the
reply in front of them got ``correlated: false`` and an empty ``turnId`` roughly half the
time, purely according to which replica took the POST. ``summary``, ``agreement`` and
``regressions`` all join ratings to turns on that field, so the rating survived and its
connection to what was being rated did not.

This module gives the question a third tier that is neither process-local nor ephemeral.

## Why the ``sessions`` container

``sessions`` already holds three kinds of document distinguished by id prefix -- ``thr-``
for the conversation thread pointer, ``ses-`` for the offer cache, ``ctx-`` for the
carried need -- all partitioned by ``/userId`` and all point-read on the shopper's own
partition. A fourth kind is the established pattern here rather than a new one, and it
needs no container that does not already exist.

## Why a point read, and not a query

The id is ``trn-<turn_id>`` inside **the caller's own partition**. A turn belonging to
somebody else is not in that partition, so the read misses -- exactly as it misses for a
turn id that was never real. The indistinguishability that :func:`telemetry.owns_turn` and
``GET /api/turn/{id}/trace`` are carefully built around therefore comes from the shape of
the lookup rather than from remembering to enforce it. A cross-partition query on
``turnId`` would have to re-establish it, and would be the obvious thing to write.

## Why the write happens at the start of the turn

:func:`telemetry.bind_trace` is the first moment all five values exist at once. Writing
there rather than at completion also means a turn that ends early -- rejected input, a
tool that raised -- is still attributable to the shopper who asked for it. Those are
turns people rate, and often the ones worth rating.

## What this does not make durable

The turn's *events*. ``GET /api/turn/{id}/trace`` returns the whole record stream, which
lives in the ring buffer and the local log, and persisting every event to make a panel
work across replicas is a different and much larger change. That endpoint stays honest
about it -- its 404 says "in this process" -- and Application Insights holds the exported
copy, correlated on the trace id this module now keeps.
"""

from __future__ import annotations

import time
from typing import Any

from . import store, telemetry

#: One day, matching ``conversation.TTL_SECONDS``. The window a rating can arrive in and
#: still land on its turn is the window this document has to outlive, and the conversation
#: thread it belongs to expires on the same clock: a turn whose thread is gone is not one
#: anybody is still looking at.
TTL_SECONDS = 86_400


def _doc_id(turn_id: str) -> str:
    return f"trn-{turn_id}"


async def remember(ctx: Any) -> None:
    """Record that ``ctx.user_id`` owns ``ctx.turn_id``, and where its trace is.

    Never raises. A turn must not fail because its ownership note could not be written;
    the cost of the failure is that a later rating falls back to the process-local tiers
    and may lose its correlation, which is the behaviour this module exists to improve
    rather than a behaviour it introduces.
    """
    turn_id = str(getattr(ctx, "turn_id", "") or "")
    user_id = str(getattr(ctx, "user_id", "") or "")
    if not turn_id or not user_id:
        # Both halves are the key. A blank user id would write the note into whatever
        # partition the store defaults to, and a blank turn id would collide every turn
        # onto one document -- each of which reads, later, as somebody owning turns they
        # never took.
        return
    try:
        await store.upsert(
            "sessions",
            {
                "id": _doc_id(turn_id),
                "userId": user_id,
                "turnId": turn_id,
                "sessionId": str(getattr(ctx, "session_id", "") or ""),
                "traceId": str(getattr(ctx, "trace_id", "") or ""),
                "spanId": str(getattr(ctx, "span_id", "") or ""),
                "createdAt": time.time(),
                "ttl": TTL_SECONDS,
            },
        )
    except Exception as exc:  # noqa: BLE001 - see docstring
        telemetry.guardrail_event(
            "turn_note_failed",
            action="degraded",
            detail=f"{type(exc).__name__}: {exc}",
            session_id=str(getattr(ctx, "session_id", "") or ""),
            # Not ownership evidence, and says so at the point of emission rather than
            # relying on the classifier downstream. This row carries a (user_id, turn_id)
            # pair it was handed by the turn it failed to record, which is the one shape
            # ``is_ownership_evidence`` exists to keep out of the vouching path.
            ownership_evidence=False,
        )


async def _note(turn_id: str, owner: str) -> dict[str, Any] | None:
    """The stored note, or ``None``. Never raises; a store failure is not a denial."""
    if not turn_id or not owner:
        # The same fail-closed bound ``telemetry.owns_turn`` takes, for the same reason:
        # an unbound read is the defect this path guards, and a blank id must not become
        # a lookup that matches whatever happens to be there.
        return None
    try:
        return await store.read("sessions", _doc_id(turn_id), owner)
    except Exception:  # noqa: BLE001
        # A failed read is "this tier could not answer", not "the turn is not yours".
        # Returning False from here on a transient error would drop the correlation of a
        # rating whose turn is perfectly well recorded, and do it silently.
        return None


async def owns(turn_id: str, *, owner: str) -> bool:
    """Whether ``owner`` took ``turn_id``, from memory, then the log, then the store.

    Tiers in cost order, and the cheap ones are unchanged: the overwhelmingly common
    case is somebody rating the reply in front of them on the replica that produced it,
    which the in-memory tail answers without leaving the process. The store is consulted
    only when the local tiers miss -- a rating filed after a restart, or one that landed
    on a different replica than the turn did.
    """
    if telemetry.owns_turn(turn_id, owner=owner):
        return True
    return await _note(turn_id, owner) is not None


async def trace_ids(turn_id: str, *, owner: str) -> tuple[str, str]:
    """``(trace_id, span_id)`` for a turn this caller owns, or two empty strings.

    Both must be present to be worth returning. A trace id without a span id cannot
    place an annotation on anything, and handing back a half-resolved pair would put a
    correlation id on a row whose span reference is blank -- which reads downstream as a
    correlated rating and is not one.
    """
    trace_id, span_id = telemetry.turn_trace_ids(turn_id, owner=owner)
    if trace_id and span_id:
        return trace_id, span_id
    note = await _note(turn_id, owner)
    if not note:
        return "", ""
    stored_trace = str(note.get("traceId") or "")
    stored_span = str(note.get("spanId") or "")
    if stored_trace and stored_span:
        return stored_trace, stored_span
    # A turn that ran with no exporter configured has a note and no ids in it -- the
    # offline demo default. That is a turn the caller owns and cannot annotate onto a
    # span, which is precisely why `owns` is asked separately from this.
    return "", ""
