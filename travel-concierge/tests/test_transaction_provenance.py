"""A booking from another conversation must not read as this conversation's.

`get_booking` is owner-scoped on purpose — a traveller asking "what did I book for March?"
expects an answer even in a conversation that did not do the booking. The cost of that
choice is that the reply mixes conversations, and for a while it mixed them silently: every
field the caller received described the trip, and none of them described *when it was
agreed*.

Run ``20260930-204439`` is what that cost. Native memory, which is owner-scoped by design,
recalled a booking reference from a session ten hours earlier. The model asked this tool
about it. The tool confirmed it — truthfully, by its own contract — as a ``confirmed``
booking belonging to the traveller. The model then told the traveller the trip in front of
them was already booked, quoted a total for it, and declined to book it. The store held zero
bookings for that conversation; the derived booking id for its itinerary was unused, so the
write would have succeeded had it been attempted.

No component misbehaved. The tool answered the question it was asked, memory remembered what
it is for remembering, and the store was never consulted about the thing that mattered. The
defect was a missing field, and these tests are about that field:

1. A booking from another session is still returned, and is marked as not belonging here.
2. A booking from this session is marked as belonging here.
3. The counts distinguish the two, so "has this conversation booked anything?" is a lookup
   and not an inference.
4. With no session context at all, provenance reads as *unknown*, never as local — the
   unknown case is the one that caused the false claim.

An audit of every owner-scoped ``store.query`` in this solution found two more replies with
the same shape. ``get_trip_state`` already named the right itinerary in aggregate but left the
rows themselves silent, and ``recall_preferences`` returns trip history each row of which
carries a ``status`` — including ``booked`` — with nothing saying which conversation it came
from. Neither is a transaction tool, but both feed the same sentence, so their tests are here
too rather than in a file a reader would have to know to look in.

The two call sites the audit *cleared* are ``_retire_open_holds`` and the offline planner's
``_pending``: both narrow to a single ``itineraryId`` after the owner query, so they are
already per-conversation and there is nothing for a session field to add.
"""

from __future__ import annotations

import pytest

from travel_concierge import store, telemetry
from travel_concierge.tools import booking, itinerary, memory

THIS_SESSION = "ses-current"
OTHER_SESSION = "ses-from-last-week"
TRAVELLER = "traveller-a"


async def _booking(session_id: str, reference: str) -> None:
    """One confirmed booking, owned by TRAVELLER, made in ``session_id``."""
    await store.create(
        "bookings",
        {
            "id": f"bkg-{reference.lower().replace('-', '')}",
            "userId": TRAVELLER,
            "sessionId": session_id,
            "bookingReference": reference,
            "status": "confirmed",
            "destination": "Lisbon",
            "startDate": "2027-03-14",
            "endDate": "2027-03-21",
            "travellers": 2,
            "totalUsd": 1276.14,
            "itineraryId": f"itn-{session_id}",
            "createdAt": "2026-09-30T10:38:17.863857+00:00",
        },
    )


@pytest.fixture
def bound(clean_store):
    # Two bindings, not one. `telemetry.bind_session` carries the conversation;
    # `store.set_current_user` carries the traveller, and it is deliberately a separate
    # ContextVar set by middleware from an authenticated header (`store.py:122`) so that
    # no tool argument can reach it. A test that sets only the first one queries as the
    # demo user and gets an empty result back — which looks exactly like a passing
    # isolation test and is why both are set here.
    telemetry.bind_session(THIS_SESSION, TRAVELLER)
    store.set_current_user(TRAVELLER)
    yield


async def test_a_booking_from_another_conversation_is_flagged_as_such(bound):
    await _booking(OTHER_SESSION, "AC-KCUP3Y")

    result = await booking.get_booking()

    # Still returned: the traveller owns it and may well be asking about it.
    assert result["count"] == 1
    row = result["bookings"][0]
    assert row["booking_reference"] == "AC-KCUP3Y"
    # But not attributable to the conversation in progress.
    assert row["from_this_conversation"] is False
    assert row["session_id"] == OTHER_SESSION
    assert result["bookings_in_this_conversation"] == 0
    assert "earlier conversations" in result["note"]


async def test_a_booking_made_here_is_flagged_as_belonging_here(bound):
    await _booking(THIS_SESSION, "AC-9R9PCL")

    result = await booking.get_booking()

    row = result["bookings"][0]
    assert row["from_this_conversation"] is True
    assert row["session_id"] == THIS_SESSION
    assert result["bookings_in_this_conversation"] == 1
    assert "All listed bookings" in result["note"]


async def test_the_counts_separate_the_two(bound):
    await _booking(OTHER_SESSION, "AC-KCUP3Y")
    await _booking(THIS_SESSION, "AC-9R9PCL")

    result = await booking.get_booking()

    assert result["count"] == 2
    # The question the planner needs answered is not "how many bookings" but "how many
    # of them are this trip", and that is now a field rather than a comparison the
    # caller has to think to make.
    assert result["bookings_in_this_conversation"] == 1
    by_ref = {b["booking_reference"]: b for b in result["bookings"]}
    assert by_ref["AC-KCUP3Y"]["from_this_conversation"] is False
    assert by_ref["AC-9R9PCL"]["from_this_conversation"] is True


