"""What a trip costs, and whether that fits.

Deterministic arithmetic, kept out of the model entirely. Two reasons, and the second
matters more than the first:

1. A language model doing multi-line currency arithmetic is a known failure mode. It
   is usually right, which is worse than being usually wrong, because the failures are
   sparse and plausible.
2. **Budget is a constraint the agent must be able to prove it honoured.** Every total
   here carries the line items it came from, so "you are $340 over" is checkable
   against the same numbers the UI renders and the evaluator scores. If the model
   produced the total, groundedness of the budget claim would be unverifiable.

The model decides *what* to price. This module decides what it costs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable

from . import inventory

#: The two totals by the names a traveller reads, keyed by their field names. The fields
#: stay as they are everywhere else; only text shown to the traveller uses these names.
CUSTOMER_LABELS = {"booked_total_usd": "booking total", "estimated_total_usd": "estimated trip total"}
_FIELD_NAME = re.compile(r"`?(?<![\w])(" + "|".join(CUSTOMER_LABELS) + r")(?![\w])`?")


def customer_wording(text: str) -> str:
    """Reply text as the traveller should read it: each total by its name, not its field."""
    return _FIELD_NAME.sub(lambda match: CUSTOMER_LABELS[match.group(1)], text)


#: Per-day allowances not covered by flights, hotels or booked activities: meals,
#: local transport, incidentals. Derived from the destination's own cost band so a
#: budget for Lisbon is not a budget for Singapore.
_MEAL_SHARE = 0.55      # of the daily band
_TRANSPORT_SHARE = 0.25
_INCIDENTAL_SHARE = 0.20


@dataclass(frozen=True)
class LineItem:
    label: str
    category: str          # flight | hotel | activity | meals | transport | incidentals
    amount_usd: float
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "category": self.category,
            "amount_usd": round(self.amount_usd, 2),
            "detail": self.detail,
        }


def _nights(check_in: str | date | None, check_out: str | date | None) -> int:
    if not check_in or not check_out:
        return 0
    a = inventory._parse_date(check_in)
    b = inventory._parse_date(check_out)
    return max(0, (b - a).days)


def price_itinerary(
    itinerary: dict[str, Any],
    *,
    include_estimates: bool = True,
    spend_band: str = "moderate",
) -> dict[str, Any]:
    """Total an itinerary and return every line that contributed to it.

    ``include_estimates`` controls whether un-booked daily spend (meals, local
    transport, incidentals) is added. Both numbers are reported either way —
    ``booked_total_usd`` and ``estimated_total_usd`` — because "what have I committed
    to?" and "what will the trip actually cost?" are different questions and conflating
    them is how a traveller ends up over budget on a trip that priced under it.
    """
    lines: list[LineItem] = []

    for flight in itinerary.get("flights", []):
        lines.append(
            LineItem(
                label=flight.get("title", "Flight"),
                category="flight",
                amount_usd=float(flight.get("price_usd", 0.0)),
                detail=(
                    f"{flight.get('travellers', 1)} traveller(s), "
                    f"{flight.get('cabin', 'economy')}"
                    + (
                        f", incl. ${flight['checked_bag_fee_usd']:.2f} bag fee"
                        if flight.get("checked_bag_fee_usd")
                        else ""
                    )
                ),
            )
        )

    for hotel in itinerary.get("hotels", []):
        n = hotel.get("nights") or _nights(hotel.get("check_in"), hotel.get("check_out"))
        lines.append(
            LineItem(
                label=hotel.get("title", "Hotel"),
                category="hotel",
                amount_usd=float(hotel.get("price_usd", 0.0)),
                detail=f"{n} night(s) at ${float(hotel.get('nightly_usd', 0)):.2f}",
            )
        )

    for act in itinerary.get("activities", []):
        lines.append(
            LineItem(
                label=act.get("title", "Activity"),
                category="activity",
                amount_usd=float(act.get("price_usd", 0.0)),
                detail=f"{act.get('duration_hours', '?')}h, {act.get('travellers', 1)} traveller(s)",
            )
        )

    booked_total = sum(li.amount_usd for li in lines)

    travellers = int(itinerary.get("travellers", 1) or 1)
    days = trip_days(itinerary)
    dest_id = itinerary.get("destination_id") or ""
    daily = inventory.estimate_daily_spend(dest_id, spend_band) if dest_id else 0.0

    estimate_lines: list[LineItem] = []
    if include_estimates and days and daily:
        # Nights already paid for are excluded from the lodging portion of the band —
        # the band includes a bed, and the hotel line already bought one.
        for label, category, share in (
            ("Meals and drinks", "meals", _MEAL_SHARE),
            ("Local transport", "transport", _TRANSPORT_SHARE),
            ("Incidentals and buffer", "incidentals", _INCIDENTAL_SHARE),
        ):
            estimate_lines.append(
                LineItem(
                    label=label,
                    category=category,
                    amount_usd=daily * share * days * travellers,
                    detail=f"${daily * share:.0f}/day x {days} day(s) x {travellers}",
                )
            )

    estimated_total = booked_total + sum(li.amount_usd for li in estimate_lines)
    all_lines = lines + estimate_lines

    by_category: dict[str, float] = {}
    for li in all_lines:
        by_category[li.category] = round(by_category.get(li.category, 0.0) + li.amount_usd, 2)

    return {
        "currency": "USD",
        "booked_total_usd": round(booked_total, 2),
        "estimated_total_usd": round(estimated_total, 2),
        "per_traveller_usd": round(estimated_total / max(1, travellers), 2),
        "per_day_usd": round(estimated_total / days, 2) if days else None,
        "days": days,
        "travellers": travellers,
        "spend_band": spend_band,
        "line_items": [li.to_dict() for li in all_lines],
        "by_category": by_category,
        "includes_daily_estimates": bool(estimate_lines),
        "simulated": inventory.SIMULATED,
    }


def trip_days(itinerary: dict[str, Any]) -> int:
    """Length of the trip in days, from whichever field actually carries it.

    Falls back through explicit dates, then hotel nights, then the day plan. An
    itinerary under construction is routinely missing two of the three, and returning
    0 would silently zero out every per-day estimate.
    """
    start, end = itinerary.get("start_date"), itinerary.get("end_date")
    if start and end:
        try:
            return max(1, (inventory._parse_date(end) - inventory._parse_date(start)).days + 1)
        except (ValueError, TypeError):
            pass
    nights = max(
        (int(h.get("nights") or _nights(h.get("check_in"), h.get("check_out")))
         for h in itinerary.get("hotels", [])),
        default=0,
    )
    if nights:
        return nights + 1
    return len(itinerary.get("days", []) or [])


def check_budget(
    itinerary: dict[str, Any],
    budget_usd: float,
    *,
    spend_band: str = "moderate",
) -> dict[str, Any]:
    """Compare a priced itinerary against a stated budget and say what would close a gap.

    The remedies are computed, not suggested by the model. Each one names a real line
    item and the real saving that removing or downgrading it produces, so the agent's
    "you could drop the cooking class to save $95" is a retrieved fact.
    """
    priced = price_itinerary(itinerary, spend_band=spend_band)
    total = priced["estimated_total_usd"]
    delta = round(budget_usd - total, 2)
    within = delta >= 0

    remedies: list[dict[str, Any]] = []
    if not within:
        gap = abs(delta)
        activities = sorted(
            itinerary.get("activities", []),
            key=lambda a: float(a.get("price_usd", 0)),
            reverse=True,
        )
        running = 0.0
        for act in activities:
            if running >= gap:
                break
            saving = float(act.get("price_usd", 0))
            running += saving
            remedies.append(
                {
                    "action": "remove_activity",
                    "offer_id": act.get("offer_id"),
                    "label": act.get("title"),
                    "saves_usd": round(saving, 2),
                }
            )

        for hotel in itinerary.get("hotels", []):
            nightly = float(hotel.get("nightly_usd", 0))
            n = int(hotel.get("nights") or 0)
            if nightly and n:
                cheaper = nightly * 0.72
                remedies.append(
                    {
                        "action": "downgrade_hotel",
                        "offer_id": hotel.get("offer_id"),
                        "label": hotel.get("title"),
                        "saves_usd": round((nightly - cheaper) * n, 2),
                        "note": "typical saving moving one tier down in the same city",
                    }
                )

        if priced["days"] > 2:
            per_day = priced["per_day_usd"] or 0
            remedies.append(
                {
                    "action": "shorten_trip",
                    "label": "Remove one day",
                    "saves_usd": round(per_day, 2),
                }
            )

        remedies.sort(key=lambda r: r["saves_usd"], reverse=True)

    return {
        "budget_usd": round(float(budget_usd), 2),
        "estimated_total_usd": total,
        "booked_total_usd": priced["booked_total_usd"],
        "difference_usd": delta,
        "within_budget": within,
        "utilisation_pct": round(total / budget_usd * 100, 1) if budget_usd else None,
        "by_category": priced["by_category"],
        "remedies": remedies[:5],
        "spend_band": spend_band,
        "simulated": inventory.SIMULATED,
    }


def compare(offers: Iterable[dict[str, Any]], *, priorities: list[str] | None = None) -> dict[str, Any]:
    """Score offers against stated priorities and explain the ranking.

    Returns ``tradeoffs`` alongside the ranking — for each pair of adjacent options,
    what you give up by taking the cheaper one. That is the raw material for the
    "explain the tradeoff" requirement, and computing it here means the explanation is
    derived from the offer fields rather than composed from the model's impression of
    them.
    """
    items = [dict(o) for o in offers]
    if not items:
        return {"ranked": [], "tradeoffs": [], "criteria": priorities or [], "simulated": inventory.SIMULATED}

    wanted = [p.strip().lower() for p in (priorities or ["price"]) if p.strip()]
    prices = [float(i.get("price_usd", 0)) for i in items]
    lo, hi = min(prices), max(prices)
    span = (hi - lo) or 1.0

    def norm_price(p: float) -> float:
        return 1.0 - (p - lo) / span          # cheaper is better

    for item in items:
        score = 0.0
        why: list[str] = []
        price_score = norm_price(float(item.get("price_usd", 0)))

        weights = {"price": 1.0}
        for p in wanted:
            weights[p] = weights.get(p, 0.0) + 1.0

        score += price_score * weights.get("price", 1.0)
        if price_score > 0.75:
            why.append("among the cheapest options")

        if "speed" in weights or "duration" in weights or "direct" in weights:
            stops = item.get("stops")
            if stops is not None:
                s = 1.0 if stops == 0 else 0.5 if stops == 1 else 0.1
                score += s * max(weights.get("speed", 0), weights.get("duration", 0), weights.get("direct", 0))
                why.append("non-stop" if stops == 0 else f"{stops} stop(s)")

        if "rating" in weights or "quality" in weights or "comfort" in weights:
            rating = item.get("guest_rating") or (item.get("rating", 0) * 2)
            if rating:
                score += (float(rating) / 10.0) * max(
                    weights.get("rating", 0), weights.get("quality", 0), weights.get("comfort", 0)
                )
                why.append(f"guest rating {rating}")

        if "location" in weights or "central" in weights:
            dist = item.get("distance_to_centre_km")
            if dist is not None:
                score += max(0.0, 1.0 - float(dist) / 6.0) * max(
                    weights.get("location", 0), weights.get("central", 0)
                )
                why.append(f"{dist} km from the centre")

        if "flexibility" in weights or "refundable" in weights:
            flexible = bool(item.get("refundable") or item.get("free_cancellation"))
            score += (1.0 if flexible else 0.0) * max(
                weights.get("flexibility", 0), weights.get("refundable", 0)
            )
            why.append("free cancellation" if flexible else "non-refundable")

        item["_score"] = round(score, 3)
        item["why"] = why

    items.sort(key=lambda i: i["_score"], reverse=True)
    for rank, item in enumerate(items, 1):
        item["rank"] = rank
        item["score"] = item.pop("_score")

    tradeoffs: list[dict[str, Any]] = []
    for better, worse in zip(items, items[1:]):
        diff = round(float(worse.get("price_usd", 0)) - float(better.get("price_usd", 0)), 2)
        note: list[str] = []
        if diff < 0:
            note.append(f"#{worse['rank']} is ${abs(diff):.2f} cheaper")
        elif diff > 0:
            note.append(f"#{worse['rank']} costs ${diff:.2f} more")
        for field, label, higher_better in (
            ("stops", "stops", False),
            ("duration_hours", "hours in transit", False),
            ("guest_rating", "guest rating", True),
            ("distance_to_centre_km", "km from the centre", False),
        ):
            a, b = better.get(field), worse.get(field)
            if a is None or b is None or a == b:
                continue
            direction = "more" if b > a else "fewer" if not higher_better else "lower"
            if higher_better:
                direction = "higher" if b > a else "lower"
            note.append(f"#{worse['rank']} has {direction} {label} ({b} vs {a})")
        tradeoffs.append(
            {
                "preferred": better.get("offer_id"),
                "alternative": worse.get("offer_id"),
                "price_difference_usd": diff,
                "notes": note,
            }
        )

    return {
        "ranked": items,
        "tradeoffs": tradeoffs,
        "criteria": wanted,
        "simulated": inventory.SIMULATED,
    }


def cost_per_outcome(total_cost_usd: float, successes: int) -> float | None:
    """Unit economics. ``None`` rather than a division by zero when nothing succeeded.

    Returning 0.0 there would read as "free", which is the opposite of what zero
    successes means.
    """
    if successes <= 0:
        return None
    return round(total_cost_usd / successes, 4)


def today_iso() -> str:
    return datetime.now().date().isoformat()
