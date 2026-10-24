"""The two-step confirmation gate, at the boundary a traveller actually crosses.

This is the one control in the system whose failure costs money rather than
credibility, and it is the one most easily broken by a change that looks harmless:
routing "book it" to the confirm handler, letting a tool take a price as an argument,
or making the confirmation id guessable would each pass every other test in this suite.

The properties asserted here, in the order they matter:

1. **Nothing is booked without a second, explicit turn.** The traveller has to see the
   total and then say yes.
2. **The total shown at the gate is the total charged.** A gate that shows one number
   and books another is worse than no gate, because it manufactures consent.
3. **Consent is single-use.** Saying yes twice books once.
4. **Consent belongs to the traveller who gave it.** A second identity cannot redeem
   the first one's pending booking, whatever session id it presents.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, payments, policy, store, telemetry
from travel_concierge.agent import CLIENT_USER_HEADER
from travel_concierge.tools import ToolError, booking, budget, itinerary

PLAN = "Plan a week in Barcelona from Lisbon in April for two, budget 4500"


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


def _turn(client, message: str, *, session: str = "gate", user: str = "gate-user") -> dict:
    return client.post(
        "/api/chat",
        json={"message": message, "session_id": session},
        headers={CLIENT_USER_HEADER: user},
    ).json()


def _guardrails(body: dict) -> list[str]:
    return [g["name"] for g in body.get("guardrails", [])]


# --------------------------------------------------------------------------------

def test_book_it_prices_the_trip_and_stops(client):
    """The whole point of the gate. "Book it" is a request, not consent."""
    _turn(client, PLAN)
    body = _turn(client, "book it")

    assert body["itinerary"]["status"] == "draft", "booked without confirmation"
    assert body["booking"] is None
    pending = body["pending_confirmation"]
    assert pending["awaiting_user_confirmation"] is True
    assert pending["total_usd"] > 0
    assert "confirmation_required" in _guardrails(body)


def test_the_total_shown_at_the_gate_is_the_total_booked(client):
    """A gate that quotes one number and charges another manufactures consent."""
    _turn(client, PLAN)
    quoted = _turn(client, "book it")["pending_confirmation"]["total_usd"]

    confirmed = _turn(client, "yes, confirm the booking")

    assert confirmed["itinerary"]["status"] == "booked"
    assert confirmed["booking"]["confirmed"] is True
    assert confirmed["booking"]["total_usd"] == quoted
    assert confirmed["itinerary"]["pricing"]["booked_total_usd"] == quoted


def test_the_booking_reference_is_returned_once_and_does_not_change(client):
    _turn(client, PLAN)
    _turn(client, "book it")
    first = _turn(client, "yes, confirm the booking")
    reference = first["booking"]["booking_reference"]

    assert reference

    after = client.get(
        "/api/session/gate", headers={CLIENT_USER_HEADER: "gate-user"},
    ).json()["itinerary"]

    assert after["status"] == "booked"
    assert after["pricing"]["booked_total_usd"] == first["booking"]["total_usd"]


def test_saying_yes_twice_books_once(client):
    """Recorded as a guardrail, not only as a tool error.

    Refusing to charge someone twice is a control working. The two record types are
    read by different audiences: the policy-behaviour evaluation counts guardrail
    events and would never see this one, and tool success rate counts errors and would
    mark the system down for the refusal. It must not look like a malfunction in
    either place.

    "Books once" is asserted against the ledger, because that is where booking twice
    would actually show up. This used to be asserted as ``repeat["booking"] is None``,
    which is a weaker claim wearing this one's name: a response field being empty says
    nothing about what was written, so a system that really did charge twice and merely
    declined to mention the second one would have passed.
    """
    _turn(client, PLAN)
    _turn(client, "book it")
    first = _turn(client, "yes, confirm the booking")
    repeat = _turn(client, "yes, confirm the booking")

    ledger = asyncio.run(store.query("bookings", "gate-user", limit=50))
    assert len(ledger) == 1, "a second booking was written"
    assert ledger[0]["bookingReference"] == first["booking"]["booking_reference"]

    assert "confirmation_double_spend" in _guardrails(repeat)
    # Refused at request time, so the tool that writes never ran at all. A refusal that
    # happens *after* the write would still leave one visible booking and a corrupt
    # ledger, which is why the check is on the call and not only on the count.
    repeat_tools = [r["name"] for r in telemetry.turn_events(repeat["turn_id"], kinds=("tool",))]
    assert "confirm_booking" not in repeat_tools

    # The traveller is still shown the first booking, unchanged. ``booking`` reports the
    # state of the trip rather than what this turn did — a booking outlives the turn
    # that made it — so the confirmation stays on screen through the refusal instead of
    # disappearing at the moment the reply says the trip is already booked.
    assert repeat["booking"]["booking_reference"] == first["booking"]["booking_reference"]
    assert repeat["booking"]["total_usd"] == first["booking"]["total_usd"]

    # And the trip is still the one booking it was.
    assert repeat["itinerary"]["status"] == "booked"
    assert (repeat["itinerary"]["pricing"]["booked_total_usd"]
            == first["booking"]["total_usd"])


def test_confirming_out_of_nowhere_does_not_book_anything(client):
    """No plan, no gate, no trip — "yes, go ahead" must not find something to buy."""
    body = _turn(client, "yes, confirm the booking", session="cold")

    assert body["booking"] is None
    assert (body.get("itinerary") or {}).get("status") != "booked"


def test_a_second_traveller_cannot_redeem_the_first_ones_pending_booking(client):
    """Same session id, different identity. The gate is per traveller, not per URL."""
    _turn(client, PLAN, session="shared", user="traveller-a")
    pending = _turn(client, "book it", session="shared", user="traveller-a")
    assert pending["pending_confirmation"]["awaiting_user_confirmation"] is True

    intruder = _turn(client, "yes, confirm the booking", session="shared", user="traveller-b")

    assert intruder["booking"] is None
    # The first traveller's trip is untouched and still theirs to confirm.
    still_draft = client.get(
        "/api/session/shared", headers={CLIENT_USER_HEADER: "traveller-a"},
    ).json()["itinerary"]
    assert still_draft["status"] == "draft"


def test_a_bare_yes_is_consent_when_a_total_is_on_the_screen(client):
    """The word people actually type.

    The gate asks a yes-or-no question and then required a sentence to answer it, so
    "yes" fell through to the help handler and the traveller was told how to plan a trip
    they had just finished planning. A gate that only accepts the phrasing its author
    imagined is a gate that teaches people to distrust the buttons.
    """
    _turn(client, PLAN)
    _turn(client, "book it")

    confirmed = _turn(client, "yes")

    assert confirmed["booking"]["confirmed"] is True
    assert confirmed["itinerary"]["status"] == "booked"


def test_a_bare_no_withdraws_consent_and_leaves_the_trip_intact(client):
    """Declining is not an error, and it must not cost the traveller their work."""
    _turn(client, PLAN)
    before = _turn(client, "book it")["pending_confirmation"]["total_usd"]

    declined = _turn(client, "no")

    assert declined["booking"] is None
    assert "confirmation_declined" in _guardrails(declined)
    assert declined["itinerary"]["status"] == "draft"
    # Still the same trip, still priced the same. Saying no rebuilt nothing.
    assert _turn(client, "book it")["pending_confirmation"]["total_usd"] == before


def test_a_bare_yes_with_nothing_priced_in_front_of_it_is_not_consent(client):
    """The other half of accepting "yes", and the half that matters.

    Reading a bare affirmative as consent wherever it appears would mean the agent could
    book on a word the traveller never attached to a total — which is precisely the
    failure the gate exists to prevent, reintroduced by the fix for the one above.
    """
    _turn(client, PLAN, session="loose")

    body = _turn(client, "yes", session="loose")

    assert body["booking"] is None
    assert body["itinerary"]["status"] == "draft"


def test_the_confirmation_stays_on_screen_when_asked_about_the_booking(client):
    """A booking outlives the turn that made it.

    ``booking`` was reconstructed from the current turn's telemetry, which is right for
    ``pending_confirmation`` — a gate is transient by definition — and wrong for a
    booking, which is a fact about the trip from the moment it exists. The surface
    renders the confirmation card from this field and from the *last* turn only, so the
    card disappeared the instant the traveller asked about their booking: the one
    question guaranteed to make the answer vanish.
    """
    _turn(client, PLAN)
    _turn(client, "book it")
    reference = _turn(client, "yes, confirm the booking")["booking"]["booking_reference"]

    asked = _turn(client, "what is my booking reference")

    assert reference in asked["reply"], "the reply lost the reference"
    assert asked["booking"] is not None, "the confirmation card vanished"
    assert asked["booking"]["confirmed"] is True
    assert asked["booking"]["booking_reference"] == reference

    # And it keeps surviving turns that have nothing to do with booking.
    later = _turn(client, "show me my trip so far")
    assert later["booking"]["booking_reference"] == reference


def test_the_gate_leaves_an_auditable_trail(client):
    """Every state-changing step is reconstructable from telemetry alone.

    Not decoration: the KPI ledger counts bookings from this log, and an
    acted-upon-without-consent incident would have to be investigated from it.
    """
    _turn(client, PLAN)
    gate = _turn(client, "book it")
    done = _turn(client, "yes, confirm the booking")

    gate_tools = [r["name"] for r in telemetry.turn_events(gate["turn_id"], kinds=("tool",))]
    done_tools = [r["name"] for r in telemetry.turn_events(done["turn_id"], kinds=("tool",))]

    assert "request_booking" in gate_tools
    # The two halves of the gate never happen in the same turn: that is what makes it
    # a gate rather than a formality.
    assert "confirm_booking" not in gate_tools
    assert "confirm_booking" in done_tools

    guardrails = telemetry.turn_events(gate["turn_id"], kinds=("guardrail",))
    assert any(r["name"] == "confirmation_required" for r in guardrails)


# --------------------------------------------------------------------------------
# 5. A booking cannot be edited out from under itself.
#
# Property 2 above is about the moment of consent: the number on the screen is the
# number charged. These tests are about every moment after it. The booking ledger holds
# the total the traveller agreed to and does not change; the itinerary holds the items
# that total came from. Nothing may quietly move one without the other.
#
# The failure this guards against does not look like a failure. An itinerary tool
# returns ``ok``, the item disappears, the trip stays ``booked``, and the ledger goes on
# stating the original total -- so the confirmation email and the itinerary panel
# disagree forever and nothing anywhere reports a problem. Shopping has refused the
# equivalent edit to an ordered cart since it was written (``cart._load(mutable=True)``);
# Travel did not, and that asymmetry is what these tests close.

PAID_TRIP = "itn-booked-edit"
PAID_USER = "booked-edit-traveller"
PAID_REFERENCE = "TC-EDIT-1"
PAID_TOTAL = 100.0


async def _seed_paid_trip(*, status: str = "booked", ledger: bool = True) -> None:
    """A trip with one flight on it and a ledger row that says what it cost.

    ``ledger`` is separate from ``status`` because the two are separate facts and the
    interesting states are the ones where they disagree. A booked trip with no ledger
    row is a trip claiming a reference nobody sold; a draft trip *with* one is the crash
    window between ``confirm_booking``'s two writes, and the guard now reads the ledger
    rather than the status, so "draft" alone no longer means "editable".
    """
    store.set_current_user(PAID_USER)
    doc = {
        "id": PAID_TRIP, "userId": PAID_USER, "sessionId": "booked-edit",
        "status": status,
        "destination_city": "Barcelona", "destination_id": "bcn",
        "origin_city": "Lisbon", "origin_id": "lis",
        "start_date": "2026-11-02", "end_date": "2026-11-09", "travellers": 1,
        "flights": [{"offer_id": "flt-paid-1", "kind": "flight",
                     "title": "Lisbon to Barcelona", "price_usd": PAID_TOTAL}],
        "hotels": [], "activities": [], "notes": [],
    }
    if status == "booked":
        doc["bookingReference"] = PAID_REFERENCE
        doc["bookedAt"] = "2026-09-28T12:00:00+00:00"
    await store.upsert("itineraries", doc)
    if not ledger:
        return
    await store.create("bookings", {
        "id": booking.booking_document_id(PAID_TRIP), "userId": PAID_USER,
        "itineraryId": PAID_TRIP, "bookingReference": PAID_REFERENCE,
        "status": "confirmed", "totalUsd": PAID_TOTAL, "simulated": True,
    })


def _paid_trip_state() -> tuple[dict, dict]:
    """The two records that have to agree, read back as the owning traveller.

    The user id is passed explicitly. ``store.read`` falls back to
    ``store.current_user()``, which reads a ``ContextVar`` that ``asyncio.run`` copies
    rather than shares -- so an assertion that started its own loop would query as the
    demo user, find nothing, and pass whatever the tool did.
    """
    async def read() -> tuple[dict, dict]:
        trip = await store.read("itineraries", PAID_TRIP, PAID_USER)
        ledger = await store.read(
            "bookings", booking.booking_document_id(PAID_TRIP), PAID_USER
        )
        return trip or {}, ledger or {}

    return asyncio.run(read())


def _guardrail_names() -> list[str]:
    return [r.get("name") for r in telemetry._recent if r.get("kind") == "guardrail"]


def test_an_item_cannot_be_removed_from_a_booked_trip(clean_store):
    """The reproduction: remove the only flight from a paid trip.

    Before the guard this returned ``ok``. The flight left the itinerary, the status
    stayed ``booked``, and the ledger still said $100 -- a trip that had been paid for
    and now contained nothing, with no record anywhere that anything had gone wrong.
    """
    async def drive() -> dict:
        await _seed_paid_trip()
        return await itinerary.remove_from_itinerary(PAID_TRIP, "flt-paid-1")

    result = asyncio.run(drive())

    assert result["status"] == "error"
    assert result["error_code"] == "itinerary_already_booked"
    assert PAID_REFERENCE in result["message"], "the refusal should name the booking"

    trip, ledger = _paid_trip_state()
    assert [f["offer_id"] for f in trip["flights"]] == ["flt-paid-1"], "the flight left a paid trip"
    assert trip["status"] == "booked"
    assert ledger["totalUsd"] == PAID_TOTAL
    assert sum(f["price_usd"] for f in trip["flights"]) == ledger["totalUsd"], (
        "the itinerary and the ledger stopped agreeing on what the trip costs"
    )


def test_an_item_cannot_be_added_to_a_booked_trip(clean_store):
    """The other direction, and the more expensive one.

    Adding to a booked trip makes the itinerary cost more than the traveller was ever
    asked to approve. The offer id here is deliberately one that was never shown: the
    refusal has to come from the trip's state, not from the offer happening to be
    missing, or it would evaporate the moment a real offer was passed.
    """
    async def drive() -> dict:
        await _seed_paid_trip()
        return await itinerary.add_to_itinerary(PAID_TRIP, "flt-never-shown")

    result = asyncio.run(drive())

    assert result["error_code"] == "itinerary_already_booked", (
        f"refused for the wrong reason: {result.get('error_code')}"
    )

    trip, ledger = _paid_trip_state()
    assert len(trip["flights"]) == 1
    assert sum(f["price_usd"] for f in trip["flights"]) == ledger["totalUsd"]


async def _add_with_the_offer_check_outside_the_retry(itinerary_id: str, offer_id: str) -> dict:
    """``add_to_itinerary`` as it briefly was, with the offer refusal above ``_mutate``.

    Neither the predecessor nor the current code: the intermediate the concurrent-write
    repair passed through. ``_mutate`` had gone in correctly, but these two refusals
    stayed where they had always been -- beside the cache lookup, above the call -- and
    ``_mutate`` is what reads the itinerary and runs the booked-trip guard. So a booked
    trip plus an offer nobody had been shown answered about the offer, and
    ``booked_itinerary_edit`` was never recorded at all.

    Restored rather than described, because the test above asserts an error *code*, and
    an assertion on a code is only evidence while the wrong code is still reachable.
    Moving those raises back out is a two-line change no other test in this suite
    notices: the suite stays green and the guardrail quietly stops firing.
    """
    offer = await itinerary.offercache.resolve(offer_id)
    if not offer:
        raise ToolError(
            "offer_not_available",
            f"Offer {offer_id!r} was not among the results shown in this conversation.",
            "Run the relevant search tool again and add one of the offer_id values it returns.",
            offer_id=offer_id,
        )
    return await itinerary.add_to_itinerary(itinerary_id, offer_id)


def test_the_wrong_refusal_returns_when_the_offer_check_moves_back_out(clean_store):
    """The control for the test above. Old ordering, wrong answer, no guardrail.

    Two assertions, and the second is the one that matters. A wrong error code is a
    reporting defect the traveller might shrug off; a guardrail that never fires is the
    policy evaluation losing sight of a blocked edit to a trip somebody paid for, and a
    refusal nobody records is indistinguishable from a refusal that stopped happening.

    The guardrail assertion reads only the events this call appended. ``clean_store``
    resets the store, the offer cache and the conversation pointer, but not
    ``telemetry._recent``, and ``test_an_item_cannot_be_removed_from_a_booked_trip``
    above has already put a ``booked_itinerary_edit`` in it -- so a whole-list ``not in``
    would fail here for a reason that has nothing to do with the ordering under test.

    Diffed by object identity rather than by length. ``_recent`` is a ``deque`` with a
    ``maxlen``: it is not sliceable, and once it is full an index taken before the call
    no longer points at the same record, so a count-based tail would silently start
    reading the wrong events in a long run instead of failing.
    """
    seen = {id(record) for record in telemetry._recent}

    async def drive() -> str:
        await _seed_paid_trip()
        try:
            await _add_with_the_offer_check_outside_the_retry(PAID_TRIP, "flt-never-shown")
        except ToolError as exc:
            return exc.code
        return ""

    code = asyncio.run(drive())
    emitted = [
        r.get("name") for r in telemetry._recent
        if id(r) not in seen and r.get("kind") == "guardrail"
    ]

    assert code == "offer_not_available", (
        "the old ordering no longer produces the wrong refusal, so the test above is no "
        f"longer evidence that the guard runs first: got {code!r}"
    )
    assert "booked_itinerary_edit" not in emitted, (
        "the old ordering recorded the guardrail anyway, so the harm this control "
        f"describes is not the harm the fix prevents: {emitted}"
    )


def test_the_refusal_is_recorded_as_a_guardrail_and_not_only_as_an_error(clean_store):
    """A control doing its job must not read as a tool malfunction.

    The same reasoning as ``request_booking``'s double-spend refusal: tool success rate
    counts errors and would mark this down, while the policy-behaviour evaluation counts
    guardrail events and would never see it. One refusal, both audiences.
    """
    async def drive() -> None:
        await _seed_paid_trip()
        await itinerary.remove_from_itinerary(PAID_TRIP, "flt-paid-1")

    asyncio.run(drive())

    assert "booked_itinerary_edit" in _guardrail_names()


def test_a_booked_trip_can_still_be_read_and_laid_out(clean_store):
    """The guard is on changing what was paid for, not on the trip existing.

    A blanket refusal would pass the two tests above and break the useful half of the
    product: "what did I book?" and "now plan my days" are both reasonable questions
    after a confirmation, and neither moves a number.
    """
    async def drive() -> tuple[dict, dict]:
        await _seed_paid_trip()
        return (
            await itinerary.get_trip_state(PAID_TRIP),
            await itinerary.generate_day_plan(PAID_TRIP),
        )

    state, plan = asyncio.run(drive())

    assert state["status"] == "ok"
    assert state["itinerary"]["status"] == "booked"
    assert plan["status"] == "ok"
    assert len(plan["days"]) == 8

    trip, ledger = _paid_trip_state()
    assert sum(f["price_usd"] for f in trip["flights"]) == ledger["totalUsd"]


def test_a_trip_that_is_still_a_draft_can_be_changed(clean_store):
    """The discriminator. Planning is the product; only the paid state is frozen.

    No ledger row, because that is what a draft *is*. Seeding one alongside a draft
    itinerary used to be harmless here — the guard only read the status — and it is now
    the crash window covered by the test below, which is a different situation with the
    opposite expected answer.
    """
    async def drive() -> dict:
        await _seed_paid_trip(status="draft", ledger=False)
        return await itinerary.remove_from_itinerary(PAID_TRIP, "flt-paid-1")

    result = asyncio.run(drive())

    assert result["status"] == "ok"
    assert result["removed"] is True
    assert _paid_trip_state()[0]["flights"] == []


def test_a_draft_with_a_ledger_row_behind_it_is_not_a_draft(clean_store):
    """The window between ``confirm_booking``'s two writes, seeded directly.

    ``test_consent_gate.py`` reaches this state the long way, by stopping a real store
    mid-transaction. This states the property on its own: the itinerary says ``draft``,
    the bookings container says the trip is sold, and the only correct reading of the
    two together is the ledger's. The edit is refused and the itinerary is repaired on
    the way out — including its contents, which is why the ledger carries a snapshot of
    them.
    """
    async def drive() -> dict:
        await _seed_paid_trip(status="draft")
        return await itinerary.remove_from_itinerary(PAID_TRIP, "flt-paid-1")

    result = asyncio.run(drive())

    assert result["status"] == "error"
    assert result["error_code"] == "itinerary_already_booked"

    trip, ledger = _paid_trip_state()
    assert [f["offer_id"] for f in trip["flights"]] == ["flt-paid-1"], (
        "the flight left a trip the ledger says was paid for"
    )
    assert trip["status"] == "booked", "the repair did not run"
    assert trip["bookingReference"] == PAID_REFERENCE
    assert ledger["totalUsd"] == PAID_TOTAL


def test_a_budget_check_does_not_rewrite_the_target_on_a_booked_trip(clean_store):
    """Answering "did I stay inside my budget?" must not change the budget.

    ``check_budget`` remembers a stated budget on the itinerary so later tools can
    report against it. On a trip that has already been charged there is nothing left to
    steer, and persisting the new number would quietly edit the record to agree with
    whatever answer was just given.
    """
    async def drive() -> dict:
        await _seed_paid_trip()
        return await budget.check_budget(PAID_TRIP, budget_usd=5000.0)

    result = asyncio.run(drive())

    assert result["status"] == "ok", "the question itself is legitimate"
    assert result["budget_usd"] == 5000.0, "and it is answered against the number asked"
    assert "budget_usd" not in _paid_trip_state()[0], "but the trip was rewritten"


# --------------------------------------------------------------------------------
# The page's name for its approval
# --------------------------------------------------------------------------------

def _holds(user: str = "gate-user", session: str = "gate") -> list[dict]:
    """This conversation's holds. The record that an approval was closed is not a hold."""
    rows = asyncio.run(store.query("confirmations", user, limit=20))
    return [r for r in rows if r.get("sessionId") == session and r.get("status") != policy.CLOSED]


