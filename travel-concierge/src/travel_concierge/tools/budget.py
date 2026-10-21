"""Budgeting, cost estimation and offer comparison.

All arithmetic here is done in :mod:`pricing`, not by the model. These tools exist so
that a statement like "you are $340 over budget, and dropping the cooking class closes
$95 of it" is a *retrieved* fact with line items behind it.
"""

from __future__ import annotations

from typing import Any

from .. import offercache, pricing, telemetry
from . import ToolError, travel_tool
from .itinerary import _load, _mutate


@travel_tool("budget")
async def price_itinerary(itinerary_id: str, spend_band: str = "moderate") -> dict[str, Any]:
    """Total an itinerary, with every line item that contributed.

    Returns two totals and they mean different things: ``booked_total_usd`` is what
    the selected flights, hotels and activities cost; ``estimated_total_usd`` adds
    typical daily spend for meals, local transport and incidentals. Quote the second
    when the traveller asks what the trip will cost, and say that it includes
    estimated daily spend.

    Args:
        itinerary_id: The itinerary to price.
        spend_band: Daily spending style — ``budget``, ``moderate`` or ``premium``.
    """
    band = (spend_band or "moderate").strip().lower()
    if band not in ("budget", "moderate", "premium"):
        raise ToolError("invalid_spend_band", f"Spend band must be budget, moderate or premium, got {spend_band!r}.",
                        "Default to moderate unless the traveller indicated otherwise.")

    doc = await _load(itinerary_id)
    priced = pricing.price_itinerary(doc, spend_band=band)
    return {
        "itinerary_id": itinerary_id,
        "total_usd": priced["estimated_total_usd"],
        **priced,
        "note": (
            "booked_total_usd covers selected items only. estimated_total_usd adds "
            "typical daily spend and is the figure to quote as the cost of the trip."
        ),
    }


@travel_tool("budget")
async def check_budget(
    itinerary_id: str,
    budget_usd: float | None = None,
    spend_band: str = "moderate",
) -> dict[str, Any]:
    """Check an itinerary against a budget and return concrete ways to close any gap.

    Each remedy names a real item and the exact saving removing or downgrading it
    produces. Offer them as options; do not apply them without asking.

    Args:
        itinerary_id: The itinerary to check.
        budget_usd: The budget. Omit to use the one set on the itinerary.
        spend_band: Daily spending style — ``budget``, ``moderate`` or ``premium``.
    """
    result: dict[str, Any] = {}

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # The verdict is recomputed alongside the write. Pricing an itinerary read a
        # moment ago and then reporting "within budget" about the itinerary as it is
        # now are two different claims, and only the second is the one the traveller is
        # being told — which matters here precisely because the sibling tool running in
        # the same batch is the one that just added a flight to it.
        nonlocal result
        budget = budget_usd if budget_usd is not None else doc.get("budget_usd")
        if not budget:
            raise ToolError(
                "no_budget",
                "No budget has been set for this itinerary.",
                "Ask the traveller what they want to spend, then call this again with "
                "budget_usd.",
            )
        if float(budget) <= 0:
            raise ToolError("invalid_budget", f"Budget must be positive, got {budget}.",
                            "Confirm the budget with the traveller.")

        result = pricing.check_budget(
            doc, float(budget), spend_band=(spend_band or "moderate").lower()
        )

        # A stated budget is remembered on the itinerary so later tools can report
        # against it without the agent carrying the number through the conversation —
        # but not once the trip is booked. "Did I stay inside what I wanted to spend?"
        # is a fair question to ask afterwards and is answered above from the booked
        # contents; rewriting the target on a record that has already been charged
        # would be editing the history to agree with the answer.
        if (
            budget_usd is not None
            and doc.get("status") != "booked"
            and doc.get("budget_usd") != round(float(budget_usd), 2)
        ):
            doc["budget_usd"] = round(float(budget_usd), 2)
            return None
        # Nothing to write. Returning a value takes the no-write path out of
        # ``_mutate``; the caller reads ``result``, not this.
        return {"unchanged": True}

    # ``mutable=False``: this tool answers a question about a booked trip as readily as
    # a draft one, and the branch above is what keeps it from *editing* a booked one.
    await _mutate(itinerary_id, decide, mutable=False)

    telemetry.business_event(
        "budget_checked",
        itinerary_id=itinerary_id,
        within_budget=result["within_budget"],
        utilisation_pct=result["utilisation_pct"],
        budget_usd=result["budget_usd"],
    )
    return {"itinerary_id": itinerary_id, **result}


