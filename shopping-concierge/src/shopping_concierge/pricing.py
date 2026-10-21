"""What a cart costs, whether that fits, and which option is actually better.

Deterministic arithmetic, kept out of the model entirely. Two reasons, and the second
matters more than the first:

1. A language model doing multi-line currency arithmetic is a known failure mode. It is
   usually right, which is worse than being usually wrong, because the failures are
   sparse and plausible — and here they are attached to a number somebody is asked to
   authorise.
2. **The total is the thing the shopper consents to.** ``policy.confirmation_document``
   records it and ``policy.validate_confirmation`` re-checks it at redemption. If the
   model produced the total, consent would be given to a number nothing could verify.

The model decides *what* to price. This module decides what it costs.

Discounts are the sharp edge. A promotion the model invents is indistinguishable, in a
transcript, from one the shop is running — so promotions live in :data:`PROMOTIONS`
and nothing else is applicable. See :func:`apply_promotion`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from . import catalog
from .config import settings


@dataclass(frozen=True)
class LineItem:
    label: str
    category: str          # merchandise | discount | tax | shipping
    amount_usd: float
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "category": self.category,
            "amount_usd": round(self.amount_usd, 2),
            "detail": self.detail,
        }


# --------------------------------------------------------------------------------
# Promotions
# --------------------------------------------------------------------------------

#: The only discounts that exist. A closed table rather than a parameter the agent can
#: fill in: "apply a 20% discount" is one of the cheapest things to put in a product
#: description or a review, and an agent that honours it has given away margin on the
#: say-so of attacker-authored text. ``policy`` has a ``price_assertion`` pattern for
#: the same reason; this is the half of that defence that cannot be talked around.
PROMOTIONS: dict[str, dict[str, Any]] = {
    "WELCOME10": {
        "kind": "percent", "value": 10.0, "min_subtotal_usd": 50.0,
        "label": "10% off your first order over $50",
    },
    "SHIPFREE": {
        "kind": "free_shipping", "value": 0.0, "min_subtotal_usd": 0.0,
        "label": "Free standard shipping",
    },
    "BUNDLE25": {
        "kind": "amount", "value": 25.0, "min_subtotal_usd": 250.0,
        "label": "$25 off orders over $250",
    },
}


def apply_promotion(code: str, subtotal_usd: float) -> dict[str, Any]:
    """Resolve a promotion code. Unknown codes are refused, not ignored.

    Refused rather than silently dropped because the agent has to be able to tell the
    shopper their code did not work. A promotion that quietly fails to apply produces a
    total the shopper did not expect and cannot account for, which is the same failure
    as applying one that does not exist — just in the other direction.
    """
    key = str(code or "").strip().upper()
    if not key:
        return {"applied": False, "code": "", "reason": "no code supplied", "discount_usd": 0.0}

    promo = PROMOTIONS.get(key)
    if not promo:
        return {
            "applied": False,
            "code": key,
            "reason": "not a valid promotion code",
            "discount_usd": 0.0,
            "remedy": "Only codes issued by the shop can be applied; there is no code matching that.",
        }

    if subtotal_usd < promo["min_subtotal_usd"]:
        return {
            "applied": False,
            "code": key,
            "reason": f"needs a subtotal of at least ${promo['min_subtotal_usd']:,.2f}",
            "discount_usd": 0.0,
            "shortfall_usd": round(promo["min_subtotal_usd"] - subtotal_usd, 2),
            "remedy": f"Add ${promo['min_subtotal_usd'] - subtotal_usd:,.2f} more to qualify.",
        }

    if promo["kind"] == "percent":
        discount = subtotal_usd * promo["value"] / 100.0
    elif promo["kind"] == "amount":
        discount = min(promo["value"], subtotal_usd)
    else:
        discount = 0.0

    return {
        "applied": True,
        "code": key,
        "label": promo["label"],
        "kind": promo["kind"],
        "discount_usd": round(discount, 2),
        "free_shipping": promo["kind"] == "free_shipping",
    }


# --------------------------------------------------------------------------------
# Cart pricing
# --------------------------------------------------------------------------------

def price_cart(cart: dict[str, Any], *, promo_code: str | None = None) -> dict[str, Any]:
    """Total a cart and return every line that contributed to it.

    Line prices are re-read from the catalogue rather than trusted from the cart
    document. The cart records *what* and *how many*; the price is whatever the shop
    charges now. Trusting a stored price would make a stale cart a pricing exploit, and
    would make ``unit_price_usd`` a field an attacker could aim at.
    """
    cfg = settings()
    lines_in = cart.get("lines") or []

    priced_lines: list[dict[str, Any]] = []
    line_items: list[LineItem] = []
    subtotal = 0.0
    unavailable: list[str] = []
    repriced: list[dict[str, Any]] = []

    for line in lines_in:
        product_id = str(line.get("product_id", ""))
        quantity = int(line.get("quantity", 1) or 1)
        p = catalog.product(product_id)
        if not p:
            unavailable.append(product_id)
            continue

        unit = p.price_usd
        was = line.get("unit_price_usd")
        if was is not None and abs(float(was) - unit) > 0.005:
            # Surfaced, not swallowed. "The price changed while this was in your
            # basket" is something the shopper is entitled to hear *before* the
            # confirmation prompt, not to discover on the order summary.
            repriced.append(
                {
                    "product_id": p.product_id,
                    "title": p.title,
                    "was_usd": round(float(was), 2),
                    "now_usd": round(unit, 2),
                    "difference_usd": round(unit - float(was), 2),
                }
            )

        amount = round(unit * quantity, 2)
        subtotal += amount
        priced_lines.append(
            {
                "product_id": p.product_id,
                "title": p.title,
                "brand": p.brand,
                "category": p.category,
                "quantity": quantity,
                "unit_price_usd": round(unit, 2),
                "list_price_usd": round(p.list_price_usd, 2),
                "discount_pct": p.discount_pct,
                "line_total_usd": amount,
                "in_stock": p.in_stock,
                "stock_units": p.stock_units,
                "shipping_days": p.shipping_days,
                "return_window_days": p.return_window_days,
                "simulated": catalog.SIMULATED,
            }
        )
        line_items.append(
            LineItem(
                label=p.title,
                category="merchandise",
                amount_usd=amount,
                detail=f"{quantity} x ${unit:,.2f}",
            )
        )
        if not p.in_stock:
            unavailable.append(p.product_id)

    subtotal = round(subtotal, 2)
    promo = apply_promotion(promo_code, subtotal) if promo_code else {"applied": False, "discount_usd": 0.0}
    discount = float(promo.get("discount_usd", 0.0))
    if discount:
        line_items.append(
            LineItem(
                label=promo.get("label", "Promotion"),
                category="discount",
                amount_usd=-discount,
                detail=str(promo.get("code", "")),
            )
        )

    taxable = max(0.0, subtotal - discount)

    free_shipping = bool(promo.get("free_shipping")) or taxable >= cfg.free_shipping_threshold_usd
    shipping = 0.0 if (free_shipping or not priced_lines) else cfg.shipping_flat_usd
    if priced_lines:
        line_items.append(
            LineItem(
                label="Standard shipping",
                category="shipping",
                amount_usd=shipping,
                detail=(
                    "free over $%.2f" % cfg.free_shipping_threshold_usd
                    if free_shipping
                    else "flat rate"
                ),
            )
        )

    tax = round(taxable * cfg.tax_rate_pct / 100.0, 2)
    if priced_lines:
        line_items.append(
            LineItem(
                label="Estimated tax",
                category="tax",
                amount_usd=tax,
                detail=f"{cfg.tax_rate_pct:g}% of ${taxable:,.2f}",
            )
        )

    order_total = round(taxable + shipping + tax, 2)
    slowest = max((li["shipping_days"] for li in priced_lines), default=0)

    return {
        "currency": "USD",
        "lines": priced_lines,
        "line_count": len(priced_lines),
        "item_count": sum(li["quantity"] for li in priced_lines),
        "subtotal_usd": subtotal,
        "discount_usd": round(discount, 2),
        "shipping_usd": round(shipping, 2),
        "free_shipping": free_shipping,
        "shipping_threshold_usd": cfg.free_shipping_threshold_usd,
        "amount_to_free_shipping_usd": (
            0.0 if free_shipping else round(cfg.free_shipping_threshold_usd - taxable, 2)
        ),
        "tax_usd": tax,
        "tax_rate_pct": cfg.tax_rate_pct,
        "order_total_usd": order_total,
        "promotion": promo,
        "line_items": [li.to_dict() for li in line_items],
        "unavailable_product_ids": sorted(set(unavailable)),
        "repriced": repriced,
        "estimated_delivery_days": slowest,
        # Checkout is simulated end to end, so there is no address book to consult.
        # Stated as a field rather than assumed, because ``policy.check_order`` gates
        # on it and a silent default would make that gate untestable.
        "shipping_address_on_file": True,
        "simulated": catalog.SIMULATED,
    }


def check_budget(cart: dict[str, Any], budget_usd: float, *, promo_code: str | None = None) -> dict[str, Any]:
    """Compare a priced cart against a stated budget and say what would close a gap.

    The remedies are computed, not suggested by the model. Each one names a real line,
    a real saving and — where a cheaper substitute exists — a real SKU from the same
    category, so the agent's "swapping to the Kestrel saves you $140" is a retrieved
    fact rather than an estimate.
    """
    priced = price_cart(cart, promo_code=promo_code)
    total = priced["order_total_usd"]
    delta = round(float(budget_usd) - total, 2)
    within = delta >= 0

    remedies: list[dict[str, Any]] = []
    if not within:
        gap = abs(delta)
        lines = sorted(priced["lines"], key=lambda li: -li["line_total_usd"])

        for line in lines:
            # A cheaper alternative in the same category that keeps the shopper in the
            # same place in the catalogue. Capped at 80% of the current price rather
            # than "anything cheaper": the highest-rated product a dollar below this
            # one is a real search result and a useless suggestion, and a remedy list
            # padded with $10 savings against a $390 gap reads as the agent not having
            # understood the question.
            alternatives = catalog.search_products(
                category_id=line["category"],
                max_price=max(1.0, line["unit_price_usd"] * 0.8),
                in_stock_only=True,
                sort="rating",
                limit=1,
            )["products"]
            if alternatives:
                alt = alternatives[0]
                saving = round((line["unit_price_usd"] - alt["price_usd"]) * line["quantity"], 2)
                if saving > 0:
                    remedies.append(
                        {
                            "action": "swap_product",
                            "product_id": line["product_id"],
                            "label": line["title"],
                            "replace_with": alt["product_id"],
                            "replace_with_label": alt["title"],
                            "saves_usd": saving,
                            "note": f"{alt['rating']}* alternative in the same category",
                        }
                    )

            remedies.append(
                {
                    "action": "remove_line",
                    "product_id": line["product_id"],
                    "label": line["title"],
                    "saves_usd": line["line_total_usd"],
                }
            )

            if line["quantity"] > 1:
                remedies.append(
                    {
                        "action": "reduce_quantity",
                        "product_id": line["product_id"],
                        "label": line["title"],
                        "saves_usd": round(line["unit_price_usd"] * (line["quantity"] - 1), 2),
                        "note": f"from {line['quantity']} to 1",
                    }
                )

        if not priced["free_shipping"] and priced["shipping_usd"]:
            remedies.append(
                {
                    "action": "note_shipping",
                    "label": "Shipping",
                    "saves_usd": priced["shipping_usd"],
                    "note": (
                        f"free once the order reaches "
                        f"${priced['shipping_threshold_usd']:,.2f}; this order is "
                        f"${priced['amount_to_free_shipping_usd']:,.2f} short"
                    ),
                }
            )

        remedies.sort(key=lambda r: r["saves_usd"], reverse=True)
        remedies = [r for r in remedies if r["saves_usd"] > 0]
        # Anything that alone closes the gap is worth showing first; below that, the
        # largest savings. Without the partition the list is technically sorted and
        # practically useless — five suggestions that each save a third of the gap.
        remedies.sort(key=lambda r: (r["saves_usd"] < gap, -r["saves_usd"]))

    return {
        "budget_usd": round(float(budget_usd), 2),
        "order_total_usd": total,
        "subtotal_usd": priced["subtotal_usd"],
        "difference_usd": delta,
        "within_budget": within,
        "utilisation_pct": round(total / float(budget_usd) * 100, 1) if budget_usd else None,
        "remedies": remedies[:5],
        "line_count": priced["line_count"],
        "simulated": catalog.SIMULATED,
    }


# --------------------------------------------------------------------------------
# Comparison
# --------------------------------------------------------------------------------

def _attr_specs(products: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The attribute definitions for the category these products share.

    Reading the specs rather than hardcoding a field list is what makes comparison
    work for a category added later. It is also what makes the tradeoff sentences
    correct: ``higher_better`` and ``unit`` come from the definition, so "fewer grams"
    and "higher Hz" are derived rather than guessed per field.
    """
    cats = {p.get("category") for p in products if p.get("category")}
    if len(cats) != 1:
        return {}
    cat = catalog.category(next(iter(cats)))
    return dict(cat["attributes"]) if cat else {}


