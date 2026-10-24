"""The itinerary: create it, change it, read it back.

This is the artefact the conversation exists to produce, and the reason this is an
agent rather than a search box. It is durable, it is owned by one traveller, and every
line in it came from an offer the server generated.

**Nothing here takes a price as an argument.** Tools take offer ids; the money comes
from :mod:`offercache`. That single rule is what makes the totals in the UI, the
budget check and the booking confirmation the same number by construction.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .. import inventory, offercache, pricing, store, telemetry
from . import ToolError, travel_tool

_KIND_TO_FIELD = {"flight": "flights", "hotel": "hotels", "activity": "activities"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    return f"itn-{uuid.uuid4().hex[:12]}"


async def _load(itinerary_id: str, *, mutable: bool = False) -> dict[str, Any]:
    """Load an itinerary by id. Raises rather than returning ``None``.

    An id belonging to another traveller is unreachable: ``store.read`` is partitioned
    on the traveller bound from the request, so a guessed id reads as missing rather
    than as somebody else's trip.

    ``mutable`` refuses a trip that has already been booked. Reading one is legitimate —
    "what did I book?" — but adding or removing an item changes what the trip contains
    and what it costs, while the booking ledger goes on holding the total the traveller
    actually agreed to. The two records then disagree permanently, and they disagree
    silently: the tool returns success and the itinerary panel simply stops matching the
    confirmation. The refusal lives here rather than in each tool so that an itinerary
    tool added later cannot forget it.

    What ``status`` cannot tell you is in :func:`_refuse_if_booked`.
    """
    doc = await store.read("itineraries", itinerary_id)
    if not doc:
        raise ToolError(
            "itinerary_not_found",
            f"No itinerary {itinerary_id!r} for this traveller.",
            "Call get_trip_state to list the traveller's itineraries, or "
            "create_itinerary to start a new one.",
        )

    if mutable:
        doc = await _refuse_if_booked(doc)
    return doc


async def _refuse_if_booked(doc: dict[str, Any]) -> dict[str, Any]:
    """Refuse to hand out an itinerary for editing when a booking exists for it.

    ``status == "booked"`` is the cheap half of that question and it used to be the
    whole of it. It is a *view* of the bookings container, written one step after the
    booking itself, so there is a window in which the booking exists and the itinerary
    has not been told — a crash, a dropped connection, a container restart between the
    two writes. In that window a trip reading ``draft`` is a trip that has been bought,
    and this guard waved it through.

    What followed was not a lost update but a rewritten one. The traveller removes the
    flight, the edit is accepted, then the original confirmation is retried; recovery
    repairs the itinerary's status and hands back the committed booking, and the trip
    the traveller now sees says ``booked`` over contents nobody agreed to buy. The
    booking row still holds the flight; every screen shows a hotel and no way to get
    there.

    So when the itinerary does not say booked, ask the container that knows. A ledger
    row means this trip is spent: repair it — contents included, see
    :func:`~travel_concierge.tools.booking._reconcile_itinerary` — and refuse the edit
    with the reference, which is the same answer the traveller would have got had the
    itinerary write landed. No ledger row means an ordinary draft, and ordinary drafts
    are the overwhelming majority of calls through here, so the read is the exception.

    A store that cannot answer must not silently become permission: the exception
    propagates, the tool fails loudly, and nothing is edited on the strength of a
    question nobody could answer.
    """
    if doc.get("status") != "booked":
        # Imported here rather than at module scope: ``booking`` imports this module, so
        # the dependency has to run in one direction at import time and the other at call
        # time. The ledger knowledge stays in the ledger's own module; only the chokepoint
        # is here.
        from ..payments import fence
        from .booking import _reconcile_itinerary, booking_document_id

        ledger = await store.read(
            "bookings", booking_document_id(str(doc.get("id") or ""))
        )
        # A fence at the key is not a booking: the trip is still a draft.
        if not ledger or fence.is_fence(ledger):
            return doc
        doc = await _reconcile_itinerary(doc, ledger)

    # Recorded as a guardrail as well as raised, for the reason set out in
    # ``booking.request_booking``: a refusal that is the control working must not be
    # counted as a tool malfunction, and the policy evaluation would never see it if
    # it were only an error.
    telemetry.guardrail_event(
        "booked_itinerary_edit", action="blocked", detail="already_booked",
        itinerary_id=str(doc.get("id") or ""),
    )
    raise ToolError(
        "itinerary_already_booked",
        f"That trip is already booked as {doc.get('bookingReference')}, so its "
        "contents cannot be changed.",
        "Use create_itinerary to plan a separate trip. Changing a booking that has "
        "been made is something the traveller has to take up with support.",
        booking_reference=doc.get("bookingReference"),
    )


async def _save(doc: dict[str, Any], *, if_match: str = "") -> dict[str, Any]:
    """Write an itinerary. With ``if_match``, only if nobody else has written it since.

    Unconditional is right for the first write of a new trip, where there is no version
    to be stale against. Every later write should be conditional, and :func:`_mutate` is
    how they get that without each tool remembering to ask.
    """
    doc["updatedAt"] = _now()
    return await store.upsert("itineraries", doc, if_match=if_match)


#: How many times a conditional write may be re-decided before giving up. The loop is
#: bounded because an unbounded one turns a hot document into a spin, and small because
#: each attempt is a fresh read: if five consecutive reads are each invalidated before
#: the write lands, the contention is not the kind another attempt will clear.
_MUTATE_ATTEMPTS = 5


async def _mutate(
    itinerary_id: str,
    decide: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    mutable: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Read an itinerary, decide what to do with it, and write it back — atomically.

    The bug this exists to prevent is not exotic and is not a Cosmos problem. A model
    that wants a flight *and* a hotel emits both ``add_to_itinerary`` calls in one
    assistant message, the framework runs the batch concurrently, and each call reads the
    same document, appends its own offer and writes the whole thing back. The second
    write erases the first one's item. **Both callers are told they succeeded**, which is
    what makes it so hard to see from the outside: no error, no retry, no log line — just
    a trip that reaches pricing and then ``confirm_booking`` missing something the
    traveller asked for and was shown. That is the shape of the defect found on the
    deployed service: two adds returned ``ok`` and the hotel was simply gone.

    ``decide`` receives a freshly read document. It may raise :class:`ToolError`, may
    mutate the document in place — in which case the mutation is written under the etag
    that document was read at — or may return a result dict, which means "nothing to
    write, hand this back". Returning ``None`` means "write it".

    The retry re-runs ``decide``, not just the write, and that is the whole point. An
    idempotency check, a budget comparison or a "is this already here" test decided
    against a document that has since changed is not a decision worth re-committing; it
    is the stale read that caused the problem, re-applied with more confidence.

    ``mutable`` is passed through to :func:`_load`, so a caller that is allowed to write
    to a booked trip — laying out the days changes nothing anyone was charged for — keeps
    that permission instead of acquiring a refusal by taking the safe write path.

    Returns ``(saved, early)`` where exactly one is not ``None``.
    """
    for attempt in range(_MUTATE_ATTEMPTS):
        doc = await _load(itinerary_id, mutable=mutable)
        etag = str(doc.get("_etag") or "")
        early = decide(doc)
        if early is not None:
            return None, early
        try:
            return await _save(doc, if_match=etag), None
        except store.PreconditionFailed:
            # Somebody else wrote between our read and our write. Their change is in the
            # store and ours is not, which is exactly the situation a re-read fixes.
            if attempt == _MUTATE_ATTEMPTS - 1:
                raise ToolError(
                    "itinerary_busy",
                    "The itinerary was changed by another request while this one was "
                    "being applied, and it kept changing.",
                    "Call get_trip_state to see the current trip, then make the change "
                    "again.",
                    itinerary_id=itinerary_id,
                ) from None
            continue

    # Unreachable: the loop either returns or raises on its last attempt. Present so a
    # future edit to the bound cannot fall out of the bottom returning ``None, None``.
    raise AssertionError("_mutate fell out of its retry loop")


