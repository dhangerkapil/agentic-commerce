"""Activity and experience search over the simulated inventory."""

from __future__ import annotations

from typing import Any

from .. import inventory, offercache
from . import ToolError, travel_tool
from .flights import _validate_date


@travel_tool("activities")
async def search_activities(
    destination: str,
    interests: list[str] | None = None,
    on_date: str | None = None,
    travellers: int = 1,
    max_price_usd: float | None = None,
    limit: int = 6,
) -> dict[str, Any]:
    """Find things to do in a city, ranked by fit with the traveller's interests.

    Each result carries ``preferred_slot`` (morning/afternoon/evening) and
    ``duration_hours``. Use both when laying out a day so the plan is physically
    possible rather than a list of things that all happen at once.

    Args:
        destination: City name or three-letter code.
        interests: What the traveller enjoys. Omit to use the city's own strengths.
        on_date: Optional date, ``YYYY-MM-DD``.
        travellers: Number of people, 1-9. Prices returned are the party total.
        max_price_usd: Optional ceiling on the party total per activity.
        limit: Maximum options to return, 1-12.
    """
    d = inventory.destination(destination)
    if not d:
        raise ToolError("unknown_destination", f"{destination!r} is not in the catalogue.",
                        "Use search_destinations to pick a supported city.")

    when = _validate_date(on_date, "on_date") if on_date else None
    travellers = max(1, min(int(travellers or 1), 9))

    offers = inventory.search_activities(
        d["id"],
        interests=interests,
        max_price=max_price_usd,
        travellers=travellers,
        limit=max(1, min(int(limit or 6), 12)),
        on_date=when,
    )

    if not offers:
        raise ToolError(
            "no_activities_within_constraints",
            f"No activities in {d['city']} matched those interests within the price cap.",
            f"{d['city']} is strongest for: {', '.join(d['interests'])}. Offer those, "
            "or raise the price cap.",
            city=d["city"],
            city_strengths=d["interests"],
            retryable=True,
        )

    rows = [offer.to_dict() for offer in offers]
    await offercache.remember(rows, kind="activity")
    by_slot: dict[str, list[str]] = {}
    for row in rows:
        by_slot.setdefault(row["preferred_slot"], []).append(row["offer_id"])

    return {
        "count": len(rows),
        "offers_returned": len(rows),
        "activities": rows,
        "city": d["city"],
        "travellers": travellers,
        "by_time_slot": by_slot,
        "note": (
            "Simulated inventory. price_usd is the party total; per_person_usd is per "
            "traveller. Use preferred_slot and duration_hours to build a workable day."
        ),
    }
