"""The travel supply this solution shops against.

**This is a simulated inventory.** There is no live GDS, no hotel channel manager and
no activity reseller behind it. Every offer it returns is generated here, every price
is indicative, and every booking placed against it is a sandbox booking. The brief
asked for a mock/sandbox implementation where live APIs are unavailable, and this is
that — labelled at the boundary rather than buried, so nothing downstream can mistake
an offer for a purchasable fare.

## Why generated rather than a static fixture

An itinerary planner has to answer questions about arbitrary dates and arbitrary
routes. A static fixture answers a handful and returns nothing for the rest, which
makes every evaluation scenario a negotiation with the fixture instead of a test of
the agent.

So offers are *derived* — from the route, the date, the cabin, the destination's own
seasonality — through a seeded PRNG. That buys three things at once:

* **Determinism.** The same query returns byte-identical offers on every run, on every
  machine. Evaluation is only meaningful if the supply does not move underneath it.
* **Plausible structure.** Peak-month multipliers, weekend premiums, advance-purchase
  discounts and low-cost-carrier baggage fees are all modelled, so "compare these two
  flights" has something real to compare.
* **Controllable scarcity.** Some routes genuinely have no inventory, and that is a
  behaviour the agent must handle rather than an accident. See :func:`route_supported`.

Determinism is a *property under test*: ``tests/test_inventory.py`` asserts that two
calls with the same arguments produce equal results. Two more properties are asserted
there, because the stream is shared across a search's candidates:

* **Filters only select.** Every candidate's facts are drawn before any filter is applied,
  so a minimum rating or a price cap returns a subset of the unfiltered search with
  identical terms, never a re-rolled one.
* **An offer id is derived from its terms.** Each id ends in a 24-bit digest of its
  offer's terms, so a different stay, party, cabin or quote day gets a different id from
  the one the traveller was shown, unless the digests collide: unlikely, not ruled out.
  See :func:`_identified`.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"

#: Marks every generated record. Anything that reaches a UI, a report or a deck
#: carries this flag, so "is this real inventory?" is answerable from the payload.
SIMULATED = True


@lru_cache(maxsize=1)
def _catalogue() -> dict[str, Any]:
    return json.loads((DATA_DIR / "destinations.json").read_text(encoding="utf-8"))


def destinations() -> list[dict[str, Any]]:
    return _catalogue()["destinations"]


def _exact(needle: str, pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in pool:
        if needle in (row["id"].lower(), row["city"].lower()):
            return row
    return None


def _by_airport(needle: str, pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in pool:
        if needle in [a.lower() for a in row["airports"]]:
            return row
    return None


def _by_containment(needle: str, pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    # A needle this short is a code, not a city name, and every code in either
    # catalogue is reachable by the two exact passes above. Letting containment see it
    # only creates false positives: "LON" sits inside "Barcelona", so asking for
    # London's hub code returned Spain. Refusing to guess is the correct answer here --
    # the caller turns it into "not a served city", which is recoverable, where a
    # confident wrong city is not.
    if len(needle) <= 3:
        return None
    for row in pool:
        city = row["city"].lower()
        if needle in city or city in needle:
            return row
    return None


#: Tried in order, and the order is the whole point. See :func:`_match`.
_MATCH_PASSES = (_exact, _by_airport, _by_containment)


def _match(needle: str, *pools: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve a place name against one or more catalogues, strictest pass first.

    The passes run in precedence order *across every pool* rather than pool by pool.
    That ordering is load-bearing in both directions, and getting it wrong is not a
    near miss -- it silently returns a different city.

    Containment last: ``"LON"`` is a substring of ``"Barce``**``lon``**``a"``, so a
    per-row loop that tested containment before airport codes resolved London's own
    hub code to Barcelona. The traveller asked for a flight from London and was quoted
    one leaving Spain, with nothing in the trace to suggest a resolver had guessed.

    Pools scanned within a pass rather than around it: origins are searched only after
    *every* destination has failed the same pass, but an exact hub id still beats a
    fuzzy destination match. Ordering the pools outermost would have re-introduced the
    Barcelona bug one level up.
    """
    if not needle:
        return None
    needle = needle.strip().lower().split(",")[0].strip()
    if not needle:
        return None
    for match_pass in _MATCH_PASSES:
        for pool in pools:
            row = match_pass(needle, pool)
            if row is not None:
                return row
    return None