def _summarise(doc: dict[str, Any]) -> dict[str, Any]:
    """The shape the model and the UI both read.

    One function, so a field the agent quotes and a field the traveller sees can never
    diverge. The alternative — the model summarising from its own memory of the tool
    results — is where "your trip comes to $2,100" stops matching the panel next to it.
    ``days`` is the trip's length, which pricing uses; ``schedule`` is the day plan.
    """
    priced = pricing.price_itinerary(doc)
    out = {
        "itinerary_id": doc["id"],
        "title": doc.get("title") or "Untitled trip",
        "status": doc.get("status", "draft"),
        "destination": doc.get("destination_city"),
        "destination_id": doc.get("destination_id"),
        "origin": doc.get("origin_city"),
        "start_date": doc.get("start_date"),
        "end_date": doc.get("end_date"),
        "travellers": doc.get("travellers", 1),
        "days": priced["days"],
        "schedule": _schedule_view(doc),
        "flights": doc.get("flights", []),
        "hotels": doc.get("hotels", []),
        "activities": doc.get("activities", []),
        "item_count": sum(len(doc.get(f, [])) for f in _KIND_TO_FIELD.values()),
        "pricing": priced,
        "budget_usd": doc.get("budget_usd"),
        "notes": doc.get("notes", []),
        "updated_at": doc.get("updatedAt"),
        "simulated": True,
    }
    if doc.get("bookingReference"):
        out["booking_reference"] = doc["bookingReference"]
    return out


