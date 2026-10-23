"""Server-side memory of every offer the traveller has been shown.

## Why this exists

The obvious design for "add that flight to my trip" is a tool that takes the offer's
fields — title, price, times — and writes them into the itinerary. It is also wrong,
and wrong in a way that is invisible until it costs someone money: **it makes the
model the source of truth for a price.** A transcription slip, a helpful rounding, or
an injected instruction in a hotel description and the itinerary carries a number that
no offer ever had. Everything downstream — the budget check, the confirmation total,
the charge — inherits it.

So the tools take an ``offer_id`` and nothing else. The offer body is looked up here,
in state the model cannot write. What the model chooses is *which* offer; what that
offer costs is not up for negotiation.

## Why it is written to Cosmos

An in-process dict would be enough on one replica. It is not enough on a Container App
that scales to two, where the turn that searches and the turn that adds can land on
different instances, and the traveller sees "I don't have that offer" for an offer
they are looking at.

The session document is authoritative for both id lookup and presentation. Each read
refreshes this replica from the traveller's partition; each search merges its new batch
under an etag, rather than replacing another replica's results. Reported failed or
interrupted writes remain local-only, subject to the same caps and one-hour expiry.

When the store is the in-memory fallback, the durable half degrades to the same
process-local dict — correct for a single-process demo, and labelled as such by
``store.health()``.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any

from azure.core.exceptions import AzureError

from . import store, telemetry

#: Offers stay resolvable for this long. Generously longer than the booking
#: confirmation TTL: a traveller returning to a search from twenty minutes ago should
#: still be able to act on it, and the price is re-derived deterministically at pricing
#: time anyway, so a stale entry cannot produce a stale charge.
TTL_SECONDS = 3600

#: Per-session cap. A long exploratory conversation can generate hundreds of offers;
#: without a bound the session document grows until a Cosmos write exceeds the 2 MB
#: item limit and every subsequent turn fails.
MAX_PER_SESSION = 200

_local: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
_batch = 0

#: The strictest hotel limits searched with in each turn, keyed (traveller, session, turn).
#: A traveller cannot relax "rated at least 8.5" in the middle of their own turn, so a hotel
#: added in that turn must meet every limit the agent searched with in it. Turn-scoped and
#: process-local on purpose: a turn runs in one process, and the next turn starts clean.
_turn_hotel_limits: OrderedDict[tuple[str, str, str], dict[str, float]] = OrderedDict()
_TURN_LIMIT_ENTRIES = 512


def note_hotel_limits(*, min_rating: float | None, max_nightly_usd: float | None) -> None:
    """Record the rating floor and nightly cap a hotel search in this turn was asked for."""
    if min_rating is None and max_nightly_usd is None:
        return
    ctx = telemetry.current_context()
    key = (ctx.user_id, ctx.session_id, ctx.turn_id)
    limits = _turn_hotel_limits.setdefault(key, {})
    if min_rating is not None:
        limits["min_rating"] = max(float(min_rating), limits.get("min_rating", float(min_rating)))
    if max_nightly_usd is not None:
        limits["max_nightly_usd"] = min(
            float(max_nightly_usd), limits.get("max_nightly_usd", float(max_nightly_usd)),
        )
    _turn_hotel_limits.move_to_end(key)
    while len(_turn_hotel_limits) > _TURN_LIMIT_ENTRIES:
        _turn_hotel_limits.popitem(last=False)


def hotel_limits() -> dict[str, float]:
    """The strictest hotel limits searched with so far in this turn; empty when none."""
    ctx = telemetry.current_context()
    return dict(_turn_hotel_limits.get((ctx.user_id, ctx.session_id, ctx.turn_id), {}))


def _key(user_id: str, session_id: str, offer_id: str) -> tuple[str, str, str]:
    """Cache key. The traveller id is in it, not only the session.

    Belt and braces, and the braces are the load-bearing half: a request that arrives
    without a session header gets a derived session id (``telemetry.bind_session``),
    and if that derivation ever changed or regressed, a session-only key would let one
    traveller resolve another's offers on the same replica. Keying on the traveller
    makes that impossible regardless of what the session id turns out to be.

    A tuple rather than a joined string, for the reason spelled out at
    ``conversation._key``: none of the three parts is drawn from a bounded alphabet, so
    any separator that can occur inside a value makes the join ambiguous and two
    different traveller/session pairs can land on one key. The tuple cannot collide, and
    it removes the prefix arithmetic the string form needed to take an id back out.
    """
    return (user_id, session_id, offer_id)


def _owned_by(key: tuple[str, str, str], user_id: str, session_id: str) -> bool:
    """Is this cache entry this traveller's, in this session? Compared exactly."""
    return key[0] == user_id and key[1] == session_id


