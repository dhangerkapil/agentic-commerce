"""Where a conversation lives between turns.

## The problem this solves

The planner holds one framework ``AgentSession`` per conversation in a process-local
dict. With no external history provider configured, that session object *is* the
history — the framework attaches an in-memory provider and stores the messages as state
on it. So the thread exists for exactly as long as the Python process does.

The deployment this ships to is ``minReplicas: 0, maxReplicas: 3`` with no session
affinity (``infra/main.bicep``). Both halves of that are fatal to a process-local
thread:

* **Scale to zero.** The shopper compares three laptops, goes to check their bank
  balance, comes back and says "order the second one". The replica that knew what the
  second one was has been reclaimed. A brand-new process answers, with an empty
  session, and the two-step checkout gate is being asked to confirm something it has
  never seen.
* **Three replicas, round-robin.** The turn that compares and the turn that confirms
  land on different instances more often than not. Same outcome, without the errand.

This is the identical failure ``offercache`` was written for, one layer up: that module
makes the *products* resolvable across replicas, and this one makes the *conversation*
they were compared in resumable. Neither is sufficient alone — a product the shopper
can resolve by id is no use if "the second one" has no antecedent.

## Why this stores a pointer and not the conversation

The obvious implementation is a ``HistoryProvider`` subclass that writes the message
list into Cosmos. It would work, and it would quietly reverse a retention decision
recorded at ``store.py`` on the ``sessions`` container: *nothing in this system stores
what was said.* The event log records what the agent **did** — which is why
``judge.py`` scores traces rather than conversations, and why a shopper's cart is
durable while their words are not.

There is a way to keep both properties. The Responses API this agent runs on can hold
the thread server-side: pass ``store=True`` and the service returns a conversation id,
which the framework writes onto :attr:`AgentSession.service_session_id`. Handing that
id back on the next turn resumes the same thread. So the only thing that has to survive
a replica change is **one opaque string** — not a transcript, not a message array, not
anything that has to be truncated, redacted, or size-capped before it is safe to write.

That is what this module persists. What the shopper said stays where it already was;
this records only *where to go on asking*.

The second-order benefits are not incidental. There is no 2 MB item limit to design
around, so no eviction policy and no "the oldest turns were dropped" behaviour to
explain. There is nothing here a subject-access request or a deletion request has to
reach into, beyond the pointer itself. And a leaked session document discloses an
identifier, not a conversation — which in a retail flow would carry sizes, addresses,
gift recipients and everything else a person mentions while shopping.

## When the service does not co-operate

A pointer is only as good as the thread it names. If the service declines to store the
conversation, no id comes back, nothing is written here, and continuity silently
reverts to process-local — which is the original bug wearing the fix's clothes. So the
absence of an id is reported (``conversation_not_durable``) rather than treated as
normal, and :func:`remember` refusing to write an empty pointer is a deliberate
non-decision rather than an oversight.

When the store is the in-memory fallback, the durable half degrades to the same
process-local dict — correct for a single-process demo, and labelled as such by
``store.health()``.
"""

from __future__ import annotations

import time
from typing import Any

from . import store, telemetry

#: How long a thread pointer stays resumable.
#:
#: A day, because that is the unit a considered purchase is actually measured in:
#: someone shortlists over lunch and decides after work. The offer cache's hour is the
#: right number for a *price* -- which goes stale -- and the wrong one for a
#: conversation, which does not.
#:
#: The ceiling that matters is not this one. The pointer must expire no later than the
#: server-side thread it names, or resuming produces a "no such conversation" error
#: instead of history. The service's own retention is measured in weeks, so a day sits
#: comfortably inside it; if that ever inverts, the stale-pointer path below is what
#: catches it, and it recovers rather than failing the turn.
TTL_SECONDS = 86_400

#: Process-local view of the durable pointers. A cache of the durable half, never the
#: source of truth -- the same direction ``offercache`` establishes, and for the same
#: reason: a cold replica must be able to rebuild this from the store, and never the
#: other way round.
#:
#: What it saves is the *write*. :func:`remember` skips an upsert for a pointer already
#: known to be durable, which is every turn after the first. It saves no reads: the two
#: functions that consult the store both have reasons not to trust this, given in their
#: docstrings, and a cache that answered either of them would be a way to resume a
#: thread the shopper has already ended.
_local: dict[tuple[str, str], str] = {}


def _key(user_id: str, session_id: str) -> tuple[str, str]:
    """Cache key. The shopper id is in it, not only the session.

    Same reasoning as ``offercache._key``, and the consequence here is worse. Session
    ids are supplied by the client, and nothing stops two shoppers presenting the same
    one. Keyed on the session alone, the second shopper resumes the first one's
    *conversation* -- not a list of products they could have searched for themselves,
    but the actual thread, including whatever they said in it.

    A tuple rather than a joined string, because neither half is drawn from a bounded
    alphabet: session ids arrive from the client and shopper ids are opaque subject
    strings from the token. Any separator that can occur inside a value makes the join
    ambiguous -- with ``::``, shopper ``u::x`` in session ``s`` and shopper ``u`` in
    session ``x::s`` produce one key, and the second is handed the first's pointer out
    of this cache with no partitioned read in the way. The pair cannot collide, and
    nothing has to be escaped or validated for that to keep being true.
    """
    return (user_id, session_id)


