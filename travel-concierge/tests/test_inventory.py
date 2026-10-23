"""An offer's facts belong to the offer, not to how the search was asked.

The rehearsal that found this asked for a cheaper hotel "rated at least 8.5". A filtered
search quoted Transit House Lisbon Central at 8.5 and $238.16; an unfiltered search a
moment later quoted the same offer id at 7.0 and $241.52. The offer cache keeps one entry
per id, the later terms replaced the earlier ones, and the itinerary was given a 7/10 hotel
while the reply still said 8.5. Two causes, both covered here:

* a filter that skipped a candidate's remaining random draws re-rolled every later one;
* an id that did not carry everything that sets a price could name two sets of terms.
"""

from __future__ import annotations

import re

import pytest

from travel_concierge import inventory, offercache, store, telemetry
from travel_concierge.tools import hotels as t_hotels
from travel_concierge.tools import itinerary as t_itinerary

STAY = ("LIS", "2026-11-16", "2026-11-20")
DIGEST = re.compile(r"-[0-9a-f]{6}$")


def _hotels(*stay: str, guests: int = 1, **limits) -> dict[str, dict]:
    stay = stay or STAY
    return {o.offer_id: o.to_dict() for o in inventory.search_hotels(*stay, guests=guests, limit=100, **limits)}


def _stem(offer_id: str) -> str:
    return DIGEST.sub("", offer_id)


def test_the_saved_reproduction_no_longer_re_rolls_a_hotel():
    """Codex's offline reproduction: LIS, 16–20 November 2026, one guest."""
    unfiltered, filtered = _hotels(), _hotels(min_rating=8.5)
    tr0 = [o for i, o in unfiltered.items() if _stem(i) == "ht-LIS-TR0-1116"]
    # The unfiltered terms are unchanged: the ones on the booked rehearsal itinerary.
    assert [(o["guest_rating"], o["price_usd"]) for o in tr0] == [(7.0, 241.52)]
    # The minimum now only selects: 7.0 does not qualify, and nothing is re-rolled to 8.5.
    assert not any(_stem(i) == "ht-LIS-TR0-1116" for i in filtered)
    assert filtered == {i: o for i, o in unfiltered.items() if o["guest_rating"] >= 8.5}
    assert len(filtered) == 4


@pytest.mark.parametrize("limits", [
    {"min_rating": 8.0}, {"max_nightly": 90.0}, {"min_rating": 7.5, "max_nightly": 120.0},
])
def test_hotel_limits_only_select(limits):
    def passes(o: dict) -> bool:
        return (o["guest_rating"] >= limits.get("min_rating", 0)
                and o["nightly_usd"] <= limits.get("max_nightly", float("inf")))

    unfiltered = _hotels()
    filtered = _hotels(**limits)
    assert filtered, "a vacuous filter would prove nothing"
    assert filtered == {i: o for i, o in unfiltered.items() if passes(o)}