def _find_folded(user_id: str, session_id: str, offer_id: str) -> dict[str, Any] | None:
    """The same offer id typed in a different case, within this traveller's session.

    An offer id is printed for a person to read back, and a person who retypes rather
    than pastes will not reproduce ``ht-LIS-TR1-1112`` exactly. Refusing that with "that
    offer was never shown in this conversation" is both wrong and unfalsifiable from the
    traveller's side -- they are looking at it on screen.

    A scan rather than a second set of folded keys, so there is still exactly one entry
    per offer: duplicating keys would make :func:`shown` return every offer twice and
    quietly halve the effective cap. The scan is bounded by the same cap and only runs on
    a miss, so the cost lands on the rare path.

    Note what is *not* relaxed: the traveller and the session are still compared
    exactly. Case folding is a courtesy about how an id was typed, not about whose
    offers are reachable.
    """
    wanted = offer_id.casefold()
    now = time.time()
    for key, entry in _local.items():
        if not _owned_by(key, user_id, session_id) or entry.get("_expires", 0) < now:
            continue
        if key[2].casefold() == wanted:
            return entry
    return None


def _prune() -> None:
    now = time.time()
    stale = [k for k, v in _local.items() if v.get("_expires", 0) < now]
    for k in stale:
        _local.pop(k, None)
    while len(_local) > MAX_PER_SESSION * 4:
        _local.popitem(last=False)


async def remember(offers: list[dict[str, Any]], *, kind: str) -> None:
    """Record every offer just shown, so it can be resolved by id later."""
    global _batch
    if not offers:
        return
    ctx = telemetry.current_context()
    now = time.time()
    _batch += 1
    incoming: dict[str, dict[str, Any]] = {}

    for rank, offer in enumerate(offers):
        offer_id = str(offer.get("offer_id", ""))
        if not offer_id:
            continue
        entry = dict(offer)
        entry["kind"] = entry.get("kind", kind)
        entry["_expires"] = now + TTL_SECONDS
        entry["_batch"] = _batch
        entry["_rank"] = rank
        entry["_unpersisted"] = True
        incoming[offer_id] = entry
        key = _key(ctx.user_id, ctx.session_id, offer_id)
        _local[key] = entry
        _local.move_to_end(key)
    _prune()

    if incoming:
        await _persist(ctx.session_id, ctx.user_id, incoming)


async def resolve(offer_id: str) -> dict[str, Any] | None:
    """Look up one offer the traveller has been shown in this session.

    Returns ``None`` for an id that was never offered — which is the case worth
    catching: a model that hallucinates an offer id gets a clean miss here rather than
    a plausible-looking itinerary line.
    """
    if not offer_id or not isinstance(offer_id, str):
        return None
    ctx = telemetry.current_context()
    await _refresh(ctx.session_id, ctx.user_id)
    key = _key(ctx.user_id, ctx.session_id, offer_id)

    entry = _local.get(key)
    if entry and entry.get("_expires", 0) >= time.time():
        return {k: v for k, v in entry.items() if not k.startswith("_")}

    entry = _find_folded(ctx.user_id, ctx.session_id, offer_id)
    if entry:
        return {k: v for k, v in entry.items() if not k.startswith("_")}

    return None


async def shown(session_id: str | None = None) -> list[dict[str, Any]]:
    """Everything offered in this session, newest first. Used by the UI and by KPIs."""
    ctx = telemetry.current_context()
    wanted = session_id or ctx.session_id
    await _refresh(wanted, ctx.user_id)
    now = time.time()
    return [
        {k: v for k, v in entry.items() if not k.startswith("_")}
        for key, entry in reversed(_local.items())
        if _owned_by(key, ctx.user_id, wanted) and entry.get("_expires", 0) >= now
    ]