@travel_tool("comparison")
async def compare_offers(offer_ids: list[str], priorities: list[str] | None = None) -> dict[str, Any]:
    """Rank offers the traveller is choosing between and explain the tradeoffs.

    Use this when the traveller is deciding between two or more options. It returns a
    ranking with the reason for each position, plus a pairwise ``tradeoffs`` list —
    what you give up by taking the cheaper one. Base the explanation on those fields.

    Args:
        offer_ids: Two or more ``offer_id`` values from earlier searches.
        priorities: What matters to this traveller — any of ``price``, ``speed``,
            ``rating``, ``location``, ``flexibility``, ``comfort``.
    """
    if not offer_ids or len(offer_ids) < 2:
        raise ToolError("too_few_offers", "Comparing needs at least two offer ids.",
                        "Search again and pass two or more offer_id values.")

    resolved: list[dict[str, Any]] = []
    missing: list[str] = []
    for offer_id in offer_ids[:8]:
        offer = await offercache.resolve(offer_id)
        (resolved if offer else missing).append(offer or offer_id)  # type: ignore[arg-type]

    if len(resolved) < 2:
        raise ToolError(
            "offers_not_available",
            "Fewer than two of those offers were shown in this conversation.",
            "Run the relevant search again and compare ids from its results.",
            missing=missing,
        )

    kinds = {str(o.get("kind")) for o in resolved}
    if len(kinds) > 1:
        # Ranking a flight against a hotel produces a number with no meaning. Refusing
        # is more useful than a confident nonsense ordering.
        raise ToolError(
            "mixed_offer_kinds",
            f"Cannot compare across {', '.join(sorted(kinds))} — the criteria do not line up.",
            "Compare flights with flights, hotels with hotels.",
        )

    result = pricing.compare(resolved, priorities=priorities)
    return {
        "compared": len(resolved),
        "kind": kinds.pop(),
        "unavailable_offer_ids": missing,
        **result,
        "note": "Ranking is computed from the offer fields. tradeoffs explains each step down the list.",
    }


@travel_tool("budget")
async def estimate_trip_cost(
    destination: str,
    days: int,
    travellers: int = 1,
    spend_band: str = "moderate",
) -> dict[str, Any]:
    """Ballpark what a trip would cost before anything has been selected.

    Use this early, when the traveller asks "what would a week in Lisbon run me?".
    It covers daily spend and typical lodging only — it does not include flights,
    which depend on where they are flying from. Say so when quoting it.

    Args:
        destination: City name or three-letter code.
        days: Length of the trip in days.
        travellers: Number of travellers.
        spend_band: ``budget``, ``moderate`` or ``premium``.
    """
    from .. import inventory

    dest = inventory.destination(destination)
    if not dest:
        raise ToolError("unknown_destination", f"{destination!r} is not in the catalogue.",
                        "Use search_destinations to pick a supported city.")
    days = max(1, min(int(days or 1), 90))
    travellers = max(1, min(int(travellers or 1), 9))
    band = (spend_band or "moderate").strip().lower()
    if band not in ("budget", "moderate", "premium"):
        band = "moderate"

    daily = inventory.estimate_daily_spend(dest["id"], band)
    ground = round(daily * days * travellers, 2)
    return {
        "destination": dest["city"],
        "days": days,
        "travellers": travellers,
        "spend_band": band,
        "daily_per_person_usd": daily,
        "ground_cost_usd": ground,
        "excludes": ["flights", "travel insurance", "visa fees"],
        "cost_band": dest["cost_band"],
        "note": (
            "Indicative daily-spend estimate for a simulated catalogue. Excludes "
            "flights — search_flights for those."
        ),
    }