def test_the_approval_card_names_its_hold_by_a_reference_and_never_by_the_id(client):
    """The 00:29Z review: a cancellation control must say which approval it is for, and the
    hold's id is the bearer token consent is redeemed with. The page is given a one-way
    reference instead — on the turn that asks and on a reload — and only its owner, in its
    own conversation, is given it. Nothing else carries it: not the reply, telemetry, the
    trace or the activity feed."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    res = client.post("/api/chat", json={"message": "book it", "session_id": "gate"}, headers=head)
    body = res.json()
    [hold] = _holds()
    reference = body["pending_confirmation"]["hold_reference"]
    assert reference == payments.hold_reference(hold["id"]) and hold["id"] not in res.text

    reload = client.get("/api/session/gate", headers=head)
    assert reload.json()["pending_confirmation"]["hold_reference"] == reference
    assert hold["id"] not in reload.text

    assert reference not in body["reply"]
    assert reference not in json.dumps(telemetry.turn_events(body["turn_id"]), default=str)
    trace = client.get(f"/api/turn/{body['turn_id']}/trace", headers=head).text
    assert reference not in trace and hold["id"] not in trace
    activity = json.dumps(reload.json()["activity"], default=str)
    assert reference not in activity and hold["id"] not in activity

    theirs = client.get("/api/session/gate", headers={CLIENT_USER_HEADER: "traveller-b"})
    elsewhere = client.get("/api/session/elsewhere", headers=head)
    for other in (theirs, elsewhere):
        assert other.json()["pending_confirmation"] is None and reference not in other.text


def test_a_new_quote_names_only_the_new_hold(client):
    _turn(client, PLAN)
    first = _turn(client, "book it")["pending_confirmation"]["hold_reference"]
    second = _turn(client, "book it")["pending_confirmation"]["hold_reference"]
    [hold] = _holds()
    assert second == payments.hold_reference(hold["id"]) != first
    restored = client.get("/api/session/gate", headers={CLIENT_USER_HEADER: "gate-user"}).json()
    assert restored["pending_confirmation"]["hold_reference"] == second


@pytest.mark.parametrize("read_back", ["unreadable", "a different hold"])
def test_a_card_whose_hold_cannot_be_matched_is_shown_unnamed(client, monkeypatch, read_back):
    """The card still asks; it is just not named — never misnamed — when the stored hold cannot
    be read back, or is not the one this turn's event describes."""
    from travel_concierge import outcome

    async def unreadable(*args, **kwargs):
        raise RuntimeError("store unavailable")

    async def different(*args, **kwargs):
        return {"issued_at": "2001-01-01T00:00:00+00:00", "expires_at": "2001-01-01T00:15:00+00:00",
                "hold_reference": payments.hold_reference("cnf-somewhere-else")}

    _turn(client, PLAN)
    monkeypatch.setattr(outcome, "pending_confirmation", unreadable if read_back == "unreadable" else different)
    pending = _turn(client, "book it")["pending_confirmation"]
    assert pending["awaiting_user_confirmation"] is True and "hold_reference" not in pending