def test_flight_and_activity_caps_only_select():
    flights = {o.offer_id: o.to_dict() for o in inventory.search_flights("BCN", "LIS", "2026-11-16", limit=6)}
    cap = sorted(o["price_usd"] for o in flights.values())[len(flights) // 2]
    capped = {o.offer_id: o.to_dict() for o in inventory.search_flights("BCN", "LIS", "2026-11-16", limit=6, max_price=cap)}
    assert capped and capped == {i: o for i, o in flights.items() if o["price_usd"] <= cap}

    activities = {o.offer_id: o.to_dict() for o in inventory.search_activities("LIS", limit=20)}
    cap = sorted(o["price_usd"] for o in activities.values())[len(activities) // 2]
    capped = {o.offer_id: o.to_dict() for o in inventory.search_activities("LIS", limit=20, max_price=cap)}
    assert capped and capped == {i: o for i, o in activities.items() if o["price_usd"] <= cap}


def test_the_same_query_is_byte_identical():
    assert _hotels(min_rating=8.0) == _hotels(min_rating=8.0)
    assert ([o.to_dict() for o in inventory.search_flights("BCN", "LIS", "2026-11-16")]
            == [o.to_dict() for o in inventory.search_flights("BCN", "LIS", "2026-11-16")])


@pytest.mark.parametrize("first, second", [
    pytest.param(dict(stay=STAY), dict(stay=("LIS", "2026-11-16", "2026-11-19")), id="a-night-shorter"),
    pytest.param(dict(stay=STAY), dict(stay=STAY, guests=2), id="another-guest"),
    pytest.param(dict(stay=STAY), dict(stay=("LIS", "2027-11-16", "2027-11-20")), id="a-year-later"),
])
def test_one_hotel_id_never_names_two_sets_of_terms(first, second):
    a = _hotels(*first["stay"], guests=first.get("guests", 1))
    b = _hotels(*second["stay"], guests=second.get("guests", 1))
    shared_stems = {_stem(i) for i in a} & {_stem(i) for i in b}
    assert shared_stems, "the readable part is the same hotel"
    for offer_id in set(a) & set(b):
        assert a[offer_id] == b[offer_id]
    assert {i for i in a if _stem(i) in shared_stems}.isdisjoint(b), "different terms, same id"


def test_activity_and_flight_ids_carry_their_terms():
    plain = {o.offer_id for o in inventory.search_activities("LIS", limit=20)}
    dated = {o.offer_id for o in inventory.search_activities("LIS", limit=20, on_date="2026-11-17")}
    party = {o.offer_id for o in inventory.search_activities("LIS", limit=20, travellers=2)}
    assert {_stem(i) for i in plain} == {_stem(i) for i in dated} == {_stem(i) for i in party}
    assert plain.isdisjoint(dated) and plain.isdisjoint(party)

    one_way = {o.offer_id for o in inventory.search_flights("BCN", "LIS", "2026-11-16")}
    round_trip = {o.offer_id for o in inventory.search_flights("BCN", "LIS", "2026-11-16", return_date="2026-11-20")}
    business = {o.offer_id for o in inventory.search_flights("BCN", "LIS", "2026-11-16", cabin="business")}
    assert one_way.isdisjoint(round_trip) and one_way.isdisjoint(business)


def _bind(turn: str) -> None:
    store.set_current_user("traveller-hotel")
    telemetry.bind_session("s-hotel", "traveller-hotel", turn)


@pytest.mark.usefixtures("clean_store")
async def test_search_cache_and_add_keep_the_terms_the_traveller_was_shown():
    """The observed sequence, through the tools: a filtered search, an unfiltered one, an add."""
    _bind("turn-swap")
    trip = (await t_itinerary.create_itinerary(*STAY, travellers=1))["itinerary"]
    filtered = await t_hotels.search_hotels(*STAY, guests=1, min_rating=8.5, limit=10)
    unfiltered = await t_hotels.search_hotels(*STAY, guests=1, limit=10)
    shown_filtered = {h["offer_id"]: h for h in filtered["hotels"]}
    shown_unfiltered = {h["offer_id"]: h for h in unfiltered["hotels"]}

    # Every id both searches returned carries the same terms in both.
    for offer_id in set(shown_filtered) & set(shown_unfiltered):
        assert shown_filtered[offer_id] == shown_unfiltered[offer_id]
    # And the cache still resolves each filtered id to what the filtered search showed.
    for offer_id, shown in shown_filtered.items():
        assert await offercache.resolve(offer_id) == shown

    # The 7/10 hotel from the unfiltered search cannot be added in the turn that asked for 8.5.
    (tr0,) = [h for h in unfiltered["hotels"] if _stem(h["offer_id"]) == "ht-LIS-TR0-1116"]
    refused = await t_itinerary.add_to_itinerary(trip["itinerary_id"], tr0["offer_id"])
    assert refused["status"] == "error" and refused["error_code"] == "hotel_below_requested_minimum"
    assert (refused["guest_rating"], refused["min_rating"]) == (7.0, 8.5)
    assert (await t_itinerary.get_trip_state(trip["itinerary_id"]))["itinerary"]["hotels"] == []

    # A qualifying hotel from the filtered search goes in with exactly the terms it was shown.
    pick = min(filtered["hotels"], key=lambda h: h["price_usd"])
    added = await t_itinerary.add_to_itinerary(trip["itinerary_id"], pick["offer_id"])
    assert added["added"] is True
    (stored,) = added["itinerary"]["hotels"]
    assert stored == shown_filtered[pick["offer_id"]]
    assert stored["guest_rating"] >= 8.5
    assert added["message"] == f"Added {pick['title']} (${pick['price_usd']:,.2f})."


@pytest.mark.usefixtures("clean_store")
async def test_the_hotel_limits_bind_one_turn_only():
    _bind("turn-one")
    trip = (await t_itinerary.create_itinerary(*STAY, travellers=1))["itinerary"]
    await t_hotels.search_hotels(*STAY, guests=1, max_nightly_usd=55.0, limit=10)
    unfiltered = await t_hotels.search_hotels(*STAY, guests=1, limit=10)
    dear = max(unfiltered["hotels"], key=lambda h: h["nightly_usd"])
    refused = await t_itinerary.add_to_itinerary(trip["itinerary_id"], dear["offer_id"])
    assert refused["error_code"] == "hotel_above_requested_nightly_cap"

    # A later turn is a later message: relaxing the limit is the traveller's to say there.
    _bind("turn-two")
    assert offercache.hotel_limits() == {}
    added = await t_itinerary.add_to_itinerary(trip["itinerary_id"], dear["offer_id"])
    assert added["added"] is True