async def test_lookup_by_reference_carries_provenance_too(bound):
    """The path that actually failed. The model had the reference before it called."""
    await _booking(OTHER_SESSION, "AC-KCUP3Y")

    result = await booking.get_booking("AC-KCUP3Y")

    assert result["count"] == 1
    assert result["bookings"][0]["from_this_conversation"] is False
    assert result["bookings_in_this_conversation"] == 0


async def test_absent_session_context_reads_as_not_local(clean_store):
    """Unknown provenance must not default to "this conversation".

    A tool call made outside a bound session has no way to know where a booking came
    from. Reporting that as ``from_this_conversation=True`` would reintroduce exactly
    the false claim this field exists to prevent, and it would do it in the case
    hardest to notice, because there is no second session to compare against.
    """
    telemetry.bind_session("", TRAVELLER)
    store.set_current_user(TRAVELLER)
    ctx_session = telemetry.current_context().session_id
    # `bind_session` degrades an empty id to a stable `anon-` pseudo-session rather than
    # leaving it blank, so the booking below genuinely belongs to a different one.
    assert ctx_session.startswith("anon-")

    await _booking(OTHER_SESSION, "AC-KCUP3Y")

    result = await booking.get_booking()

    assert result["bookings"][0]["from_this_conversation"] is False
    assert result["bookings_in_this_conversation"] == 0


# ---------------------------------------------------------------------------------
# The two replies the audit found with the same shape
# ---------------------------------------------------------------------------------


async def _itinerary(session_id: str, itinerary_id: str, status: str = "draft") -> None:
    """One itinerary owned by TRAVELLER, planned in ``session_id``."""
    await store.create(
        "itineraries",
        {
            "id": itinerary_id,
            "userId": TRAVELLER,
            "sessionId": session_id,
            "title": "Lisbon in spring",
            "status": status,
            "destination_city": "Lisbon",
            "destination_id": "lis",
            "start_date": "2027-03-14",
            "end_date": "2027-03-21",
            "travellers": 2,
            "flights": [],
            "hotels": [],
            "activities": [],
        },
    )


async def test_trip_state_marks_each_row_not_only_the_chosen_one(bound):
    """The aggregate hint was already right; the rows beside it said nothing.

    A model that works down the list rather than cross-referencing ``this_conversation_id``
    is the reader this field is for, and it is the reading that made the booking failure
    possible one tool over.
    """
    await _itinerary(OTHER_SESSION, "itn-older")
    await _itinerary(THIS_SESSION, "itn-here")

    result = await itinerary.get_trip_state()

    assert result["count"] == 2
    by_id = {r["itinerary_id"]: r for r in result["itineraries"]}
    assert by_id["itn-older"]["from_this_conversation"] is False
    assert by_id["itn-here"]["from_this_conversation"] is True
    # And the id named in aggregate is the row flagged true — they are derived from one
    # another now, so they cannot drift apart.
    assert result["this_conversation_id"] == "itn-here"


async def test_trip_state_names_nothing_when_none_of_them_belong_here(bound):
    await _itinerary(OTHER_SESSION, "itn-older")

    result = await itinerary.get_trip_state()

    assert result["itineraries"][0]["from_this_conversation"] is False
    assert result["this_conversation_id"] is None
    assert "None of these belong to this conversation" in result["next"]


async def test_trip_state_will_not_name_a_booked_trip_as_this_conversations_work(bound):
    """``this_conversation_id`` is the trip to *edit*, and a booked trip is not editable.

    Asserted because the guard moved when the flag was added: it used to read the raw
    rows and now reads the summaries, and ``_summarise`` defaults a missing status to
    ``draft`` where the raw row would have given ``None``.
    """
    await _itinerary(THIS_SESSION, "itn-done", status="booked")

    result = await itinerary.get_trip_state()

    assert result["itineraries"][0]["from_this_conversation"] is True
    assert result["this_conversation_id"] is None


async def test_recalled_trip_history_says_which_conversation_each_trip_is_from(bound):
    """History is cross-session on purpose. Each row still has to say so.

    These rows carry a ``status``, and ``status: "booked"`` read without provenance is
    the exact input that produced the false claim in ``get_booking``.
    """
    await _itinerary(OTHER_SESSION, "itn-older", status="booked")
    await _itinerary(THIS_SESSION, "itn-here")

    result = await memory.recall_preferences()

    by_id = {r["itinerary_id"]: r for r in result["recent_trips"]}
    assert by_id["itn-older"]["from_this_conversation"] is False
    assert by_id["itn-older"]["status"] == "booked"
    assert by_id["itn-here"]["from_this_conversation"] is True


async def test_recalled_history_with_no_session_context_is_not_local(clean_store):
    telemetry.bind_session("", TRAVELLER)
    store.set_current_user(TRAVELLER)

    await _itinerary(OTHER_SESSION, "itn-older", status="booked")

    result = await memory.recall_preferences()

    assert result["recent_trips"][0]["from_this_conversation"] is False