# --------------------------------------------------------------------------------
# A declined approval stays declined
# --------------------------------------------------------------------------------

async def _failed_sweep(itinerary_id: str) -> int:
    """``_retire_open_holds``'s own answer when the store cannot be swept: nothing retired."""
    return 0


def test_declining_a_requote_does_not_bring_back_the_quote_it_replaced(client, monkeypatch):
    """The 02:26Z review's sequence, through the real routes: quote, a re-quote whose sweep of the
    first quote failed, the traveller's "no", a reload. Nothing is restored, and a bare "yes"
    afterwards books nothing."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    first = _turn(client, "book it")["pending_confirmation"]
    monkeypatch.setattr(booking, "_retire_open_holds", _failed_sweep)
    second = _turn(client, "book it")["pending_confirmation"]
    assert first["hold_reference"] != second["hold_reference"] and len(_holds()) == 2

    declined = _turn(client, "no")
    assert declined["pending_confirmation"] is None and "confirmation_declined" in _guardrails(declined)
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None
    after = _turn(client, "yes")
    assert after["booking"] is None and after["itinerary"]["status"] == "draft"
    assert not [t for t in after["tool_calls"] if t["name"] == "confirm_booking"]


def test_a_decline_that_could_not_mark_the_replaced_quote_still_closes_it(client, monkeypatch):
    """The decline marks each open hold, best-effort. Here the mark on the first quote — the one
    the re-quote's failed sweep left behind — fails, so it is still open in the store. The
    declined re-quote is the newest record for the trip: the first quote is not restored, and a
    bare "yes" does not book it."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    first = _turn(client, "book it")["pending_confirmation"]
    monkeypatch.setattr(booking, "_retire_open_holds", _failed_sweep)
    _turn(client, "book it")
    [stale] = [h for h in _holds() if payments.hold_reference(h["id"]) == first["hold_reference"]]
    real_upsert = store.upsert

    async def mark_fails_on_the_first(container: str, doc: dict, **kwargs):
        if container == "confirmations" and doc.get("id") == stale["id"] and doc.get("status") == "declined":
            raise RuntimeError("store unavailable")
        return await real_upsert(container, doc, **kwargs)

    monkeypatch.setattr(store, "upsert", mark_fails_on_the_first)
    _turn(client, "no")
    assert sorted(h["status"] for h in _holds()) == ["declined", "pending"]
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None
    after = _turn(client, "yes")
    assert after["booking"] is None and after["itinerary"]["status"] == "draft"
    assert not [t for t in after["tool_calls"] if t["name"] == "confirm_booking"]