# --------------------------------------------------------------------------------
# The day plan
# --------------------------------------------------------------------------------
#
# The plan is the one place an activity gets a day and a time. A search result carries
# the date it was searched for, which says nothing about when the traveller will do it:
# the rehearsal's four Lisbon activities were all searched for the arrival day, and a
# panel that laid them out by that date put two morning tours before the flight left,
# while the reply described the plan the server had actually made. So the plan is
# stored with the itinerary, kept current by every change to its contents, and read by
# the model and the UI from the same field.

#: When each slot starts, in minutes after midnight. The plan places activities on this
#: clock and the UI orders a day by it (``SLOT_AT`` in ``web/src/trip.ts``).
SLOT_START_MIN = {"full-day": 540, "morning": 540, "afternoon": 840, "evening": 1140}
#: Minutes between a flight landing and the first activity that may be scheduled.
LANDING_BUFFER_MIN = 60
_SLOT_ORDER = {"full-day": 0, "morning": 1, "afternoon": 2, "evening": 3}
_HALF_DAY_SLOTS = ("morning", "afternoon", "evening")


def _clock(value: Any) -> int | None:
    """``"11:51"`` as minutes after midnight; ``None`` for anything that is not a time."""
    hours, sep, minutes = str(value or "").partition(":")
    if not sep or not hours.isdigit() or not minutes[:2].isdigit():
        return None
    return int(hours) * 60 + int(minutes[:2])