def _session_doc_id(session_id: str) -> str:
    return f"ses-{session_id}"


def _live_offers(doc: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    now = time.time()
    return {
        offer_id: entry for offer_id, entry in ((doc or {}).get("offers") or {}).items()
        if float(entry.get("_expires", 0)) >= now
    }


def _bounded(offers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    ordered = sorted(
        offers.items(),
        key=lambda item: (int(item[1].get("_batch", 0)), int(item[1].get("_rank", 0))),
    )
    return dict(ordered[-MAX_PER_SESSION:])


def _cache(session_id: str, user_id: str, offers: dict[str, dict[str, Any]]) -> None:
    global _batch
    now = time.time()
    pending = {
        key[2]: entry for key, entry in _local.items()
        if _owned_by(key, user_id, session_id)
        and entry.get("_unpersisted") and entry.get("_expires", 0) >= now
    }
    visible = _bounded({**offers, **pending})
    for key in list(_local):
        if _owned_by(key, user_id, session_id):
            _local.pop(key)
    for offer_id, entry in visible.items():
        _local[_key(user_id, session_id, offer_id)] = entry
        _batch = max(_batch, int(entry.get("_batch", 0)))
    _prune()


async def _refresh(session_id: str, user_id: str) -> None:
    doc = await store.read("sessions", _session_doc_id(session_id), user_id)
    _cache(session_id, user_id, _live_offers(doc))


async def _persist(
    session_id: str, user_id: str, incoming: dict[str, dict[str, Any]],
) -> None:
    """Write the session's offer set through to the store.

    Failures here are logged and swallowed. A persistence problem must not fail the
    search the traveller asked for — the in-process copy still serves this replica, and
    the degradation (an add landing on a cold replica fails with "search again") is
    recoverable, whereas a failed search is not.
    """
    global _batch
    try:
        for _ in range(3):
            current = await store.read("sessions", _session_doc_id(session_id), user_id)
            offers = _live_offers(current)
            _batch = max(_batch, max(
                (int(entry.get("_batch", 0)) for entry in offers.values()), default=0,
            ) + 1)
            now = time.time()
            for offer_id, entry in incoming.items():
                entry["_batch"] = _batch
                if entry["_expires"] >= now:
                    offers[offer_id] = {
                        key: value for key, value in entry.items() if key != "_unpersisted"
                    }
            offers = _bounded(offers)
            doc = {
                "id": _session_doc_id(session_id),
                "userId": user_id,
                "sessionId": session_id,
                "offers": offers,
                "updatedAt": now,
                "ttl": TTL_SECONDS * 2,
            }
            if current is None:
                if not await store.create("sessions", doc):
                    continue
            else:
                etag = str(current.get("_etag") or "")
                if not etag:
                    raise RuntimeError("The stored offer cache has no etag")
                try:
                    await store.upsert("sessions", doc, if_match=etag)
                except store.PreconditionFailed:
                    continue
            for offer_id, entry in incoming.items():
                key = _key(user_id, session_id, offer_id)
                # A newer in-flight search may already own the same local key.
                if _local.get(key) is entry:
                    _local.pop(key)
            _cache(session_id, user_id, offers)
            return
        raise store.PreconditionFailed("The offer cache changed on all three write attempts")
    except asyncio.CancelledError:
        telemetry.guardrail_event(
            "offer_cache_persist_failed",
            action="interrupted",
            detail="Cache persistence was cancelled; no durable outcome is confirmed.",
            session_id=session_id,
        )
        raise
    except (AzureError, OSError, RuntimeError, store.PreconditionFailed) as exc:
        telemetry.guardrail_event(
            "offer_cache_persist_failed",
            action="degraded",
            detail=f"{type(exc).__name__}: {exc}",
            session_id=session_id,
        )


def reset() -> None:
    """Drop the process-local cache. Test-support only."""
    global _batch
    _local.clear()
    _turn_hotel_limits.clear()
    _batch = 0
