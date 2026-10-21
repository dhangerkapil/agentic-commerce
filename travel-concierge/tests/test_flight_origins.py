"""Departure cities, and the distance table that prices the route between them.

Two defects motivated this file, both found by running a real journey against the
deployed service rather than by reading the code.

The first: a traveller said they were flying from Madrid and the agent could not price
a single flight. ``search_flights`` resolved its ``origin`` with
:func:`inventory.destination`, so the only cities anyone could depart *from* were the
eighteen cities they could travel *to*. Madrid, London and New York are not holiday
destinations in this catalogue, so they were not origins either, and the flight leg was
unreachable for anyone who did not already live somewhere on the itinerary. The agent
behaved well — it refused to invent a flight and said so — which is exactly why the bug
survived a suite this size: the failure looked like honesty.

The second was underneath it. :func:`inventory._distance_km` fell back to 5200 km for
any region pair the table did not define, and the table defined 21 of the 55 pairs the
destination catalogue could already produce. A Reykjavik to Bangkok fare was priced as
if the flight were 5200 km rather than roughly twice that. Nothing raised and nothing
logged, because a missing value was indistinguishable from a present one.

:func:`test_region_distance_matrix_is_complete` is the test that matters long-term. The
pricing bug was not that a number was wrong — it was that the table could go silently
incomplete, and adding one region to the catalogue would reintroduce it.
"""

from __future__ import annotations

import asyncio
from itertools import product

import pytest

from travel_concierge import inventory
from travel_concierge.tools.flights import search_flights
from travel_concierge.tools.itinerary import add_to_itinerary, create_itinerary

DEPART = "2027-03-14"
RETURN = "2027-03-21"


def _search(**kwargs):
    """Call the registered tool the way the agent does.

    ``@travel_tool`` converts a :class:`ToolError` into an error *result* rather than
    letting it propagate, so these tests assert on ``error_code`` instead of using
    ``pytest.raises``. Going through the wrapper is deliberate: it is the path the
    model actually takes, and the remedy string under test is only reachable there.
    """
    kwargs.setdefault("destination", "Lisbon")
    kwargs.setdefault("depart_date", DEPART)
    return asyncio.run(search_flights(**kwargs))


# --------------------------------------------------------------------------------
# Resolving a departure city
# --------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("Madrid", "MAD"),          # the city from the journey that found this
        ("London", "LON"),
        ("New York", "NYC"),
        ("Tokyo", "TYO"),
        ("madrid", "MAD"),          # the model passes through whatever was typed
        ("MAD", "MAD"),             # ... or the code
        ("LHR", "LON"),             # ... or an airport within the city
        ("Madrid, Spain", "MAD"),   # ... or the form with a country attached
    ],
)
def test_hub_cities_resolve_as_origins(spoken, expected):
    resolved = inventory.resolve_origin(spoken)
    assert resolved is not None, f"{spoken!r} did not resolve; this is the original bug"
    assert resolved["id"] == expected


@pytest.mark.parametrize("city", ["Lisbon", "Barcelona", "LIS", "Reykjavik"])
def test_destinations_are_still_valid_origins(city):
    """The hub list is additive. Flying Lisbon to Barcelona is a real trip."""
    assert inventory.resolve_origin(city) is not None


def test_a_hub_code_is_not_swallowed_by_a_city_that_contains_it():
    """``"LON"`` is a substring of "Barce**lon**a", and used to resolve to it.

    Found by :func:`test_the_tool_prices_a_flight_from_a_real_hub`, not by reading the
    resolver. ``search_flights`` resolves the spoken name, then passes the *id* down to
    the inventory, which resolves it a second time — so the offer came back departing
    from BCN while the route line said London. Both numbers were internally consistent
    and both were wrong.
    """
    assert inventory.resolve_origin("LON")["id"] == "LON"
    assert inventory.resolve_origin("LHR")["id"] == "LON"
    assert inventory.destination("LON") is None, (
        "a hub is not a destination, however much of it appears inside one"
    )


@pytest.mark.parametrize("code", ["LON", "PAR", "NYC", "MAD", "TYO", "DEL"])
def test_every_hub_id_round_trips_through_the_resolver(code):
    """The tool resolves twice — once on the spoken name, once on the id it produced.

    Any hub whose id does not survive the second pass quotes a flight from the wrong
    city, so this has to hold for all of them, not just the one that broke.
    """
    assert inventory.resolve_origin(code)["id"] == code


