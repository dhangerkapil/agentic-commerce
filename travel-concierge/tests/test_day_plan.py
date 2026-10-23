"""The day plan the traveller sees is the one the server generated and stored.

The UI rehearsal found the panel ignoring it: a search result's ``date`` is the date
it was searched for, all four Lisbon activities had been searched for the arrival day,
and the day panel laid them out by that date — two morning tours before a flight that
landed at 11:51 — while the reply described the plan the server had actually made.

So the plan is stored with the itinerary and returned under ``schedule``, separate from
the numeric ``days`` that pricing uses, and the UI renders only from it. These tests
hold the server half: generator to tool to API, with the arrival, departure and
availability rules, edits, legacy plans and a booked trip. The golden file they compare
against is the fixture the web check renders, so the two halves meet on one payload.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, store, telemetry
from travel_concierge.agent import CLIENT_USER_HEADER
from travel_concierge.tools import activities as t_activities
from travel_concierge.tools import booking
from travel_concierge.tools import flights as t_flights
from travel_concierge.tools import hotels as t_hotels
from travel_concierge.tools import itinerary as t_itinerary
from travel_concierge.tools.itinerary import SLOT_START_MIN, _clock, _summarise, lay_out_days

USER = "traveller-t1"
SESSION = "s-t1"
GOLDEN = Path(__file__).resolve().parents[1] / "web" / "src" / "fixtures" / "t1-itinerary.json"

#: What the reply described in the rehearsal and the generator still produces.
T1_PLAN = {
    "2026-11-16": [("ac-LIS-boat", "afternoon")],
    "2026-11-17": [("ac-LIS-market", "morning"), ("ac-LIS-food-tour", "evening")],
    "2026-11-18": [("ac-LIS-walking-tour", "morning")],
    "2026-11-19": [],
    "2026-11-20": [],
}


def _stem(offer_id: str) -> str:
    """The id without its trailing digest of terms."""
    head, _, tail = offer_id.rpartition("-")
    return head if len(tail) == 6 and all(c in "0123456789abcdef" for c in tail) else offer_id


def _bind(turn: str) -> None:
    store.set_current_user(USER)
    telemetry.bind_session(SESSION, USER, turn)


async def _t1_trip(*, plan: bool = True) -> str:
    """The rehearsal's T1 trip, built through the tools from the real inventory.

    Barcelona to Lisbon, 16–20 November, one traveller: the SK2 flight (09:45, 2.1 h,
    lands 11:51), Transit House Lisbon Central, and the four activities the rehearsal
    added, every one of them searched for — and so dated — 16 November.
    """
    _bind("turn-t1-plan")
    trip = (await t_itinerary.create_itinerary("LIS", "2026-11-16", "2026-11-20", travellers=1, origin="BCN"))
    trip_id = trip["itinerary"]["itinerary_id"]
    flights = (await t_flights.search_flights("BCN", "LIS", "2026-11-16", return_date="2026-11-20", limit=50))["flights"]
    hotels = (await t_hotels.search_hotels("LIS", "2026-11-16", "2026-11-20", guests=1, limit=50))["hotels"]
    acts = (await t_activities.search_activities("LIS", on_date="2026-11-16", limit=50))["activities"]
    chosen = [
        next(o for o in flights if _stem(o["offer_id"]) == "fl-BCNLIS-1116-SK2"),
        next(o for o in hotels if _stem(o["offer_id"]) == "ht-LIS-TR0-1116"),
        *[next(o for o in acts if _stem(o["offer_id"]) == f"ac-LIS-{kind}")
          for kind in ("boat", "market", "food-tour", "walking-tour")],
    ]
    for offer in chosen:
        added = await t_itinerary.add_to_itinerary(trip_id, offer["offer_id"])
        assert added.get("added") is True, added
    if plan:
        assert (await t_itinerary.generate_day_plan(trip_id))["status"] == "ok"
    return trip_id


def _read_session(client: TestClient) -> dict:
    body = client.get(f"/api/session/{SESSION}", headers={CLIENT_USER_HEADER: USER}).json()
    assert body["session_id"] == SESSION
    return body["itinerary"]


def _assignments(schedule: dict) -> dict[str, list[tuple[str, str]]]:
    return {
        d["date"]: [(_stem(a["offer_id"]), a["slot"]) for a in d["activities"]]
        for d in schedule["days"]
    }


def _normalised(itinerary: dict) -> dict:
    """The payload with the values that change run to run pinned, for the golden file."""
    out = copy.deepcopy(itinerary)
    out["itinerary_id"] = "itn-t1-fixture"
    out["updated_at"] = "2026-10-23T00:00:00+00:00"
    out["schedule"]["generated_at"] = "2026-10-23T00:00:00+00:00"
    return out


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


# --------------------------------------------------------------------------------

def test_the_t1_plan_reaches_the_api_as_generated(client):
    """Generator → tool → stored itinerary → ``GET /api/session`` → the web fixture."""
    trip_id = asyncio.run(_t1_trip(plan=False))
    before = _read_session(client)
    assert before["schedule"] == {"status": "not_generated", "generated_at": None, "days": [], "unplaced": []}

    asyncio.run(_plan(trip_id))
    seen = _read_session(client)
    schedule = seen["schedule"]

    assert schedule["status"] == "current"
    assert _assignments(schedule) == T1_PLAN
    assert schedule["unplaced"] == []
    # Pricing keeps its numeric trip length; the plan is a separate field.
    assert seen["days"] == 5 and seen["pricing"]["days"] == 5
    # The offers keep their own facts, search date included: the plan does not rewrite them.
    assert {a["date"] for a in seen["activities"]} == {"2026-11-16"}
    # Landed 11:51, so nothing in the morning of the arrival day.
    (flight,) = seen["flights"]
    assert (flight["depart_time"], flight["duration_hours"]) == ("09:45", 2.1)
    assert all(slot != "morning" for _, slot in T1_PLAN["2026-11-16"])
    assert _assignments(schedule)["2026-11-16"] == [("ac-LIS-boat", "afternoon")]

    payload = _normalised(seen)
    if os.environ.get("UPDATE_FIXTURES") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == payload, (
        "the web fixture no longer matches the API; regenerate it with UPDATE_FIXTURES=1"
    )


async def _plan(trip_id: str) -> None:
    _bind("turn-t1-days")
    assert (await t_itinerary.generate_day_plan(trip_id))["status"] == "ok"


def test_edits_lay_a_current_plan_out_again(client):
    """A later change cannot leave the panel showing an assignment the trip no longer has."""
    trip_id = asyncio.run(_t1_trip())

    async def edit() -> tuple[dict, dict]:
        _bind("turn-t1-edit")
        boat = next(a for a in (await t_itinerary.get_trip_state(trip_id))["itinerary"]["activities"]
                    if _stem(a["offer_id"]) == "ac-LIS-boat")
        removed = await t_itinerary.remove_from_itinerary(trip_id, boat["offer_id"])
        acts = (await t_activities.search_activities("LIS", on_date="2026-11-16", limit=50))["activities"]
        wine = next(o for o in acts if _stem(o["offer_id"]) == "ac-LIS-wine")
        added = await t_itinerary.add_to_itinerary(trip_id, wine["offer_id"])
        return removed, added

    removed, added = asyncio.run(edit())
    after_remove = removed["itinerary"]["schedule"]
    assert after_remove["status"] == "current"
    assert "ac-LIS-boat" not in {s for day in _assignments(after_remove).values() for s, _ in day}

    seen = _read_session(client)["schedule"]
    assert added["itinerary"]["schedule"] == seen
    assert seen["status"] == "current"
    assert _assignments(seen)["2026-11-16"] == [("ac-LIS-wine", "afternoon")]


def test_a_plan_the_trip_has_changed_under_reads_stale(clean_store):
    """Rows written by an earlier build, or by a path that did not lay the days out again."""
    async def drive() -> str:
        return await _t1_trip()

    trip_id = asyncio.run(drive())
    doc = asyncio.run(store.read("itineraries", trip_id, USER))

    legacy = copy.deepcopy(doc)
    legacy.pop("day_plan")
    assert _summarise(legacy)["schedule"]["status"] == "stale"

    changed = copy.deepcopy(doc)
    changed["activities"] = changed["activities"][:1]
    stale = _summarise(changed)["schedule"]
    assert stale["status"] == "stale"
    # Reported, not repaired: the rows are still the old ones, which is why the UI must not place them.
    assert sum(len(d["activities"]) for d in stale["days"]) == 4


def test_a_booked_trip_keeps_its_receipt_and_totals_when_laid_out(clean_store):
    """Planning the days after a confirmation moves no number and no reference."""
    async def drive() -> tuple[dict, dict]:
        trip_id = await _t1_trip(plan=False)
        doc = await store.read("itineraries", trip_id, USER)
        doc["status"] = "booked"
        doc["bookingReference"] = "AC-T1FIXT"
        await store.upsert("itineraries", doc)
        total = _summarise(doc)["pricing"]["booked_total_usd"]
        await store.create("bookings", {
            "id": booking.booking_document_id(trip_id), "userId": USER, "itineraryId": trip_id,
            "bookingReference": "AC-T1FIXT", "status": "confirmed", "totalUsd": total, "simulated": True,
        })
        before = _summarise(await store.read("itineraries", trip_id, USER))
        _bind("turn-t1-booked-days")
        planned = await t_itinerary.generate_day_plan(trip_id)
        assert planned["status"] == "ok"
        return before, _summarise(await store.read("itineraries", trip_id, USER))

    before, after = asyncio.run(drive())
    assert after["status"] == "booked" and after["booking_reference"] == "AC-T1FIXT"
    assert after["pricing"] == before["pricing"]
    assert after["schedule"]["status"] == "current"
    assert _assignments(after["schedule"]) == T1_PLAN


# --------------------------------------------------------------------------------
# The layout rules, on the pure generator

def _doc(start: str, end: str, *, depart: str | None, hours: float | None, activities: list[dict]) -> dict:
    flight = {"offer_id": "fl-X", "title": "Flight", "depart_date": start, "return_date": end, "price_usd": 1.0}
    if depart is not None:
        flight["depart_time"] = depart
    if hours is not None:
        flight["duration_hours"] = hours
    return {"start_date": start, "end_date": end, "flights": [flight], "hotels": [], "activities": activities}


def _act(name: str, slot: str, rating: float = 4.0) -> dict:
    return {"offer_id": f"ac-{name}", "title": name, "preferred_slot": slot, "rating": rating,
            "duration_hours": 2, "price_usd": 10.0}


def _placed(doc: dict) -> tuple[dict[str, list[tuple[str, str]]], list[dict]]:
    rows, unplaced = lay_out_days(doc)
    return {r["date"]: [(a["offer_id"], a["slot"]) for a in r["activities"]] for r in rows}, unplaced


@pytest.mark.parametrize(("depart", "hours", "usable"), [
    ("09:45", 2.1, ["afternoon", "evening"]),  # lands 11:51: the rehearsal's flight
    ("15:30", 2.1, ["evening"]),               # lands 17:36: the trust-test trip's flight
    ("19:00", 2.0, []),                        # lands 21:00: nothing that evening
    ("06:00", 1.5, ["morning", "afternoon", "evening"]),  # lands 07:30, an hour before 09:00
])
def test_nothing_on_the_arrival_day_before_landing(depart, hours, usable):
    """One activity per slot, on a two-day trip whose second day is the departure day."""
    acts = [_act(f"a-{slot}", slot) for slot in ("morning", "afternoon", "evening")]
    plan, _ = _placed(_doc("2026-11-16", "2026-11-17", depart=depart, hours=hours, activities=acts))
    arrival_slots = [slot for _, slot in plan["2026-11-16"]]
    assert set(arrival_slots) <= set(usable)
    # Capacity on a travel day is one activity; it goes to the earliest usable slot.
    assert len(arrival_slots) == (1 if usable else 0)


def test_unknown_landing_time_keeps_the_arrival_morning_free():
    acts = [_act("early", "morning"), _act("late", "afternoon")]
    plan, unplaced = _placed(_doc("2026-11-16", "2026-11-18", depart=None, hours=None, activities=acts))
    assert plan["2026-11-16"] == [("ac-late", "afternoon")]
    assert plan["2026-11-17"] == [("ac-early", "morning")]
    assert unplaced == []


# --------------------------------------------------------------------------------
# Overnight arrivals: the arrival day is the date the flight lands

def test_an_overnight_flight_moves_the_arrival_rules_to_the_landing_date():
    """16 Nov 22:00 plus 12 hours lands on 17 Nov at 10:00, so nothing starts before 11:00.

    The first version cleared 16 November and left 17 November an ordinary day, so the
    full-day excursion went there, starting at 09:00, an hour before the traveller landed.
    """
    acts = [_act("excursion", "full-day"), _act("tour", "morning"), _act("boat", "afternoon"),
            _act("food", "evening")]
    plan, unplaced = _placed(_doc("2026-11-16", "2026-11-19", depart="22:00", hours=12.0, activities=acts))
    assert plan == {
        "2026-11-16": [],                              # still in the air
        "2026-11-17": [("ac-boat", "afternoon")],      # lands 10:00: lighter, nothing before 11:00
        "2026-11-18": [("ac-excursion", "full-day")],  # the first whole free day
        "2026-11-19": [("ac-tour", "morning")],        # the departure day keeps its one morning
    }
    assert unplaced == [{"offer_id": "ac-food", "title": "food", "slot": "evening",
                         "reason": "no free evening slot in a 4-day trip"}]
    rows = {r["date"]: r for r in lay_out_days(_doc("2026-11-16", "2026-11-19", depart="22:00", hours=12.0,
                                                    activities=acts))[0]}
    assert "arrival" not in rows["2026-11-16"] and rows["2026-11-17"]["arrival"] == "Flight"


@pytest.mark.parametrize(("depart", "hours", "expected"), [
    # Lands 17 Nov 10:00; the earliest start is 11:00, so the 09:00 morning is out.
    ("22:00", 12.0, {"2026-11-16": [], "2026-11-17": [("ac-a-afternoon", "afternoon")],
                     "2026-11-18": [("ac-a-morning", "morning")]}),
    # Lands 17 Nov 08:00; 09:00 is exactly an hour later, so the morning is usable.
    ("20:00", 12.0, {"2026-11-16": [], "2026-11-17": [("ac-a-morning", "morning")],
                     "2026-11-18": []}),
    # Lands 18 Nov 11:30, on the last day: its morning is already over.
    ("23:30", 36.0, {"2026-11-16": [], "2026-11-17": [], "2026-11-18": []}),
    # Lands 20 Nov, after the trip: no day is an arrival day and nothing is scheduled.
    ("22:00", 60.0, {"2026-11-16": [], "2026-11-17": [], "2026-11-18": []}),
])
def test_overnight_landings_constrain_every_date_up_to_the_landing(depart, hours, expected):
    """One activity per slot, on a three-day trip whose third day is the departure day."""
    acts = [_act(f"a-{slot}", slot) for slot in ("morning", "afternoon", "evening")]
    doc = _doc("2026-11-16", "2026-11-18", depart=depart, hours=hours, activities=acts)
    plan, unplaced = _placed(doc)
    assert plan == expected
    placed = {offer for day in plan.values() for offer, _ in day}
    assert {u["offer_id"] for u in unplaced} == {a["offer_id"] for a in acts} - placed
    marked = [r["date"] for r in lay_out_days(doc)[0] if "arrival" in r]
    lands = (datetime(2026, 11, 16) + timedelta(minutes=_clock(depart) + round(hours * 60))).date()
    assert marked == ([lands.isoformat()] if lands <= date(2026, 11, 18) else [])


#: The overnight trip's plan: the flight leaves 16 Nov at 22:00 and lands 17 Nov at 10:00.
OVERNIGHT_PLAN = {
    "2026-11-16": [],
    "2026-11-17": [("ac-LIS-boat", "afternoon")],
    "2026-11-18": [("ac-LIS-market", "morning"), ("ac-LIS-food-tour", "evening")],
    "2026-11-19": [("ac-LIS-walking-tour", "morning")],
    "2026-11-20": [],
}
OVERNIGHT_GOLDEN = GOLDEN.parent / "overnight-itinerary.json"


async def _overnight_trip() -> str:
    """The T1 stay and activities, reached by a 12-hour overnight flight.

    The hotel and activities are real offers added through the tools. The flight is the one
    seeded value: the simulator does not offer a 22:00, 12-hour departure into Lisbon, so a
    real offer's terms are copied with that departure and duration.
    """
    _bind("turn-overnight-plan")
    trip_id = (await t_itinerary.create_itinerary("LIS", "2026-11-16", "2026-11-20", travellers=1,
                                                  origin="BCN"))["itinerary"]["itinerary_id"]
    hotels = (await t_hotels.search_hotels("LIS", "2026-11-16", "2026-11-20", guests=1, limit=50))["hotels"]
    acts = (await t_activities.search_activities("LIS", on_date="2026-11-16", limit=50))["activities"]
    for offer in [
        next(o for o in hotels if _stem(o["offer_id"]) == "ht-LIS-TR0-1116"),
        *[next(o for o in acts if _stem(o["offer_id"]) == f"ac-LIS-{kind}")
          for kind in ("boat", "market", "food-tour", "walking-tour")],
    ]:
        assert (await t_itinerary.add_to_itinerary(trip_id, offer["offer_id"])).get("added") is True
    flights = (await t_flights.search_flights("BCN", "LIS", "2026-11-16", return_date="2026-11-20",
                                              limit=50))["flights"]
    real = next(o for o in flights if _stem(o["offer_id"]) == "fl-BCNLIS-1116-SK2")
    doc = await store.read("itineraries", trip_id, USER)
    doc["flights"] = [{
        **real, "offer_id": "fl-SFOLIS-1116-XO1-overnight", "origin": "SFO",
        "title": "Overnight flight San Francisco (SFO) to Lisbon (LIS)",
        "depart_time": "22:00", "duration_hours": 12.0,
    }]
    await store.upsert("itineraries", doc)
    _bind("turn-overnight-days")
    assert (await t_itinerary.generate_day_plan(trip_id))["status"] == "ok"
    return trip_id


def test_an_overnight_arrival_reaches_the_api_planned_from_the_landing_date(client):
    """Generator → tool → stored itinerary → ``GET /api/session`` → the overnight web fixture."""
    asyncio.run(_overnight_trip())
    seen = _read_session(client)
    schedule = seen["schedule"]

    assert schedule["status"] == "current"
    assert _assignments(schedule) == OVERNIGHT_PLAN
    assert schedule["unplaced"] == []
    rows = {d["date"]: d for d in schedule["days"]}
    assert "arrival" not in rows["2026-11-16"]
    assert rows["2026-11-17"]["arrival"] == seen["flights"][0]["title"]
    # Landed 10:00, so nothing on 17 November starts before 11:00.
    assert all(SLOT_START_MIN[a["slot"]] >= 11 * 60 for a in rows["2026-11-17"]["activities"])
    (flight,) = seen["flights"]
    assert (flight["depart_date"], flight["depart_time"], flight["duration_hours"]) == ("2026-11-16", "22:00", 12.0)

    payload = _normalised(seen)
    payload["itinerary_id"] = "itn-overnight-fixture"
    if os.environ.get("UPDATE_FIXTURES") == "1":
        OVERNIGHT_GOLDEN.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                    newline="\n")
    assert json.loads(OVERNIGHT_GOLDEN.read_text(encoding="utf-8")) == payload, (
        "the overnight web fixture no longer matches the API; regenerate it with UPDATE_FIXTURES=1"
    )


def test_the_departure_day_takes_one_morning_and_the_rest_is_reported_unplaced():
    acts = [_act(f"m{i}", "morning", rating=5 - i) for i in range(3)] + [_act("eve", "evening")]
    plan, unplaced = _placed(_doc("2026-11-16", "2026-11-18", depart="09:45", hours=2.1, activities=acts))
    assert plan["2026-11-16"] == [("ac-eve", "evening")]
    assert plan["2026-11-17"] == [("ac-m0", "morning")]
    assert plan["2026-11-18"] == [("ac-m1", "morning")]
    assert unplaced == [{"offer_id": "ac-m2", "title": "m2", "slot": "morning",
                         "reason": "no free morning slot in a 3-day trip"}]


def test_a_full_day_needs_a_whole_free_day():
    acts = [_act("excursion", "full-day"), _act("tour", "morning")]
    plan, unplaced = _placed(_doc("2026-11-16", "2026-11-19", depart="09:45", hours=2.1, activities=acts))
    assert plan["2026-11-17"] == [("ac-excursion", "full-day")]
    assert plan["2026-11-18"] == [("ac-tour", "morning")]
    assert unplaced == []