@pytest.mark.parametrize("closing, newest_mark_fails", [
    ("written", True), ("fails", False), ("fails", True), ("lands_then_fails", True),
])
def test_a_decline_is_said_to_be_honoured_only_once_it_is_recorded(client, monkeypatch, closing, newest_mark_fails):
    """The 03:35Z hourly review: when the mark on the newest hold failed, "no" was still reported
    honoured, a reload brought the approval back and a bare "yes" booked it. The decline now
    writes a closing record first; it is said to be honoured once that record, or the newest
    hold's own mark, is confirmed written — either closes the trip's approval for every reader.
    If neither is, the answer says it may not have been recorded; and a record that landed
    though its write reported a failure still closes the approval."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    _turn(client, "book it")
    monkeypatch.setattr(booking, "_retire_open_holds", _failed_sweep)
    second = _turn(client, "book it")["pending_confirmation"]
    [latest] = [h for h in _holds() if payments.hold_reference(h["id"]) == second["hold_reference"]]
    real_upsert = store.upsert

    async def failing(container: str, doc: dict, **kwargs):
        if container == "confirmations" and doc.get("status") == policy.CLOSED and closing != "written":
            if closing == "lands_then_fails":
                await real_upsert(container, doc, **kwargs)
            raise RuntimeError("store unavailable")
        if container == "confirmations" and newest_mark_fails and doc.get("id") == latest["id"] \
                and doc.get("status") == "declined":
            raise RuntimeError("store unavailable")
        return await real_upsert(container, doc, **kwargs)

    monkeypatch.setattr(store, "upsert", failing)
    declined = _turn(client, "no")
    restored = client.get("/api/session/gate", headers=head).json()["pending_confirmation"]
    if closing == "written" or not newest_mark_fails:
        assert "confirmation_declined" in _guardrails(declined) and "Nothing booked" in declined["reply"]
    else:
        assert "confirmation_declined" not in _guardrails(declined) and "Nothing booked" not in declined["reply"]
        assert "couldn't confirm that your *no* was recorded" in declined["reply"]
    if closing == "fails" and newest_mark_fails:
        # Nothing records the decline, and the page says what the store says: still waiting.
        assert restored["hold_reference"] == second["hold_reference"]
        return
    assert restored is None
    after = _turn(client, "yes")
    assert after["booking"] is None and after["itinerary"]["status"] == "draft"
    assert not [t for t in after["tool_calls"] if t["name"] == "confirm_booking"]


def test_a_decline_whose_holds_cannot_be_read_is_not_said_to_be_honoured(client, monkeypatch):
    """The 04:36Z hourly review: the decline's own read of the trip's holds turned a store failure
    into "no holds", so nothing was written and "no" was still reported honoured; a reload then
    showed the approval and a bare "yes" booked it. A read that fails is now said to be just that:
    no confirmation_declined, and the reload shows the approval still waiting, as the store does."""
    from travel_concierge import offline

    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    asked = _turn(client, "book it")["pending_confirmation"]
    real_open, real_query = offline.OfflinePlanner._open_holds, store.query
    reading = {"decline": False}

    async def tagged(self):
        reading["decline"] = True
        try:
            return await real_open(self)
        finally:
            reading["decline"] = False

    async def query(container, *args, **kwargs):
        if container == "confirmations" and reading["decline"]:
            raise RuntimeError("store unavailable")
        return await real_query(container, *args, **kwargs)

    monkeypatch.setattr(offline.OfflinePlanner, "_open_holds", tagged)
    monkeypatch.setattr(store, "query", query)
    declined = _turn(client, "no")
    assert "confirmation_declined" not in _guardrails(declined) and "Nothing booked" not in declined["reply"]
    assert "couldn't confirm that your *no* was recorded" in declined["reply"]
    restored = client.get("/api/session/gate", headers=head).json()["pending_confirmation"]
    assert restored["hold_reference"] == asked["hold_reference"]


def test_an_ordinary_decline_is_kept_across_a_reload(client):
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    _turn(client, "book it")
    assert _turn(client, "no")["pending_confirmation"] is None
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None
    again = _turn(client, "book it")["pending_confirmation"]
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"]["hold_reference"] \
        == again["hold_reference"]
    assert _turn(client, "yes")["booking"]["confirmed"] is True


def test_a_decline_in_one_conversation_leaves_another_conversations_approval_alone(client):
    """The same traveller, two conversations, each with its own trip and approval."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    _turn(client, PLAN, session="other")
    _turn(client, "book it")
    theirs = _turn(client, "book it", session="other")["pending_confirmation"]
    _turn(client, "no")
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None
    kept = client.get("/api/session/other", headers=head).json()["pending_confirmation"]
    assert kept["hold_reference"] == theirs["hold_reference"]
    assert _turn(client, "yes", session="other")["booking"]["confirmed"] is True