def test_an_unserved_city_still_resolves_to_nothing():
    """The fix must not turn the resolver into something that always says yes."""
    assert inventory.resolve_origin("Atlantis") is None
    assert inventory.resolve_origin("") is None


def test_origins_and_destinations_are_distinct_catalogues():
    dest_ids = {d["id"] for d in inventory.destinations()}
    origin_ids = {o["id"] for o in inventory.origins()}
    assert not (dest_ids & origin_ids), "a hub id collides with a destination id"
    assert len(origin_ids) == len(inventory.origins()), "duplicate origin id"


def test_every_origin_carries_the_fields_pricing_and_titles_read():
    """``region`` drives the fare; ``city`` and ``airports[0]`` go in the offer title."""
    known_regions = {r for pair in inventory._REGION_DISTANCE for r in pair}
    for o in inventory.origins():
        assert o["city"] and o["id"]
        assert o["airports"], f"{o['id']} has no airport to put in an offer title"
        assert o["region"] in known_regions, (
            f"{o['id']} is in region {o['region']!r}, which has no distances at all"
        )


def test_origin_summary_names_real_cities_without_running_long():
    summary = inventory.origin_summary()
    cities = {o["city"] for o in inventory.origins()}
    assert sum(city in summary for city in cities) >= 3
    assert len(summary) < 200, "this goes into a remedy the model reads, keep it short"


# --------------------------------------------------------------------------------
# The distance table
# --------------------------------------------------------------------------------

def test_region_distance_matrix_is_complete():
    """Every route the catalogue can produce must have a real distance.

    This is the guard the original bug needed. ``_distance_km`` returns 5200 for an
    undefined pair, so a gap does not raise — it quietly mis-prices a long-haul fare.
    Adding a region without adding its distances has to fail loudly, and this is where.
    """
    departure_regions = {o["region"] for o in inventory.origins()}
    departure_regions |= {d["region"] for d in inventory.destinations()}
    arrival_regions = {d["region"] for d in inventory.destinations()}

    missing = [
        (a, b)
        for a, b in product(sorted(departure_regions), sorted(arrival_regions))
        if a != b
        and (a, b) not in inventory._REGION_DISTANCE
        and (b, a) not in inventory._REGION_DISTANCE
    ]
    assert not missing, (
        f"{len(missing)} region pair(s) have no distance and would silently price at "
        f"the {inventory._distance_km({'region': 'nowhere'}, {'region': 'nowhen'})} km "
        f"fallback: {missing[:6]}"
    )


def test_long_haul_is_no_longer_priced_as_the_fallback():
    """The specific regression: this route used to come back as 5200 km."""
    km = inventory._distance_km(
        inventory.resolve_origin("Reykjavik"), inventory.destination("Bangkok")
    )
    assert km > 8000, f"Northern Europe to Southeast Asia priced at {km} km"


def test_distance_does_not_depend_on_direction():
    """The table stores one entry per unordered pair; the lookup must try both."""
    rey = inventory.resolve_origin("Reykjavik")
    bkk = inventory.destination("Bangkok")
    assert inventory._distance_km(rey, bkk) == inventory._distance_km(bkk, rey)


def test_no_region_pair_is_defined_twice_with_different_values():
    for (a, b), km in inventory._REGION_DISTANCE.items():
        mirror = inventory._REGION_DISTANCE.get((b, a))
        assert mirror in (None, km), f"{a}/{b} is defined as both {km} and {mirror}"


# --------------------------------------------------------------------------------
# The tool, end to end
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("origin", ["Madrid", "London", "New York", "Sydney"])
def test_the_tool_prices_a_flight_from_a_real_hub(clean_store, origin):
    result = _search(origin=origin, return_date=RETURN, travellers=2)

    assert result["status"] == "ok", result
    offers = result["flights"]
    assert offers, f"no flight offers from {origin}"

    expected_airport = inventory.resolve_origin(origin)["airports"][0]
    for offer in offers:
        assert offer["price_usd"] > 0
        assert offer["origin"] == expected_airport
        assert offer["simulated"] is True
    assert inventory.resolve_origin(origin)["city"] in result["route"]