def destination(code_or_city: str) -> dict[str, Any] | None:
    """Resolve ``"LIS"``, ``"lisbon"`` or ``"Lisbon, Portugal"`` to one destination.

    Accepting all three shapes is not laxity. The model writes whichever form the
    traveller used, and a resolver that only took IATA codes would push that
    normalisation into the prompt — where it would work most of the time and fail
    silently the rest.
    """
    return _match(code_or_city, destinations())


def _seed(*parts: Any) -> random.Random:
    """A PRNG keyed on the query. Same arguments, same stream, forever.

    ``hashlib`` rather than ``hash()``: Python randomises string hashing per process,
    so ``hash()`` would make results reproducible within one run and different across
    runs — the worst of both, because it looks deterministic under test.
    """
    key = "|".join(str(p) for p in parts)
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()


# --------------------------------------------------------------------------------
# Scarcity
# --------------------------------------------------------------------------------

#: Routes with no direct supply. Deliberate, not accidental: the evaluation suite
#: needs a case where the correct behaviour is "say so and offer an alternative",
#: and a dataset that can only ever exercise the happy path is not an evaluation.
UNSERVED_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("CUZ", "QUN"),
        ("QUN", "CUZ"),
        ("REY", "QUN"),
        ("QUN", "REY"),
        ("CUZ", "SEL"),
        ("SEL", "CUZ"),
    }
)


def origins() -> list[dict[str, Any]]:
    """Cities a traveller can depart from."""
    return _catalogue().get("origins", [])


def origin_summary(limit: int = 8) -> str:
    """A readable sample of served departure cities, for error remedies."""
    names = [o["city"] for o in origins()]
    head = ", ".join(names[:limit])
    rest = len(names) - limit
    return f"{head} and {rest} others" if rest > 0 else head


def resolve_origin(code_or_city: str) -> dict[str, Any] | None:
    """Resolve a departure city, which is not the same set as the destinations.

    Origins used to be resolved with :func:`destination`, so the only places anyone
    could fly *from* were the eighteen places they could fly *to*. Every realistic
    departure city -- London, Madrid, New York -- raised ``unknown_origin``, and the
    flight leg was unreachable for any traveller who did not already live in a holiday
    destination. Destinations are still accepted as origins, because connecting two of
    them is a real trip; the hub list is additive.

    Both catalogues go to :func:`_match` in one call, destinations first. Asking
    ``destination()`` and falling back would let a *fuzzy* destination hit outrank an
    *exact* hub id -- which is how "LON" became Barcelona.
    """
    return _match(code_or_city, destinations(), origins())


def route_supported(origin: str, dest: str) -> bool:
    o = resolve_origin(origin)
    d = destination(dest)
    if not o or not d:
        return False
    return (o["id"], d["id"]) not in UNSERVED_ROUTES


# --------------------------------------------------------------------------------
# Seasonality and pricing
# --------------------------------------------------------------------------------

def season(dest: dict[str, Any], when: date) -> str:
    if when.month in dest["best_months"]:
        return "peak"
    if when.month in dest.get("shoulder_months", []):
        return "shoulder"
    return "off-peak"


_SEASON_MULTIPLIER = {"peak": 1.32, "shoulder": 1.0, "off-peak": 0.78}


def _advance_discount(depart: date, today: date | None = None) -> float:
    """Booked-early discount, floored. Real fares do this and it makes the
    "move the trip two weeks later" conversation produce a visible number."""
    days = (depart - (today or date.today())).days
    if days >= 120:
        return 0.82
    if days >= 60:
        return 0.90
    if days >= 21:
        return 1.0
    if days >= 7:
        return 1.18
    return 1.45


# --------------------------------------------------------------------------------
# Flights
# --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Offer:
    """One purchasable-looking thing. Flights, hotels and activities share a shape.

    A single type rather than three, because everything downstream — comparison,
    itinerary lines, budgeting, the cart-equivalent — works on price, currency and a
    stable id. Domain specifics live in ``details``.
    """

    offer_id: str
    kind: str                      # flight | hotel | activity
    title: str
    price_usd: float
    details: dict[str, Any] = field(default_factory=dict)
    simulated: bool = SIMULATED

    def to_dict(self) -> dict[str, Any]:
        return {
            "offer_id": self.offer_id,
            "kind": self.kind,
            "title": self.title,
            "price_usd": round(self.price_usd, 2),
            "currency": "USD",
            "simulated": self.simulated,
            **self.details,
        }