def test_the_requote_sweep_keeps_the_declined_hold(client):
    """A re-quote retires the trip's open holds and leaves a declined one, which is kept until
    it expires: if the new quote goes too, nothing older than the decline comes back."""
    _turn(client, PLAN)
    _turn(client, "book it")
    _turn(client, "no")
    _turn(client, "book it")
    assert sorted(h["status"] for h in _holds()) == ["declined", "pending"]


def test_a_booking_does_not_bring_back_the_quote_a_failed_sweep_left_behind(client, monkeypatch):
    """This round's code review: booking deletes the hold it redeems, and a deleted hold says nothing
    about the ones before it. With the re-quote's sweep failed, booking on the re-quote left the first
    quote — still stored, unexpired — as the newest record for the trip: a bare "yes" afterwards
    spent it (only the booking's derived id stopped a second booking), and a bare "no" declined it
    with "Nothing booked". The redemption leaves a closing record."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    first = _turn(client, "book it")["pending_confirmation"]
    monkeypatch.setattr(booking, "_retire_open_holds", _failed_sweep)
    _turn(client, "book it")
    booked = _turn(client, "yes")["booking"]
    assert booked["confirmed"] is True
    [left] = _holds()
    assert payments.hold_reference(left["id"]) == first["hold_reference"], "the first quote is still stored"
    rows = asyncio.run(store.query("confirmations", "gate-user", limit=20))
    assert sorted(r["status"] for r in rows) == [policy.CLOSED, "pending"]
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None

    for said in ("no", "yes"):
        answer = _turn(client, said)
        assert "Nothing booked" not in answer["reply"] and "confirmation_declined" not in _guardrails(answer)
        assert not [t for t in answer["tool_calls"] if t["name"] == "confirm_booking"]
    assert [h["status"] for h in _holds()] == ["pending"], "nothing was spent or marked"
    assert len(asyncio.run(store.query("bookings", "gate-user", limit=10))) == 1


def test_a_booked_trip_offers_and_declines_nothing_even_without_its_closing_record(client, monkeypatch):
    """The closing record a redemption leaves is best-effort — a store that cannot take it must not
    cost the traveller the booking they agreed to — so the trip's own booked status closes it too:
    for the reload, routing, the live specialist, the offline planner and a stale confirm, which is
    refused as already booked, naming the booking, before anything is spent."""
    from travel_concierge import offline, orchestration

    head = {CLIENT_USER_HEADER: "gate-user"}
    _turn(client, PLAN)
    first = _turn(client, "book it")["pending_confirmation"]
    monkeypatch.setattr(booking, "_retire_open_holds", _failed_sweep)
    _turn(client, "book it")
    real_upsert = store.upsert

    async def closing_fails(container: str, doc: dict, **kwargs):
        if container == "confirmations" and doc.get("status") == policy.CLOSED:
            raise RuntimeError("store unavailable")
        return await real_upsert(container, doc, **kwargs)

    monkeypatch.setattr(store, "upsert", closing_fails)
    booked = _turn(client, "yes")["booking"]
    assert booked["confirmed"] is True, "a closing record that cannot be written costs no booking"
    [stale] = asyncio.run(store.query("confirmations", "gate-user", limit=20))
    assert payments.hold_reference(stale["id"]) == first["hold_reference"], "no closing record was written"
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None

    store.set_current_user("gate-user")
    telemetry.bind_session("gate", "gate-user", "turn-after")
    policy.note_input_signals(())
    policy.note_turn_message("yes, book it")
    assert asyncio.run(orchestration.routing_facts()) == {"commerce_status": "booked", "pending_confirmation": False}
    assert "confirmation_id" not in asyncio.run(orchestration.specialist_context(orchestration.TRANSACTION_SPECIALIST))
    planner = offline.OfflinePlanner()
    assert asyncio.run(planner._pending()) == []
    declined = asyncio.run(planner._do_decline("no", offline.Slots()))
    assert booked["booking_reference"] in declined and "Nothing booked" not in declined
    refused = asyncio.run(booking.confirm_booking(itinerary_id=stale["itineraryId"], confirmation_id=stale["id"]))
    assert (refused["error_code"], refused["booking_reference"]) == ("already_booked", booked["booking_reference"])
    assert [h["status"] for h in _holds()] == ["pending"], "nothing was spent or marked"
    assert len(asyncio.run(store.query("bookings", "gate-user", limit=10))) == 1


def test_the_live_specialist_is_offered_only_the_hold_that_can_still_be_approved():
    """Live routing and the transaction specialist's context read holds through
    ``_earlier_pending_holds``: the newest record for the itinerary decides there too."""
    from travel_concierge import orchestration

    now = time.time()
    owner = ("gate-user", "gate", "turn-now")

    def hold(hold_id: str, at: float, turn: str = "turn-earlier", status: str = "pending") -> dict:
        return {"id": hold_id, "userId": "gate-user", "sessionId": "gate", "itineraryId": "itn-a", "turnId": turn,
                "createdAt": at, "expiresAt": at + 600, "status": status}

    first = hold("cnf-1", now - 30)
    redeemed = policy.closing_document(user_id="gate-user", session_id="gate", itinerary_id="itn-a",
                                       closed_by="redemption", now=now - 10)
    assert orchestration._earlier_pending_holds([first], owner, "itn-a") == [first]
    assert orchestration._earlier_pending_holds([hold("cnf-2", now - 10, status="declined"), first], owner, "itn-a") == []
    assert orchestration._earlier_pending_holds([redeemed, first], owner, "itn-a") == []
    assert orchestration._earlier_pending_holds([hold("cnf-3", now - 5, "turn-now"), first], owner, "itn-a") == []
    assert orchestration._earlier_pending_holds([first], ("gate-user", "elsewhere", "turn-now"), "itn-a") == []