def test_price_tracks_distance_across_two_real_origins(clean_store):
    """A transatlantic hop must cost more than an intra-European one, all else equal."""
    near = _search(origin="Madrid", return_date=RETURN, travellers=2)
    far = _search(origin="New York", return_date=RETURN, travellers=2)
    assert min(o["price_usd"] for o in far["flights"]) > min(
        o["price_usd"] for o in near["flights"]
    )


def test_an_unserved_origin_is_refused_and_the_remedy_names_real_cities(clean_store):
    """The old remedy told the agent to ask a question it had already asked.

    "Confirm where the traveller is departing from" was the entire reason the Madrid
    journey went in circles: the agent had just been told, and the only recovery on
    offer was to ask again. A remedy that names served cities ends the turn.
    """
    result = _search(origin="Atlantis")

    assert result["status"] == "error"
    assert result["error_code"] == "unknown_origin"
    remedy = result["remedy"]
    assert any(o["city"] in remedy for o in inventory.origins()), (
        f"the remedy must name served departure cities, got {remedy!r}"
    )


def test_same_city_is_still_refused(clean_store):
    result = _search(origin="Lisbon")
    assert result["error_code"] == "same_city"


def test_an_unknown_destination_is_still_refused(clean_store):
    """A hub is a place to leave from, not a place the catalogue can sell."""
    result = _search(origin="London", destination="Madrid")
    assert result["error_code"] == "unknown_destination"


def test_offers_are_deterministic(clean_store):
    """The catalogue is seeded so two evaluation runs stay comparable."""
    a = _search(origin="London")
    b = _search(origin="London")
    assert [o["offer_id"] for o in a["flights"]] == [o["offer_id"] for o in b["flights"]]
    assert [o["price_usd"] for o in a["flights"]] == [o["price_usd"] for o in b["flights"]]


def test_a_trip_created_from_a_hub_records_the_catalogue_city(clean_store):
    """``create_itinerary`` resolved its origin against destinations too.

    It does not fail loudly when that misses: ``origin_id`` is stored as ``None`` and
    whatever the model typed is dropped into ``origin_city``. The trip then has no
    origin the rest of the code can use, so every later flight search asks again - of a
    traveller who has already answered. Passing the lower-case name and the airport code
    is deliberate: both used to survive verbatim, which is what made the miss invisible.
    """
    for spoken, expected in (("madrid", "Madrid"), ("LHR", "London"), ("LIS", "Lisbon")):
        trip = asyncio.run(
            create_itinerary(
                destination="Kyoto", start_date=DEPART, end_date=RETURN, origin=spoken
            )
        )
        assert trip["itinerary"]["origin"] == expected, (
            f"{spoken!r} was stored as {trip['itinerary']['origin']!r}"
        )


def test_the_first_flight_added_settles_a_hub_origin(clean_store):
    """The backfill for a trip created before the traveller said where they were.

    It read the offer's departure airport through the destination catalogue, so for the
    hubs - which is most departures - it simply never fired, and the trip stayed
    origin-less for the rest of its life.

    One ``asyncio.run`` for the whole journey, unlike the searches above. The telemetry
    exporter holds an ``aiohttp`` session bound to the loop that created it, so a second
    ``asyncio.run`` touching it raises ``Event loop is closed`` - which ``@travel_tool``
    converts into a tidy ``internal_error`` result. The test then fails on a missing key
    and reads exactly like the product bug it is not.
    """
    async def journey():
        trip = await create_itinerary(
            destination="Kyoto", start_date=DEPART, end_date=RETURN
        )
        assert trip["itinerary"]["origin"] is None, "precondition: no origin yet"

        offers = await search_flights(
            origin="Madrid", destination="Kyoto",
            depart_date=DEPART, return_date=RETURN,
        )
        return await add_to_itinerary(
            trip["itinerary"]["itinerary_id"], offers["flights"][0]["offer_id"]
        )

    added = asyncio.run(journey())

    assert added["itinerary"]["origin"] == "Madrid", (
        f"origin after adding a Madrid flight: {added['itinerary'].get('origin')!r}"
    )