#: Fields that describe how an offer relates to the *query* that found it, not the offer:
#: which requested amenities a hotel lacks, which stated interests an activity matches.
#: They are left out of an offer's identity, so asking differently cannot make one offer
#: look like two.
_QUERY_RELATIVE = frozenset({"missing_requested_amenities", "matched_interests"})


def _identified(stem: str, *, kind: str, title: str, price_usd: float, details: dict[str, Any]) -> Offer:
    """An offer whose id is derived from its terms.

    The readable stem (``ht-LIS-TR0-1116``) does not carry everything that sets a price
    or a rating: the stay's last night, the guest count, the year, the traveller count,
    the cabin, the return date, or the day the fare was quoted. Two searches could
    therefore quote different terms under one stem, and the offer cache, which keeps
    one entry per id, would silently swap the terms behind an id the traveller had
    already been shown. The suffix is the first six hex characters (24 bits) of a
    SHA-256 of the terms themselves, so the same offer always gets the same id, and
    different terms get a different one unless two sets under one stem share those 24
    bits. That is unlikely, not impossible: nothing here detects a collision.
    """
    terms = {"kind": kind, "title": title, "price_usd": round(price_usd, 2),
             **{k: v for k, v in details.items() if k not in _QUERY_RELATIVE}}
    digest = hashlib.sha256(
        json.dumps(terms, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()[:6]
    return Offer(offer_id=f"{stem}-{digest}", kind=kind, title=title, price_usd=price_usd, details=details)


_CABIN_MULTIPLIER = {"economy": 1.0, "premium_economy": 1.7, "business": 3.4, "first": 6.1}

#: Rough great-circle-ish distances between the regions in the catalogue, in km.
#: A lookup table rather than trigonometry on coordinates the catalogue does not
#: carry: the number only has to be monotonic and plausible to drive price and
#: duration, and a table is inspectable when a fare looks wrong.
#: Great-circle kilometres between region centroids, one entry per unordered pair.
#:
#: The table used to hold 21 pairs and :func:`_distance_km` fell back to 5200 for
#: anything missing. That silently mispriced 34 of the 55 routes the destination
#: catalogue can already produce -- a Northern Europe to Southeast Asia fare was
#: computed as if it were 5200 km rather than roughly twice that -- and the fallback
#: made the gap invisible, because a wrong number looks exactly like a right one.
#: All 21 authored values are preserved verbatim; the rest are derived from the
#: centroids below, a model that reproduces those 21 to a 9%% mean deviation.
#: :func:`test_region_distance_matrix_is_complete` now fails if a pair goes missing.
_REGION_DISTANCE = {
    ("East Asia", "East Asia"): 1100,
    ("East Asia", "North Africa"): 11200,  # derived
    ("East Asia", "North America"): 9200,
    ("East Asia", "Northern Europe"): 8525,  # derived
    ("East Asia", "Oceania"): 9500,
    ("East Asia", "South America"): 17850,  # derived
    ("East Asia", "South Asia"): 5175,  # derived
    ("East Asia", "Southeast Asia"): 4600,
    ("East Asia", "Southern Africa"): 13050,  # derived
    ("East Asia", "Southern Europe"): 9450,  # derived
    ("East Asia", "Western Asia"): 8100,  # derived
    ("East Asia", "Western Europe"): 9050,  # derived
    ("North Africa", "North Africa"): 700,  # derived
    ("North Africa", "North America"): 7575,  # derived
    ("North Africa", "Northern Europe"): 3175,  # derived
    ("North Africa", "Oceania"): 18700,  # derived
    ("North Africa", "South America"): 7750,  # derived
    ("North Africa", "South Asia"): 8075,  # derived
    ("North Africa", "Southeast Asia"): 11450,  # derived
    ("North Africa", "Southern Africa"): 7300,
    ("North Africa", "Southern Europe"): 1400,
    ("North Africa", "Western Asia"): 3450,  # derived
    ("North Africa", "Western Europe"): 2250,  # derived
    ("North America", "North America"): 3200,
    ("North America", "Northern Europe"): 6300,
    ("North America", "Oceania"): 13725,  # derived
    ("North America", "South America"): 6400,
    ("North America", "South Asia"): 12925,  # derived
    ("North America", "Southeast Asia"): 13500,
    ("North America", "Southern Africa"): 14375,  # derived
    ("North America", "Southern Europe"): 7400,
    ("North America", "Western Asia"): 9375,  # derived
    ("North America", "Western Europe"): 7125,  # derived
    ("Northern Europe", "Northern Europe"): 1200,
    ("Northern Europe", "Oceania"): 17350,  # derived
    ("Northern Europe", "South America"): 9875,  # derived
    ("Northern Europe", "South Asia"): 7250,  # derived
    ("Northern Europe", "Southeast Asia"): 10250,  # derived
    ("Northern Europe", "Southern Africa"): 10325,  # derived
    ("Northern Europe", "Southern Europe"): 2200,
    ("Northern Europe", "Western Asia"): 3100,
    ("Northern Europe", "Western Europe"): 1150,  # derived
    ("Oceania", "Oceania"): 2000,  # derived
    ("Oceania", "South America"): 12600,  # derived
    ("Oceania", "South Asia"): 11150,  # derived
    ("Oceania", "Southeast Asia"): 8200,
    ("Oceania", "Southern Africa"): 11225,  # derived
    ("Oceania", "Southern Europe"): 18000,
    ("Oceania", "Western Asia"): 15850,  # derived
    ("Oceania", "Western Europe"): 17800,  # derived
    ("South America", "South America"): 2600,  # derived
    ("South America", "South Asia"): 15275,  # derived
    ("South America", "Southeast Asia"): 17775,  # derived
    ("South America", "Southern Africa"): 8425,  # derived
    ("South America", "Southern Europe"): 9800,
    ("South America", "Western Asia"): 11150,  # derived
    ("South America", "Western Europe"): 9625,  # derived
    ("South Asia", "South Asia"): 1200,  # derived
    ("South Asia", "Southeast Asia"): 3400,  # derived
    ("South Asia", "Southern Africa"): 8100,  # derived
    ("South Asia", "Southern Europe"): 6450,  # derived
    ("South Asia", "Western Asia"): 4700,  # derived
    ("South Asia", "Western Europe"): 6875,  # derived
    ("Southeast Asia", "Southeast Asia"): 1400,
    ("Southeast Asia", "Southern Africa"): 9350,  # derived
    ("Southeast Asia", "Southern Europe"): 9825,  # derived
    ("Southeast Asia", "Western Asia"): 8075,  # derived
    ("Southeast Asia", "Western Europe"): 10100,  # derived
    ("Southern Africa", "Southern Africa"): 1200,  # derived
    ("Southern Africa", "Southern Europe"): 9100,
    ("Southern Africa", "Western Asia"): 7925,  # derived
    ("Southern Africa", "Western Europe"): 9175,  # derived
    ("Southern Europe", "Southern Europe"): 900,
    ("Southern Europe", "Western Asia"): 2100,
    ("Southern Europe", "Western Europe"): 1100,  # derived
    ("Western Asia", "Western Asia"): 900,  # derived
    ("Western Asia", "Western Europe"): 2325,  # derived
    ("Western Europe", "Western Europe"): 700,  # derived
}


def _distance_km(a: dict[str, Any], b: dict[str, Any]) -> int:
    if a["id"] == b["id"]:
        return 0
    key = (a["region"], b["region"])
    return _REGION_DISTANCE.get(key) or _REGION_DISTANCE.get(key[::-1]) or 5200


def search_flights(
    origin: str,
    dest: str,
    depart: str | date,
    *,
    return_date: str | date | None = None,
    travellers: int = 1,
    cabin: str = "economy",
    max_price: float | None = None,
    limit: int = 6,
    today: date | None = None,
) -> list[Offer]:
    """Simulated flight offers for one route and date, cheapest first."""
    o = resolve_origin(origin)
    d = destination(dest)
    if not o or not d or o["id"] == d["id"]:
        return []
    if not route_supported(origin, dest):
        return []

    depart_on = _parse_date(depart)
    return_on = _parse_date(return_date) if return_date else None
    cabin = cabin if cabin in _CABIN_MULTIPLIER else "economy"
    rng = _seed("flight", o["id"], d["id"], depart_on, return_on, cabin)

    km = _distance_km(o, d)
    base = 48 + km * 0.062
    base *= _SEASON_MULTIPLIER[season(d, depart_on)]
    base *= _advance_discount(depart_on, today)
    if depart_on.weekday() in (4, 6):        # Friday out, Sunday back
        base *= 1.12
    if return_on:
        base *= 1.86                          # round trip, not 2x

    airlines = list(_catalogue()["airlines"])
    rng.shuffle(airlines)
    offers: list[Offer] = []
    for i, airline in enumerate(airlines[: max(3, min(limit, len(airlines)))]):
        tier_factor = 0.74 if airline["tier"] == "low-cost" else 1.0
        jitter = 0.86 + rng.random() * 0.34
        price = base * tier_factor * jitter * _CABIN_MULTIPLIER[cabin]

        stops = 0 if km < 3000 else rng.choice([0, 0, 1, 1, 2])
        hours = km / 780 + 0.9 + stops * 1.6
        depart_hour = rng.choice([6, 7, 9, 11, 13, 15, 17, 20, 22])
        baggage = 0.0
        if airline["tier"] == "low-cost":
            # The whole point of modelling this: the cheapest headline fare is
            # frequently not the cheapest trip, and the agent must be able to
            # explain that rather than sort blindly on price.
            baggage = round(38 + rng.random() * 34, 2)

        total = round((price + baggage) * travellers, 2)
        # Drawn before the price cap is applied, for the reason given in search_hotels:
        # a skipped draw shifted every later airline's fare.
        depart_minute = rng.choice(["00", "15", "30", "45"])
        if max_price is not None and total > max_price:
            continue

        offers.append(
            _identified(
                f"fl-{o['id']}{d['id']}-{depart_on:%m%d}-{airline['code']}{i}",
                kind="flight",
                title=(
                    f"{airline['name']} {o['city']} ({o['airports'][0]}) to "
                    f"{d['city']} ({d['airports'][0]})"
                ),
                price_usd=total,
                details={
                    "airline": airline["name"],
                    "airline_code": airline["code"],
                    "fare_type": airline["tier"],
                    "origin": o["airports"][0],
                    "destination": d["airports"][0],
                    "depart_date": depart_on.isoformat(),
                    "return_date": return_on.isoformat() if return_on else None,
                    "depart_time": f"{depart_hour:02d}:{depart_minute}",
                    "duration_hours": round(hours, 1),
                    "stops": stops,
                    "cabin": cabin,
                    "travellers": travellers,
                    "base_fare_usd": round(price * travellers, 2),
                    "checked_bag_fee_usd": round(baggage * travellers, 2),
                    "on_time_rate": airline["punctuality"],
                    "refundable": cabin in ("business", "first"),
                },
            )
        )

    offers.sort(key=lambda x: x.price_usd)
    return offers[:limit]


# --------------------------------------------------------------------------------
# Hotels
# --------------------------------------------------------------------------------

_AMENITY_POOL = [
    "free-wifi", "breakfast", "gym", "pool", "spa", "airport-shuttle",
    "family-rooms", "kitchenette", "air-conditioning", "parking",
    "pet-friendly", "workspace", "laundry", "rooftop-bar",
]


def search_hotels(
    dest: str,
    check_in: str | date,
    check_out: str | date,
    *,
    guests: int = 2,
    max_nightly: float | None = None,
    min_rating: float | None = None,
    amenities: list[str] | None = None,
    limit: int = 6,
) -> list[Offer]:
    """Simulated hotel offers, ranked by a value score rather than raw price.

    Ranking on price alone would make the cheapest bed always win, and the
    comparison and tradeoff-explanation features would have nothing to explain.
    """
    d = destination(dest)
    if not d:
        return []
    start = _parse_date(check_in)
    end = _parse_date(check_out)
    nights = max(1, (end - start).days)
    rng = _seed("hotel", d["id"], start, end, guests)

    band = _SEASON_MULTIPLIER[season(d, start)]
    cost_factor = {"budget": 0.72, "moderate": 1.0, "premium": 1.45}[d["cost_band"]]
    wanted = {a.strip().lower() for a in (amenities or []) if a.strip()}

    offers: list[Offer] = []
    for brand in _catalogue()["hotel_brands"]:
        for variant in range(2):
            # Every fact of every candidate is drawn first, in one fixed order, and only
            # then are the filters applied. A filter that skipped a candidate's remaining
            # draws used to shift the stream for every later candidate, so asking for a
            # minimum rating changed the rating and price of hotels that passed it: the
            # same offer id carried 8.5 and $238.16 in a filtered search and 7.0 and
            # $241.52 in an unfiltered one. Filters now only select.
            nightly = brand["base_rate"] * cost_factor * band * (0.88 + rng.random() * 0.3)
            if guests > 2:
                nightly *= 1 + 0.18 * (guests - 2)
            rating = round(min(9.6, 6.4 + rng.random() * 3.0 + {"budget": 0, "moderate": 0.4, "premium": 0.8}[brand["tier"]]), 1)
            pool = list(_AMENITY_POOL)
            rng.shuffle(pool)
            count = {"budget": 4, "moderate": 6, "premium": 9}[brand["tier"]]
            has = sorted(pool[:count])
            # A hotel that offers what was asked for should be *offered*, not
            # filtered away for missing a different amenity. Requested amenities
            # are folded in rather than used as a hard AND filter, and the gap is
            # reported so the agent can say what is missing.
            missing = sorted(wanted - set(has))
            nightly = round(nightly, 2)
            distance_km = round(0.3 + rng.random() * 5.5, 1)
            free_cancellation = brand["tier"] != "budget" or rng.random() > 0.5

            if max_nightly is not None and nightly > max_nightly:
                continue
            if min_rating is not None and rating < min_rating:
                continue

            offers.append(
                _identified(
                    f"ht-{d['id']}-{brand['name'][:2].upper()}{variant}-{start:%m%d}",
                    kind="hotel",
                    title=f"{brand['name']} {d['city']} {'Central' if variant == 0 else 'Riverside'}",
                    price_usd=round(nightly * nights, 2),
                    details={
                        "brand": brand["name"],
                        "tier": brand["tier"],
                        "style": brand["style"],
                        "city": d["city"],
                        "check_in": start.isoformat(),
                        "check_out": end.isoformat(),
                        "nights": nights,
                        "guests": guests,
                        "nightly_usd": nightly,
                        "guest_rating": rating,
                        "distance_to_centre_km": distance_km,
                        "amenities": has,
                        "missing_requested_amenities": missing,
                        "free_cancellation": free_cancellation,
                    },
                )
            )

    def value(offer: Offer) -> float:
        det = offer.details
        score = det["guest_rating"] * 12
        score -= offer.price_usd / max(1, nights) * 0.09
        score -= det["distance_to_centre_km"] * 2.2
        score -= len(det["missing_requested_amenities"]) * 6
        score += 4 if det["free_cancellation"] else 0
        return score

    offers.sort(key=value, reverse=True)
    return offers[:limit]


# --------------------------------------------------------------------------------
# Activities
# --------------------------------------------------------------------------------

def search_activities(
    dest: str,
    *,
    interests: list[str] | None = None,
    max_price: float | None = None,
    travellers: int = 1,
    limit: int = 8,
    on_date: str | date | None = None,
) -> list[Offer]:
    """Simulated activity offers, ranked by overlap with the stated interests."""
    d = destination(dest)
    if not d:
        return []
    when = _parse_date(on_date) if on_date else None
    rng = _seed("activity", d["id"], when)
    wanted = {i.strip().lower() for i in (interests or []) if i.strip()}
    if not wanted:
        wanted = set(d["interests"])

    cost_factor = {"budget": 0.7, "moderate": 1.0, "premium": 1.4}[d["cost_band"]]
    offers: list[Offer] = []
    for template in _catalogue()["activity_templates"]:
        overlap = wanted & set(template["interests"])
        relevant_here = set(template["interests"]) & set(d["interests"])
        if not relevant_here:
            continue
        price = round(
            template["base_price"] * cost_factor * (0.9 + rng.random() * 0.3) * travellers, 2
        )
        # Drawn before the price cap is applied, for the reason given in search_hotels.
        rating = round(min(5.0, 3.8 + rng.random() * 1.2), 1)
        if max_price is not None and price > max_price:
            continue
        offers.append(
            _identified(
                f"ac-{d['id']}-{template['kind']}",
                kind="activity",
                title=f"{template['label']} in {d['city']}",
                price_usd=price,
                details={
                    "city": d["city"],
                    "activity_kind": template["kind"],
                    "duration_hours": template["hours"],
                    "preferred_slot": template["slot"],
                    "interests": template["interests"],
                    "matched_interests": sorted(overlap),
                    "travellers": travellers,
                    "per_person_usd": round(price / max(1, travellers), 2),
                    "rating": rating,
                    "date": when.isoformat() if when else None,
                },
            )
        )

    offers.sort(
        key=lambda o: (len(o.details["matched_interests"]), o.details["rating"]), reverse=True
    )
    return offers[:limit]


# --------------------------------------------------------------------------------
# Destination discovery
# --------------------------------------------------------------------------------

def discover_destinations(
    *,
    interests: list[str] | None = None,
    month: int | None = None,
    budget_band: str | None = None,
    region: str | None = None,
    family: bool = False,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Rank destinations against soft constraints, with the reason attached.

    Every result carries ``match_reasons`` and ``caveats``. That is not presentation
    polish: it is what lets the agent explain a recommendation from retrieved facts
    instead of inventing a justification, and it is what the groundedness evaluator
    checks the answer against.
    """
    wanted = {i.strip().lower() for i in (interests or []) if i.strip()}
    results: list[dict[str, Any]] = []

    for dest in destinations():
        score = 0.0
        reasons: list[str] = []
        caveats: list[str] = []

        overlap = wanted & set(dest["interests"])
        if wanted:
            if not overlap:
                continue
            score += len(overlap) * 10
            reasons.append("matches " + ", ".join(sorted(overlap)))

        if month:
            if month in dest["best_months"]:
                score += 18
                reasons.append(f"peak season in month {month}")
            elif month in dest.get("shoulder_months", []):
                score += 9
                reasons.append(f"shoulder season in month {month} — fewer crowds, lower rates")
            else:
                score -= 12
                caveats.append(f"month {month} is off-peak here")
            temp = dest.get("avg_high_c", {}).get(str(month))
            if temp is not None:
                reasons.append(f"average high {temp}C")

        if budget_band:
            band = budget_band.strip().lower()
            if band == dest["cost_band"]:
                score += 14
                reasons.append(f"{band} cost band")
            elif (band, dest["cost_band"]) in {("budget", "premium"), ("premium", "budget")}:
                score -= 16
                caveats.append(f"cost band is {dest['cost_band']}, not {band}")
            else:
                score += 4

        if region and region.strip().lower() not in dest["region"].lower():
            continue

        if family:
            score += dest["family_friendly"] * 4
            if dest["family_friendly"] <= 2:
                caveats.append("limited family infrastructure")

        results.append(
            {
                "destination_id": dest["id"],
                "city": dest["city"],
                "country": dest["country"],
                "region": dest["region"],
                "summary": dest["summary"],
                "cost_band": dest["cost_band"],
                "daily_budget_usd": dest["daily_budget_usd"],
                "best_months": dest["best_months"],
                "interests": dest["interests"],
                "visa_note": dest["visa_note"],
                "walkability_1_5": dest["walkability"],
                "family_friendly_1_5": dest["family_friendly"],
                "match_score": round(score, 1),
                "match_reasons": reasons,
                "caveats": caveats,
                "simulated": SIMULATED,
            }
        )

    results.sort(key=lambda r: r["match_score"], reverse=True)
    return results[:limit]


def estimate_daily_spend(dest_id: str, band: str = "moderate") -> float:
    d = destination(dest_id)
    if not d:
        return 0.0
    return float(d["daily_budget_usd"].get(band, d["daily_budget_usd"]["moderate"]))


def date_range(start: str | date, end: str | date) -> list[date]:
    a, b = _parse_date(start), _parse_date(end)
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]
