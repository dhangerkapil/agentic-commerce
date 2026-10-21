"""Destination discovery — the "I don't know where I want to go" entry point.

This is the tool that distinguishes a concierge from a booking form. A booking form
requires the traveller to already know the answer; a concierge takes soft, partial,
sometimes contradictory constraints and proposes candidates *with reasons*.
"""

from __future__ import annotations

from typing import Any

from .. import inventory
from . import ToolError, travel_tool


@travel_tool("discovery")
async def search_destinations(
    interests: list[str] | None = None,
    month: int | None = None,
    budget_band: str | None = None,
    region: str | None = None,
    family_trip: bool = False,
    limit: int = 5,
) -> dict[str, Any]:
    """Suggest destinations matching a traveller's interests, timing and budget.

    Use this when the traveller has not decided where to go, or is choosing between
    options. Every suggestion comes back with the reasons it matched and any caveats,
    which should be the basis of the recommendation given to the traveller.

    Args:
        interests: What the trip is for — e.g. ``["food", "history", "beaches"]``.
        month: Month of travel, 1-12. Drives seasonality and weather.
        budget_band: ``"budget"``, ``"moderate"`` or ``"premium"``.
        region: Optional region filter, e.g. ``"Southern Europe"``.
        family_trip: Whether children are travelling.
        limit: Maximum suggestions to return, 1-10.
    """
    if month is not None and not 1 <= int(month) <= 12:
        raise ToolError(
            "invalid_month",
            f"Month must be between 1 and 12, got {month}.",
            "Ask the traveller which month they plan to travel.",
        )
    if budget_band and budget_band.strip().lower() not in ("budget", "moderate", "premium"):
        raise ToolError(
            "invalid_budget_band",
            f"Budget band must be budget, moderate or premium, got {budget_band!r}.",
            "Map the traveller's budget to one of the three bands.",
        )

    limit = max(1, min(int(limit or 5), 10))
    results = inventory.discover_destinations(
        interests=interests,
        month=int(month) if month else None,
        budget_band=budget_band,
        region=region,
        family=bool(family_trip),
        limit=limit,
    )

    if not results:
        # An empty result is a *finding*, not a failure. The remedy tells the agent
        # how to widen the search rather than leaving it to guess, which is the
        # difference between a graceful recovery and a dead-end turn.
        raise ToolError(
            "no_matches",
            "No destinations in the catalogue match all of those constraints.",
            "Relax one constraint — usually the month or the region — and search again.",
            interests=interests or [],
            month=month,
            budget_band=budget_band,
            region=region,
        )

    return {
        "count": len(results),
        "destinations": results,
        "applied_filters": {
            "interests": interests or [],
            "month": month,
            "budget_band": budget_band,
            "region": region,
            "family_trip": bool(family_trip),
        },
        "note": "Simulated destination catalogue. Ranking reasons are in match_reasons.",
    }


@travel_tool("discovery")
async def get_destination_details(destination: str) -> dict[str, Any]:
    """Look up one destination: seasonality, costs, visa note, walkability, interests.

    Use this before proposing an itinerary, to ground statements about weather,
    typical daily spend and entry requirements in retrieved facts rather than
    recollection.

    Args:
        destination: City name or three-letter code, e.g. ``"Lisbon"`` or ``"LIS"``.
    """
    dest = inventory.destination(destination)
    if not dest:
        known = ", ".join(sorted(d["city"] for d in inventory.destinations()))
        raise ToolError(
            "unknown_destination",
            f"{destination!r} is not in the catalogue.",
            f"Choose from: {known}",
            requested=destination,
        )

    return {
        "destination_id": dest["id"],
        "city": dest["city"],
        "country": dest["country"],
        "region": dest["region"],
        "summary": dest["summary"],
        "airports": dest["airports"],
        "interests": dest["interests"],
        "best_months": dest["best_months"],
        "shoulder_months": dest.get("shoulder_months", []),
        "average_high_c_by_month": dest.get("avg_high_c", {}),
        "cost_band": dest["cost_band"],
        "daily_budget_usd": dest["daily_budget_usd"],
        "visa_note": dest["visa_note"],
        "walkability_1_5": dest["walkability"],
        "family_friendly_1_5": dest["family_friendly"],
        "note": "Simulated destination data. Visa notes are illustrative and not legal advice.",
    }