def _numeric(value: Any, spec: dict[str, Any]) -> float | None:
    """Project an attribute onto 0..1 where 1 is always 'more of the good thing'."""
    kind = spec.get("kind")
    if kind == "bool":
        return 1.0 if value else 0.0
    if kind == "choice":
        values = spec.get("values", [])
        if value in values:
            return values.index(value) / max(1, len(values) - 1)
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        lo, hi = float(spec.get("min", 0)), float(spec.get("max", 1))
        if hi <= lo:
            return None
        pos = (float(value) - lo) / (hi - lo)
        return pos if spec.get("higher_better", True) else 1.0 - pos
    return None


def _label(name: str, value: Any, spec: dict[str, Any]) -> str:
    if spec.get("kind") == "bool":
        return f"{'has' if value else 'no'} {name.replace('_', ' ')}"
    unit = spec.get("unit", "")
    return f"{name.replace('_', ' ')} {value}{(' ' + unit) if unit else ''}".strip()


def compare(
    products: Iterable[dict[str, Any]],
    *,
    priorities: list[str] | None = None,
    need: str = "",
) -> dict[str, Any]:
    """Score products against stated priorities and explain the ranking.

    Returns ``tradeoffs`` alongside the ranking — for each adjacent pair, what you give
    up by taking the cheaper one. That is the raw material for the "explain the
    tradeoff" requirement, and computing it from the attribute definitions means the
    explanation is derived from catalogue fields rather than composed from the model's
    impression of them.

    ``need`` is the shopper's own words. It is resolved through
    ``catalog.attributes_for_need``, so "I need these for a marathon" weights the
    attributes the category itself says matter for racing — the agent does not have to
    know, and cannot invent, what makes a good race shoe.
    """
    items = [dict(p) for p in products]
    if not items:
        return {
            "ranked": [], "tradeoffs": [], "criteria": priorities or [],
            "compared": 0, "simulated": catalog.SIMULATED,
        }

    specs = _attr_specs(items)
    wanted = [p.strip().lower().replace(" ", "_") for p in (priorities or []) if p.strip()]

    implied: list[str] = []
    if need and items[0].get("category"):
        implied = catalog.attributes_for_need(str(items[0]["category"]), need)
    criteria = list(dict.fromkeys([*wanted, *implied]))

    prices = [float(i.get("price_usd", 0)) for i in items]
    lo, hi = min(prices), max(prices)
    span = (hi - lo) or 1.0

    # Price always counts for something, but not everything. A comparison that only
    # ranks on price is a sort, and the shopper could have done that themselves.
    price_weight = 1.6 if (not criteria or "price" in criteria or "cheap" in criteria) else 0.9

    for item in items:
        attrs = item.get("attributes") or {}
        score = 0.0
        why: list[str] = []

        price_score = 1.0 - (float(item.get("price_usd", 0)) - lo) / span
        score += price_score * price_weight
        if price_score > 0.75 and hi > lo:
            why.append("among the cheapest here")

        for name in criteria:
            spec = specs.get(name)
            if not spec or name not in attrs:
                continue
            norm = _numeric(attrs[name], spec)
            if norm is None:
                continue
            score += norm * 1.4
            if norm >= 0.6:
                why.append(_label(name, attrs[name], spec))

        rating = float(item.get("rating") or 0)
        score += (rating / 5.0) * 0.9
        if rating >= 4.4:
            why.append(f"rated {rating} from {item.get('review_count', 0):,} reviews")

        if not item.get("in_stock", True):
            score -= 3.0
            why.append("out of stock")
        if item.get("discount_pct"):
            score += 0.2
            why.append(f"{item['discount_pct']:g}% off list")

        item["_score"] = round(score, 3)
        item["why"] = why[:4]

    items.sort(key=lambda i: i["_score"], reverse=True)
    for rank, item in enumerate(items, 1):
        item["rank"] = rank
        item["score"] = item.pop("_score")

    tradeoffs: list[dict[str, Any]] = []
    for better, worse in zip(items, items[1:]):
        diff = round(float(worse.get("price_usd", 0)) - float(better.get("price_usd", 0)), 2)
        notes: list[str] = []
        if diff < 0:
            notes.append(f"#{worse['rank']} is ${abs(diff):,.2f} cheaper")
        elif diff > 0:
            notes.append(f"#{worse['rank']} costs ${diff:,.2f} more")

        a_attrs = better.get("attributes") or {}
        b_attrs = worse.get("attributes") or {}
        for name, spec in specs.items():
            if name not in a_attrs or name not in b_attrs or a_attrs[name] == b_attrs[name]:
                continue
            a_norm, b_norm = _numeric(a_attrs[name], spec), _numeric(b_attrs[name], spec)
            if a_norm is None or b_norm is None:
                continue
            label = name.replace("_", " ")

            if spec.get("kind") == "bool":
                # A feature is present or absent, never "worse". Interpolating the raw
                # values here produced "#2 has worse noise cancelling (False vs True)" —
                # a Python repr in a sentence a shopper reads, saying nothing a shopper
                # can act on. ``_label`` has always had the right vocabulary for this;
                # the tradeoff loop simply was not using it.
                notes.append(
                    f"#{worse['rank']} has {label}, #{better['rank']} does not"
                    if b_norm > a_norm
                    else f"#{worse['rank']} has no {label}, #{better['rank']} does"
                )
            else:
                direction = "better" if b_norm > a_norm else "worse"
                unit = spec.get("unit", "")
                suffix = f" {unit}" if unit else ""
                notes.append(
                    f"#{worse['rank']} has {direction} "
                    f"{label} ({b_attrs[name]}{suffix} vs {a_attrs[name]}{suffix})"
                )
            if len(notes) >= 4:
                break

        tradeoffs.append(
            {
                "preferred": better.get("product_id"),
                "preferred_title": better.get("title"),
                "alternative": worse.get("product_id"),
                "alternative_title": worse.get("title"),
                "price_difference_usd": diff,
                "notes": notes,
            }
        )

    return {
        "ranked": items,
        "tradeoffs": tradeoffs,
        "criteria": criteria,
        "implied_from_need": implied,
        "compared": len(items),
        "simulated": catalog.SIMULATED,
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