def _doc_id(session_id: str) -> str:
    """The document this session's pointer lives in.

    Deliberately its own id. The ``sessions`` container already holds two per-session
    documents -- ``ses-`` for the offer cache and ``ctx-`` for the carried need -- and
    both persist by upserting their whole view of the document; so does this one.
    Sharing an id would mean each write silently discarded the others' fields, and the
    symptom -- a thread pointer that disappears whenever a search happens to run after
    it -- would look like a Cosmos problem rather than a two-writers problem.

    Separate ids, same container, same partition key. Nothing is lost by it: all three
    are point-reads on the shopper's own partition.
    """
    return f"thr-{session_id}"


async def _read_doc(session_id: str, user_id: str) -> dict[str, Any] | None:
    """The stored document for this conversation, or ``None`` if there is not one.

    ``None`` covers both "no document" and "the store could not be read". Both callers
    below treat those the same, and neither can be repaired by asking again on this
    turn. The failure is reported here rather than at each call site because both
    callers fail for the same reason -- the store -- and one operator move fixes it, so
    one guardrail name covers it honestly.

    The read is partitioned on the shopper, so another shopper's document is not
    reachable from here even if its id were known.
    """
    try:
        doc = await store.read("sessions", _doc_id(session_id), user_id)
    except Exception as exc:  # noqa: BLE001 - see docstring
        telemetry.guardrail_event(
            "conversation_resume_failed",
            action="degraded",
            detail=f"{type(exc).__name__}: {exc}",
            session_id=session_id,
        )
        return None
    return doc or None


async def resume(session_id: str, user_id: str) -> str:
    """The service-side conversation id for this thread, or ``""`` if there is none.

    ``""`` is the honest answer to four different questions -- no thread was ever
    started, the pointer expired, the shopper ended the conversation, or the store
    cannot be reached -- and the caller does the same thing for all four: start a new
    thread. There is no useful distinction to draw, because none of them can be repaired
    by asking again.
    """
    if not session_id:
        return ""

    # Deliberately not served from ``_local``. This is called only when the planner has
    # no live session for the conversation, which is exactly when a local pointer is
    # least trustworthy: the durable copy may have been ended or replaced by another
    # replica since this process last wrote it. The read is unavoidable on this path
    # anyway, so answering from cache would buy nothing and could resume a thread the
    # shopper has already asked to end.
    doc = await _read_doc(session_id, user_id)
    if doc is None or doc.get("reset"):
        return ""

    pointer = str(doc.get("serviceSessionId") or "")
    if not pointer:
        return ""
    _local[_key(user_id, session_id)] = pointer
    return pointer


async def stale(session_id: str, user_id: str, held: str) -> bool:
    """Has the thread this replica is holding been overtaken, or ended, elsewhere?

    Asked once per turn by a planner that already has a live session, because that is
    the one path nothing else reaches. A warm process never calls :func:`resume` -- it
    has the session in memory and goes straight to the model -- so whatever happened on
    the other two replicas since its last turn is invisible to it.

    The question asked is *"is this still the current thread"*, not *"was it reset"*,
    and the difference is the whole point. A reset marker is not durable evidence: the
    very next turn on the replica that served the reset writes a pointer for the new
    thread over it, and from then on the document looks entirely ordinary again. A
    replica still holding the pre-reset thread would read that, see nothing wrong, and
    carry on in the conversation the shopper ended -- the reset working for exactly as
    long as nobody used it.

    Comparing pointers needs no marker to survive, and it closes a second case that a
    marker never covered. On the Responses path the pointer is a *response* id that
    changes every turn (``previous_response_id`` chaining), so a warm session goes stale
    the moment any other replica answers: A asks, B answers, A asks again from its own
    last response, and B's turn is simply missing from the history. Same check, same
    repair -- pick the thread back up where it actually is.

    ``True`` means only "stop using what you are holding". The caller re-opens through
    :func:`resume`, which is what decides between adopting the current pointer and
    starting fresh; this function does not need to distinguish them.

    ``False`` for a document that is absent or unreadable, and for one whose pointer is
    empty -- the conservative answer in all three cases. Absence means the pointer was
    never written or has expired, neither of which says anything about the live thread
    this process is holding, and a store that cannot be read must not be able to destroy
    a working conversation by failing.

    It costs one point-read per turn, on the shopper's own partition, in front of a turn
    that is about to make a model call. That is the price of a reset meaning what it
    says and of three replicas sharing one conversation, and it is not a close call.
    """
    if not session_id:
        return False
    doc = await _read_doc(session_id, user_id)
    if doc is None:
        return False
    if not doc.get("reset"):
        pointer = str(doc.get("serviceSessionId") or "")
        if not pointer or pointer == held:
            return False
    # The durable copy has contradicted this process. Whatever is cached here describes
    # a thread that is no longer the one to use, so it goes with it -- otherwise
    # :func:`remember` would suppress the write that records where the turn really ran.
    _local.pop(_key(user_id, session_id), None)
    return True


