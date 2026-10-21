"""Flight search over the simulated inventory."""

from __future__ import annotations

from datetime import date
from typing import Any

from .. import inventory, offercache
from . import ToolError, travel_tool

_CABINS = ("economy", "premium_economy", "business", "first")


def _validate_date(value: str, field: str) -> date:
    try:
        return inventory._parse_date(value)
    except (ValueError, TypeError) as exc:
        raise ToolError(
            "invalid_date",
            f"{field} must be an ISO date like 2026-04-18, got {value!r}.",
            "Ask the traveller for the date, or restate it as YYYY-MM-DD.",
        ) from exc


@travel_tool("flights")
async def search_flights(
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str | None = None,
    travellers: int = 1,
    cabin: str = "economy",
    max_price_usd: float | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Find flights for a route and date. Returns priced options, cheapest first.

    Prices are all-in for the party: the returned ``price_usd`` already multiplies by
    ``travellers`` and already includes any checked-bag fee. Quote that figure, not a
    per-person one, unless the traveller asks.

    Args:
        origin: Departure city or code, e.g. ``"Vancouver"`` or ``"VAN"``.
        destination: Arrival city or code.
        depart_date: Outbound date, ``YYYY-MM-DD``.
        return_date: Return date for a round trip. Omit for one-way.
        travellers: Number of travellers, 1-9.
        cabin: ``economy``, ``premium_economy``, ``business`` or ``first``.
        max_price_usd: Optional ceiling on the total for the whole party.
        limit: Maximum options to return, 1-10.
    """
    o = inventory.resolve_origin(origin)
    d = inventory.destination(destination)
    if not o:
        # Naming the served cities matters more here than anywhere else in the module.
        # The old remedy was "ask the traveller which city they are flying from", which
        # is what the agent had just done — so a traveller departing from an unserved
        # city was asked the same question again, and the conversation went nowhere.
        raise ToolError("unknown_origin", f"{origin!r} is not a served origin.",
                        "Offer the traveller a served departure city: "
                        f"{inventory.origin_summary()}.")
    if not d:
        raise ToolError("unknown_destination", f"{destination!r} is not a served destination.",
                        "Use search_destinations to find a supported destination.")
    if o["id"] == d["id"]:
        raise ToolError("same_city", "Origin and destination are the same city.",
                        "Confirm where the traveller is departing from.")

    out = _validate_date(depart_date, "depart_date")
    back = _validate_date(return_date, "return_date") if return_date else None
    if back and back < out:
        raise ToolError(
            "dates_reversed",
            f"Return date {back} is before departure {out}.",
            "Confirm the travel dates with the traveller.",
        )

    travellers = max(1, min(int(travellers or 1), 9))
    cabin = (cabin or "economy").strip().lower()
    if cabin not in _CABINS:
        raise ToolError("invalid_cabin", f"Cabin must be one of {', '.join(_CABINS)}.",
                        "Default to economy unless the traveller asked otherwise.")

    if not inventory.route_supported(o["id"], d["id"]):
        # Structural unavailability — no amount of retrying or loosening filters will
        # produce a result. Saying so explicitly is what stops the agent burning three
        # more turns re-searching the same route with different dates.
        raise ToolError(
            "route_not_served",
            f"There is no direct service between {o['city']} and {d['city']} in this inventory.",
            "Tell the traveller directly, and offer either a different origin or a "
            "nearby destination from search_destinations.",
            origin=o["city"],
            destination=d["city"],
            retryable=False,
        )

    offers = inventory.search_flights(
        o["id"], d["id"], out,
        return_date=back,
        travellers=travellers,
        cabin=cabin,
        max_price=max_price_usd,
        limit=max(1, min(int(limit or 5), 10)),
    )

    if not offers:
        raise ToolError(
            "no_flights_within_constraints",
            (f"No {cabin} flights {o['city']} to {d['city']} on {out} "
             + (f"under ${max_price_usd:,.0f}." if max_price_usd else "were returned.")),
            "Offer to raise the budget, shift the date, or drop to a lower cabin.",
            origin=o["city"], destination=d["city"], date=out.isoformat(),
            max_price_usd=max_price_usd, cabin=cabin, retryable=True,
        )

    rows = [offer.to_dict() for offer in offers]
    # Everything shown is recorded server-side, so ``add_to_itinerary`` can resolve an
    # id without the model restating a price. See ``offercache`` for why that matters.
    await offercache.remember(rows, kind="flight")
    cheapest = min(rows, key=lambda r: r["price_usd"])
    fastest = min(rows, key=lambda r: (r["stops"], r["duration_hours"]))

    return {
        "count": len(rows),
        "offers_returned": len(rows),
        "flights": rows,
        "cheapest_offer_id": cheapest["offer_id"],
        "fastest_offer_id": fastest["offer_id"],
        "route": f"{o['city']} → {d['city']}",
        "season": inventory.season(d, out),
        "travellers": travellers,
        "cabin": cabin,
        "note": (
            "Simulated inventory — not bookable with any airline. price_usd is the "
            "party total including bag fees where they apply."
        ),
    }
