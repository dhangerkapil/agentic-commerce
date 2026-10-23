"""Hotel search over the simulated inventory."""

from __future__ import annotations

from typing import Any

from .. import inventory, offercache
from . import ToolError, travel_tool
from .flights import _validate_date


@travel_tool("hotels")
async def search_hotels(
    destination: str,
    check_in: str,
    check_out: str,
    guests: int = 2,
    max_nightly_usd: float | None = None,
    min_rating: float | None = None,
    must_have: list[str] | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Find hotels in a city for a date range. Ranked by value, not by price alone.

    Results carry ``missing_requested_amenities``. A hotel is not filtered out for
    lacking a requested amenity — it is returned with the gap named, so the tradeoff
    can be put to the traveller instead of silently deciding for them.

    Args:
        destination: City name or three-letter code.
        check_in: Arrival date, ``YYYY-MM-DD``.
        check_out: Departure date, ``YYYY-MM-DD``.
        guests: Number of guests, 1-8.
        max_nightly_usd: Optional ceiling on the nightly rate.
        min_rating: Optional minimum guest rating, 0-10.
        must_have: Amenities the traveller asked for, e.g. ``["pool", "breakfast"]``.
        limit: Maximum options to return, 1-10.
    """
    d = inventory.destination(destination)
    if not d:
        raise ToolError("unknown_destination", f"{destination!r} is not in the catalogue.",
                        "Use search_destinations to pick a supported city.")

    start = _validate_date(check_in, "check_in")
    end = _validate_date(check_out, "check_out")
    if end <= start:
        raise ToolError(
            "invalid_stay",
            f"Check-out ({end}) must be after check-in ({start}).",
            "Confirm the dates — a stay must be at least one night.",
        )
    nights = (end - start).days
    if nights > 60:
        raise ToolError(
            "stay_too_long",
            f"A {nights}-night stay is beyond what this inventory prices.",
            "Split the trip into separate stays of 60 nights or fewer.",
        )

    guests = max(1, min(int(guests or 2), 8))
    # Recorded before the search, so a limit with no qualifying hotel still binds the turn.
    offercache.note_hotel_limits(min_rating=min_rating, max_nightly_usd=max_nightly_usd)
    offers = inventory.search_hotels(
        d["id"], start, end,
        guests=guests,
        max_nightly=max_nightly_usd,
        min_rating=min_rating,
        amenities=must_have,
        limit=max(1, min(int(limit or 5), 10)),
    )

    if not offers:
        raise ToolError(
            "no_hotels_within_constraints",
            f"No hotels in {d['city']} met those constraints for {start} to {end}.",
            "The nightly cap or the minimum rating is usually the binding one — "
            "offer to relax whichever the traveller cares about less.",
            city=d["city"], max_nightly_usd=max_nightly_usd, min_rating=min_rating,
            retryable=True,
        )

    rows = [offer.to_dict() for offer in offers]
    await offercache.remember(rows, kind="hotel")
    wanted = {a.strip().lower() for a in (must_have or []) if a.strip()}
    full_matches = [r for r in rows if not r["missing_requested_amenities"]]

    return {
        "count": len(rows),
        "offers_returned": len(rows),
        "hotels": rows,
        "city": d["city"],
        "nights": nights,
        "guests": guests,
        "best_value_offer_id": rows[0]["offer_id"],
        "cheapest_offer_id": min(rows, key=lambda r: r["price_usd"])["offer_id"],
        "requested_amenities": sorted(wanted),
        "fully_matching_amenities": [r["offer_id"] for r in full_matches],
        "note": (
            "Simulated inventory. price_usd is the total for the stay; nightly_usd is "
            "the per-night rate. Ordering is by value score, not price."
        ),
    }