async def remember(session_id: str, user_id: str, service_session_id: str) -> None:
    """Record where this conversation is being held, so another replica can find it.

    An empty ``service_session_id`` is not written. It is not a pointer to an empty
    thread -- it is the absence of a pointer, and storing it would overwrite a good one
    from an earlier turn with a value that resolves to nothing. It is also the one
    outcome that must not pass quietly: it means the service did not keep the
    conversation, so continuity has silently reverted to whatever this process happens
    to remember, and the next replica to answer will have lost the thread. Reporting it
    is the difference between a fix and the appearance of one.

    Failures are reported and swallowed. The turn the shopper asked for has already
    succeeded by the time this runs; failing it now to report a bookkeeping problem
    would turn a degraded next turn into a broken current one.
    """
    if not session_id:
        return
    if not service_session_id:
        telemetry.guardrail_event(
            "conversation_not_durable",
            action="degraded",
            detail="the service returned no conversation id; this thread is "
                   "process-local and will not survive a replica change",
            session_id=session_id,
        )
        return
    key = _key(user_id, session_id)
    if _local.get(key) == service_session_id:
        # Already known durable. The framework hands back the same id every turn on a
        # conversation-style thread, so writing it again each time costs a request unit
        # per turn to store a value that is already there.
        return

    try:
        await store.upsert(
            "sessions",
            {
                "id": _doc_id(session_id),
                "userId": user_id,
                "sessionId": session_id,
                # The whole payload. Named for what it is rather than "conversation",
                # so nobody reading a stored document has to wonder whether the text is
                # in here somewhere.
                "serviceSessionId": service_session_id,
                "updatedAt": time.time(),
                "ttl": TTL_SECONDS,
            },
        )
    except Exception as exc:  # noqa: BLE001 - see docstring
        # Not cached, and any earlier value dropped. The cache asserts only what this
        # process has confirmed durable, and marking a failed write as durable would be
        # the expensive kind of wrong: the identical pointer on the next turn would
        # match the check above and return early, so one transient failure would cost
        # the conversation permanently rather than for the turn it happened on.
        _local.pop(key, None)
        telemetry.guardrail_event(
            "conversation_persist_failed",
            action="degraded",
            detail=f"{type(exc).__name__}: {exc}",
            session_id=session_id,
        )
        return
    _local[key] = service_session_id


async def forget(session_id: str, user_id: str) -> None:
    """End the conversation -- here, and on every other replica.

    A marker rather than a delete. Deleting ends it only for the replicas that have to
    ask, and a process already holding the session never asks: it has the thread in
    memory and goes straight to the model. "Start over" would appear to work on the
    instance that served it while the shopper's next turn landed on one of the other two
    and carried on where they left off. This is the first thing :func:`stale` reads, and
    it is what reaches a process that was not going to look.

    It also carries a distinction a missing document cannot make: *ended* is not the
    same as *never stored*. A pointer whose write failed, or whose day has passed,
    leaves no document either, and treating that as an ending would throw away a live
    thread on a replica that still has a perfectly good one -- turning a bookkeeping
    failure into a lost conversation.

    The marker is not expected to survive, and nothing depends on it doing so: the next
    turn on any replica replaces it with the new thread's pointer, which :func:`stale`
    reads as the same instruction. What it has to do is cover the window before that
    first turn, when there is no new pointer to compare against yet.

    Failures are reported and swallowed; a reset must not fail on its own cleanup.
    """
    if not session_id:
        return
    _local.pop(_key(user_id, session_id), None)
    try:
        await store.upsert(
            "sessions",
            {
                "id": _doc_id(session_id),
                "userId": user_id,
                "sessionId": session_id,
                "serviceSessionId": "",
                "reset": True,
                "updatedAt": time.time(),
                # The marker has to outlive the pointer it replaces. Expiring first
                # would let a warm replica pick the ended thread back up, which is the
                # failure this function exists to prevent, arriving a day late.
                "ttl": TTL_SECONDS,
            },
        )
    except Exception as exc:  # noqa: BLE001 - a reset must not fail on cleanup
        telemetry.guardrail_event(
            "conversation_forget_failed",
            action="degraded",
            detail=f"{type(exc).__name__}: {exc}",
            session_id=session_id,
        )


def reset() -> None:
    """Drop the process-local pointers. Test-support only."""
    _local.clear()