def _arrival(doc: dict[str, Any], first_day: str) -> tuple[date, int] | None:
    """When the outbound flight lands, as its date and minutes after midnight, if the
    trip says. Counts flights that leave on the trip's first day; one that lands after
    midnight lands on a later date, and that date is the arrival day."""
    arrivals = []
    for flight in doc.get("flights", []):
        depart = _clock(flight.get("depart_time"))
        hours = flight.get("duration_hours")
        if flight.get("depart_date") == first_day and depart is not None and isinstance(hours, (int, float)):
            total = depart + round(float(hours) * 60)
            arrivals.append((date.fromisoformat(first_day) + timedelta(days=total // 1440), total % 1440))
    return min(arrivals) if arrivals else None


def plan_basis(doc: dict[str, Any]) -> str:
    """A digest of everything the day plan depends on. A stored plan is current only
    while it matches the itinerary it is stored with."""
    def ordered(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
        return sorted(rows, key=lambda row: json.dumps(row, default=str))

    basis = {
        "dates": [doc.get("start_date"), doc.get("end_date")],
        "activities": ordered([
            (a.get("offer_id"), a.get("preferred_slot"), a.get("duration_hours"), a.get("rating"))
            for a in doc.get("activities", [])
        ]),
        "flights": ordered([
            (f.get("offer_id"), f.get("depart_date"), f.get("depart_time"), f.get("duration_hours"),
             f.get("return_date"))
            for f in doc.get("flights", [])
        ]),
        "hotels": ordered([
            (h.get("offer_id"), h.get("title"), h.get("check_in"), h.get("check_out"))
            for h in doc.get("hotels", [])
        ]),
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def lay_out_days(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Dated day rows for an itinerary, and the activities that did not fit. Pure.

    Slots activities into morning, afternoon and evening, respecting each one's
    preferred slot, and leaving arrival and departure days lighter. When the outbound
    flight's time is known, the arrival day is the date it lands, which an overnight
    flight moves past the first day: nothing is scheduled before that date, and on it
    nothing starts before the landing with an hour to spare. Otherwise the first day is
    the arrival day, with only its afternoon and evening used.
    """
    days = inventory.date_range(doc["start_date"], doc["end_date"])
    first = days[0].isoformat()
    arrival = _arrival(doc, first)

    # Full-day excursions are placed first. Left to last they never fit, because the
    # half-day activities will have put something in every day by then.
    activities = sorted(
        doc.get("activities", []),
        key=lambda a: (_SLOT_ORDER.get(a.get("preferred_slot", "afternoon"), 2),
                       -float(a.get("rating", 0))),
    )

    # Travel days are constrained by *which* slots are usable, not just how many. A
    # traveller landing in the afternoon cannot do a morning cooking class, and a plan
    # that schedules one is worse than no plan — it looks authoritative and is wrong.
    multi_day = len(days) > 1
    usable: dict[str, set[str]] = {}
    capacity: dict[str, int] = {}
    for i, d in enumerate(days):
        iso = d.isoformat()
        if multi_day and i == len(days) - 1:
            usable[iso], capacity[iso] = {"morning"}, 1
        elif multi_day and i == 0:
            usable[iso], capacity[iso] = {"afternoon", "evening"}, 1
        else:
            usable[iso], capacity[iso] = set(_HALF_DAY_SLOTS), 2
    if arrival is not None:
        # Nothing before the traveller has landed and had time to get anywhere. Days
        # before the landing date are spent travelling. The landing date carries the
        # arrival-day rules wherever it falls: an early landing frees its morning, a late
        # one can leave it empty, and it stays lighter, so no full-day excursion fits it.
        lands_on, lands_at = arrival
        after_landing = {
            slot for slot in _HALF_DAY_SLOTS if SLOT_START_MIN[slot] >= lands_at + LANDING_BUFFER_MIN
        }
        for i, d in enumerate(days):
            iso = d.isoformat()
            if d < lands_on:
                usable[iso], capacity[iso] = set(), 0
            elif d == lands_on:
                last = multi_day and i == len(days) - 1
                usable[iso] = after_landing & ({"morning"} if last else set(_HALF_DAY_SLOTS))
                if multi_day:
                    capacity[iso] = 1

    plan: dict[str, list[dict[str, Any]]] = {d.isoformat(): [] for d in days}
    blocked: set[str] = set()
    unplaced: list[dict[str, Any]] = []
    for act in activities:
        slot = act.get("preferred_slot", "afternoon")
        full_day = slot == "full-day"
        placed = False
        for day in plan:
            if day in blocked:
                continue
            if full_day:
                # Needs an untouched day with the whole day available — so not an
                # arrival or departure day, and nothing scheduled there already.
                if plan[day] or capacity[day] < 2 or "morning" not in usable[day]:
                    continue
                plan[day].append(act)
                blocked.add(day)
                placed = True
                break
            if slot not in usable[day]:
                continue
            if len(plan[day]) >= capacity[day]:
                continue
            if any(p.get("preferred_slot") == slot for p in plan[day]):
                continue
            plan[day].append(act)
            placed = True
            break
        if not placed:
            unplaced.append({
                "offer_id": act.get("offer_id"),
                "title": act.get("title"),
                "slot": slot,
                "reason": (
                    f"no clear day for a full-day excursion in a {len(days)}-day trip"
                    if full_day
                    else f"no free {slot} slot in a {len(days)}-day trip"
                ),
            })

    hotels = doc.get("hotels", [])
    flights = doc.get("flights", [])
    # The day the traveller arrives: the landing date when it is known, otherwise the
    # first day. A flight that lands after the trip's last day makes no day the arrival.
    if arrival is None:
        arrives: str | None = first
    else:
        arrives = arrival[0].isoformat() if arrival[0] <= days[-1] else None
    rows: list[dict[str, Any]] = []
    for i, d in enumerate(days):
        iso = d.isoformat()
        row: dict[str, Any] = {
            "date": iso,
            "day_number": i + 1,
            "activities": [
                {"offer_id": a.get("offer_id"), "title": a.get("title"),
                 "slot": a.get("preferred_slot"), "duration_hours": a.get("duration_hours"),
                 "price_usd": a.get("price_usd")}
                for a in plan[iso]
            ],
            "accommodation": hotels[0].get("title") if hotels else None,
        }
        if iso == arrives and flights:
            row["arrival"] = flights[0].get("title")
        if i == len(days) - 1 and flights:
            row["departure"] = "Return flight" if flights[0].get("return_date") else None
        rows.append(row)
    return rows, unplaced


def _store_day_plan(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Lay the days out and store the plan with the basis it was made from."""
    rows, unplaced = lay_out_days(doc)
    doc["days"] = rows
    doc["day_plan"] = {"basis": plan_basis(doc), "generated_at": _now(), "unplaced": unplaced}
    return rows, unplaced


def _keep_day_plan_current(doc: dict[str, Any]) -> None:
    """After a change to the trip's contents, re-lay a plan that exists, so no panel or
    reply can show an assignment the itinerary no longer has."""
    if isinstance(doc.get("days"), list) and doc.get("start_date") and doc.get("end_date"):
        _store_day_plan(doc)


def _schedule_view(doc: dict[str, Any]) -> dict[str, Any]:
    """The stored day plan, and whether it still describes this itinerary.

    ``not_generated`` when there is none; ``stale`` when the trip has changed since it
    was made by a path that did not re-lay it (a document written before plans were kept
    current, for one). Only a ``current`` plan's assignments are the trip's.
    """
    rows = doc.get("days")
    meta = doc.get("day_plan") or {}
    if not isinstance(rows, list) or not rows:
        return {"status": "not_generated", "generated_at": None, "days": [], "unplaced": []}
    current = bool(meta.get("basis")) and meta.get("basis") == plan_basis(doc)
    return {
        "status": "current" if current else "stale",
        "generated_at": meta.get("generated_at"),
        "days": rows,
        "unplaced": meta.get("unplaced", []),
    }


@travel_tool("itinerary")
async def create_itinerary(
    destination: str,
    start_date: str,
    end_date: str,
    travellers: int = 1,
    origin: str | None = None,
    budget_usd: float | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Start a new trip. Returns the itinerary id used by every later itinerary tool.

    Create the itinerary once the destination and dates are settled, then add offers
    to it. Do not create a second itinerary for the same trip — use
    ``add_to_itinerary`` and ``remove_from_itinerary`` to change an existing one.

    Args:
        destination: City name or three-letter code.
        start_date: First day of the trip, ``YYYY-MM-DD``.
        end_date: Last day of the trip, ``YYYY-MM-DD``.
        travellers: Number of travellers, 1-9.
        origin: Home city, if known. Needed before flights can be added.
        budget_usd: Total budget for the trip, if the traveller stated one.
        title: Short label, e.g. ``"Anniversary in Kyoto"``.
    """
    from .flights import _validate_date

    dest = inventory.destination(destination)
    if not dest:
        raise ToolError("unknown_destination", f"{destination!r} is not in the catalogue.",
                        "Use search_destinations to pick a supported city.")

    start = _validate_date(start_date, "start_date")
    end = _validate_date(end_date, "end_date")
    if end < start:
        raise ToolError("dates_reversed", f"End date {end} is before start date {start}.",
                        "Confirm the travel dates with the traveller.")
    if (end - start).days > 90:
        raise ToolError("trip_too_long", f"A {(end - start).days}-day trip is beyond what "
                        "this inventory plans.", "Split it into separate trips of 90 days or fewer.")

    # As an origin, not a destination. The two catalogues differ, and resolving a
    # departure city against the wrong one does not fail loudly — it stores
    # ``origin_id: None`` and drops the raw string into ``origin_city``. The trip then
    # has no origin at all, so every later flight search falls back to the home city
    # or asks again, for a traveller who already said where they were leaving from.
    origin_dest = inventory.resolve_origin(origin) if origin else None
    doc = {
        "id": _new_id(),
        "userId": store.current_user(),
        "title": title or f"{dest['city']} trip",
        "status": "draft",
        "destination_id": dest["id"],
        "destination_city": dest["city"],
        "destination_country": dest["country"],
        "origin_id": origin_dest["id"] if origin_dest else None,
        "origin_city": origin_dest["city"] if origin_dest else (origin or None),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "travellers": max(1, min(int(travellers or 1), 9)),
        "budget_usd": round(float(budget_usd), 2) if budget_usd else None,
        "flights": [],
        "hotels": [],
        "activities": [],
        "notes": [],
        "createdAt": _now(),
        "updatedAt": _now(),
        "sessionId": telemetry.current_context().session_id,
        "simulated": True,
    }
    saved = await _save(doc)

    telemetry.business_event(
        "itinerary_created",
        itinerary_id=saved["id"],
        destination=dest["id"],
        travellers=doc["travellers"],
        days=(end - start).days + 1,
        has_budget=bool(budget_usd),
    )

    return {
        "itinerary": _summarise(saved),
        "message": f"Created a {(end - start).days + 1}-day itinerary for {dest['city']}.",
        "next": "Search flights, hotels or activities, then add them by offer_id.",
    }


def _refuse_below_turn_limits(offer: dict[str, Any]) -> None:
    """Refuse a hotel that fails a rating floor or nightly cap searched with in this turn.

    The rehearsal that found this: asked for a cheaper hotel "rated at least 8.5", the agent
    searched with that minimum, searched again without it, added a 7/10 hotel and described
    it as 8.5. The traveller cannot relax their own limit in the middle of their own turn, so
    the server holds the agent to it; relaxing it takes a question and a later message.
    """
    limits = offercache.hotel_limits()
    rating = offer.get("guest_rating")
    nightly = offer.get("nightly_usd")
    floor = limits.get("min_rating")
    cap = limits.get("max_nightly_usd")
    if floor is not None and (not isinstance(rating, (int, float)) or rating < floor):
        raise ToolError(
            "hotel_below_requested_minimum",
            f"{offer.get('title')} ({offer.get('offer_id')}) is rated {rating}/10, below the "
            f"minimum of {floor:g} searched with in this turn.",
            "Add a hotel from the search made with that minimum, or tell the traveller none "
            "qualifies and ask whether to relax it. Do not describe this hotel as meeting it.",
            offer_id=offer.get("offer_id"), guest_rating=rating, min_rating=floor,
        )
    if cap is not None and (not isinstance(nightly, (int, float)) or nightly > cap):
        raise ToolError(
            "hotel_above_requested_nightly_cap",
            f"{offer.get('title')} ({offer.get('offer_id')}) costs ${nightly}/night, above the "
            f"cap of ${cap:,.2f} searched with in this turn.",
            "Add a hotel from the search made with that cap, or tell the traveller none "
            "qualifies and ask whether to raise it.",
            offer_id=offer.get("offer_id"), nightly_usd=nightly, max_nightly_usd=cap,
        )


@travel_tool("itinerary")
async def add_to_itinerary(itinerary_id: str, offer_id: str) -> dict[str, Any]:
    """Add a flight, hotel or activity to an itinerary by its offer id.

    The offer must be one returned by a search tool in this conversation. Pass only
    the id — price and details are taken from the offer itself, so there is nothing to
    restate and nothing to get wrong.

    Args:
        itinerary_id: From ``create_itinerary`` or ``get_trip_state``.
        offer_id: The ``offer_id`` of a flight, hotel or activity already shown.
    """
    # Looked up before the document is read, and outside the retry: the offer cache is
    # not the thing being raced, and re-resolving it on every attempt would charge a
    # lookup for somebody else's write. Only the *lookup* is out here — the two refusals
    # it can produce are raised inside ``decide``, below, and the distinction is the
    # point. ``_mutate`` reads the itinerary before it calls ``decide``, so raising here
    # would answer "this trip is already booked, you cannot change it" with "I have never
    # heard of that offer" whenever both are true. The second sentence is about the wrong
    # subject, and it is the one that stops ``booked_itinerary_edit`` being recorded.
    offer = await offercache.resolve(offer_id)
    field = _KIND_TO_FIELD.get(str(offer.get("kind"))) if offer else None

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        if not offer:
            raise ToolError(
                "offer_not_available",
                f"Offer {offer_id!r} was not among the results shown in this conversation.",
                "Run the relevant search tool again and add one of the offer_id values it returns.",
                offer_id=offer_id,
            )
        if not field:
            raise ToolError("unsupported_offer_kind", f"Cannot add an offer of kind {offer.get('kind')!r}.",
                            "Only flights, hotels and activities can be added.")
        if field == "hotels":
            _refuse_below_turn_limits(offer)

        existing = doc.setdefault(field, [])
        if any(item.get("offer_id") == offer_id for item in existing):
            # Idempotent rather than an error. A retried tool call is routine, and an
            # error here would prompt the model to "fix" it by adding a different offer.
            #
            # Re-tested on every attempt rather than once, because losing the race to a
            # call adding *this same offer* is precisely when the answer flips, and the
            # alternative is appending a duplicate on the strength of a stale read.
            return {
                "itinerary": _summarise(doc),
                "message": f"{offer.get('title')} is already in this itinerary.",
                "added": False,
            }

        if field == "flights" and not doc.get("origin_id"):
            # The itinerary may have been created before the traveller said where they
            # are flying from. The first flight added settles it. The offer carries an
            # airport code, and most departure airports belong to hubs rather than to
            # destinations — resolved against destinations alone this backfill simply
            # never fired for them, leaving the trip permanently origin-less.
            origin = inventory.resolve_origin(offer.get("origin", ""))
            if origin:
                doc["origin_id"] = origin["id"]
                doc["origin_city"] = origin["city"]

        existing.append(offer)
        _keep_day_plan_current(doc)
        return None

    saved, early = await _mutate(itinerary_id, decide)
    if early is not None:
        return early
    assert saved is not None and offer is not None
    doc = saved
    summary = _summarise(saved)

    telemetry.business_event(
        "itinerary_item_added",
        itinerary_id=itinerary_id,
        offer_kind=offer.get("kind"),
        offer_id=offer_id,
        price_usd=offer.get("price_usd"),
        item_count=summary["item_count"],
    )

    result: dict[str, Any] = {
        "itinerary": summary,
        "added": True,
        "message": f"Added {offer.get('title')} (${float(offer.get('price_usd', 0)):,.2f}).",
    }

    budget = doc.get("budget_usd")
    if budget:
        # Proactive rather than waiting to be asked. The traveller set a budget; the
        # moment an addition crosses it is the moment they need to know, not the moment
        # they happen to ask for a total.
        check = pricing.check_budget(saved, float(budget))
        result["budget"] = check
        if not check["within_budget"]:
            result["message"] += (
                f" That puts the trip ${abs(check['difference_usd']):,.2f} over the "
                f"${budget:,.0f} budget."
            )
            telemetry.business_event(
                "budget_exceeded", itinerary_id=itinerary_id,
                over_by_usd=abs(check["difference_usd"]), budget_usd=budget,
            )
    return result


@travel_tool("itinerary")
async def remove_from_itinerary(itinerary_id: str, offer_id: str) -> dict[str, Any]:
    """Remove a previously added flight, hotel or activity from an itinerary.

    Args:
        itinerary_id: The itinerary to change.
        offer_id: The ``offer_id`` of the item to remove.
    """
    removed: dict[str, Any] | None = None

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # Rebound on every attempt, not accumulated. A retry re-reads a document where
        # this item may already be gone — removed by whoever won the last round — and the
        # "not in the itinerary" refusal below is then the correct answer rather than a
        # stale one.
        nonlocal removed
        removed = None
        for field in _KIND_TO_FIELD.values():
            items = doc.get(field, [])
            for i, item in enumerate(items):
                if item.get("offer_id") == offer_id:
                    removed = items.pop(i)
                    break
            if removed:
                break

        if not removed:
            raise ToolError(
                "item_not_in_itinerary",
                f"Offer {offer_id!r} is not in itinerary {itinerary_id}.",
                "Call get_trip_state to see what is currently in the itinerary.",
            )
        _keep_day_plan_current(doc)
        return None

    saved, _early = await _mutate(itinerary_id, decide)
    assert saved is not None and removed is not None
    summary = _summarise(saved)
    telemetry.business_event(
        "itinerary_item_removed",
        itinerary_id=itinerary_id, offer_id=offer_id,
        price_usd=removed.get("price_usd"), item_count=summary["item_count"],
    )
    return {
        "itinerary": summary,
        "removed": True,
        "message": f"Removed {removed.get('title')}, saving ${float(removed.get('price_usd', 0)):,.2f}.",
    }


@travel_tool("itinerary")
async def get_trip_state(itinerary_id: str | None = None) -> dict[str, Any]:
    """Read back the current itinerary, or list this traveller's itineraries.

    Call this at the start of a conversation that continues earlier work, and any time
    a total or the contents of the trip is in question. Do not rely on memory of
    earlier tool results — this is the authoritative state.

    Args:
        itinerary_id: A specific itinerary. Omit to list all of this traveller's.
    """
    if itinerary_id:
        doc = await _load(itinerary_id)
        return {"itinerary": _summarise(doc), "count": 1}

    rows = await store.query("itineraries", limit=20)
    if not rows:
        return {
            "count": 0,
            "itineraries": [],
            "message": "This traveller has no itineraries yet.",
            "next": "Use create_itinerary once a destination and dates are agreed.",
        }
    # Deliberately cross-session — this is the tool for picking up earlier work. But
    # "most recent" across every session is a trap: the trip this conversation is
    # actually about may not be the last one the traveller touched, and editing the
    # wrong itinerary is indistinguishable from the tool working. Name the one that
    # belongs here so the choice is informed rather than positional.
    session = telemetry.current_context().session_id
    # Per row as well as in aggregate. Naming the right id below is only useful to a
    # reader who then cross-references it; a reader that works down the list needs each
    # row to say for itself. `get_booking` had the aggregate hint and not the per-row
    # field, and a booking from an older conversation was reported as this trip's.
    # Falsy ``session`` means unknown provenance, which must never read as local.
    summaries = [
        {
            **_summarise(r),
            "from_this_conversation": bool(session) and r.get("sessionId") == session,
        }
        for r in rows
    ]
    # Read from the summaries, not from ``rows`` a second time, so the id named here and
    # the row flagged above can never disagree about which trip belongs to this
    # conversation.
    current = next(
        (s["itinerary_id"] for s in summaries
         if s["from_this_conversation"] and s["status"] != "booked"),
        None,
    )
    return {
        "count": len(summaries),
        "itineraries": summaries,
        "most_recent_id": summaries[0]["itinerary_id"],
        "this_conversation_id": current,
        "next": (
            f"This conversation is planning {current}. Use that id unless the "
            "traveller asks about a different trip."
            if current else
            "None of these belong to this conversation. Confirm which trip the "
            "traveller means before changing one."
        ),
    }


@travel_tool("itinerary")
async def generate_day_plan(itinerary_id: str) -> dict[str, Any]:
    """Lay the itinerary's activities out across the days of the trip.

    Slots activities into morning / afternoon / evening, respecting each one's
    preferred slot and duration, nothing before the outbound flight has landed, and
    leaving arrival and departure days lighter. The plan is stored with the itinerary
    and kept current by later changes; it is what the traveller's day panel shows.
    Returns the plan and any activities that did not fit, with the reason.

    Args:
        itinerary_id: The itinerary to lay out.
    """
    # ``decide`` is re-run from a fresh read whenever the write loses a race, so these
    # are declared out here and rebound on every attempt. What the caller gets back is
    # whatever the winning attempt produced.
    day_rows: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # The whole layout is re-derived on every attempt. It is a pure function of
        # the document, so a retry after losing a race lays the days out over the
        # activities that are actually there now rather than re-committing a plan
        # built from a version somebody else has already replaced.
        nonlocal day_rows, unplaced
        if not doc.get("start_date") or not doc.get("end_date"):
            raise ToolError("no_dates", "This itinerary has no dates to lay out.",
                            "Set the travel dates first.")
        day_rows, unplaced = _store_day_plan(doc)
        return None

    # ``mutable=False`` on purpose. Laying out the days writes to the document but
    # changes nothing the traveller was charged for — the flights, hotels and
    # activities are untouched, so the ledger still describes this trip exactly.
    # "Now that it is booked, plan my days" is one of the more useful things to ask
    # after a confirmation, and refusing it would protect nothing.
    await _mutate(itinerary_id, decide, mutable=False)

    return {
        "itinerary_id": itinerary_id,
        "days": day_rows,
        "planned_activities": sum(len(r["activities"]) for r in day_rows),
        "unplaced_activities": unplaced,
        "message": (
            f"Laid out {sum(len(r['activities']) for r in day_rows)} activities across "
            f"{len(day_rows)} days."
            + (f" {len(unplaced)} did not fit." if unplaced else "")
        ),
    }
