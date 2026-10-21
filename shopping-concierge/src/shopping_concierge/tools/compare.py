"""Comparison and recommendation — where the agent earns its keep.

Ranking products is the easy half. The half that makes the difference to a shopper is
``tradeoffs``: for each adjacent pair, what you actually give up by taking the cheaper
one, expressed in the category's own units. That comes out of
:func:`pricing.compare`, which reads the attribute definitions — ``higher_better``,
``unit`` — rather than guessing per field, so "170 g heavier" and "30 fewer hours" are
derived from the catalogue instead of composed from the model's impression of it.

## ``need`` is not decoration

Passing the shopper's own words lets ``catalog.attributes_for_need`` decide which
attributes to weight. "These are for a marathon" weights the attributes the running-shoe
category itself says matter for racing. Without it the comparison falls back to price
and rating, which is a sort the shopper could have done themselves.

## Prices are re-read

The rows compared are fetched fresh from the catalogue by id, not taken from whatever
the search returned earlier in the conversation. A recommendation is a thing the shopper
acts on, and a stale price in one is worse than no recommendation.
"""

from __future__ import annotations

from typing import Any

from .. import catalog, offercache, pricing, telemetry
from . import ToolError, shop_tool

#: Below two there is nothing to trade off; above five the explanation stops being an
#: explanation. The cap is enforced rather than advisory because a model handed eight
#: products will produce eight paragraphs and no recommendation.
_MIN_COMPARE = 2
_MAX_COMPARE = 5


@shop_tool("recommendation")
async def compare_products(
    product_ids: list[str],
    need: str = "",
    priorities: list[str] | None = None,
) -> dict[str, Any]:
    """Rank two to five products and explain what each one trades off.

    Returns ``ranked`` (best first, each with ``why``) and ``tradeoffs`` (for each
    adjacent pair, the price gap and what changes between them). Explain the
    recommendation from those fields — do not assert that a specification matters
    unless the comparison surfaced it.

    Pass ``need`` in the shopper's own words. It decides which attributes are
    weighted, using the category's own definition of what matters for that use.

    Args:
        product_ids: Two to five SKUs from search results.
        need: What the shopper is going to do with it, in their words — "for a
            marathon", "mostly video calls", "commuting in the rain".
        priorities: Explicit priorities if the shopper named any, e.g.
            ``["battery_life_hours", "weight_grams"]`` or ``["price"]``.
    """
    ids = [str(pid).strip() for pid in (product_ids or []) if str(pid).strip()]
    ids = list(dict.fromkeys(ids))

    if len(ids) < _MIN_COMPARE:
        raise ToolError(
            "too_few_to_compare",
            f"Comparison needs at least {_MIN_COMPARE} products; {len(ids)} were given.",
            "Search first and pass two or three product_id values from the results.",
        )
    if len(ids) > _MAX_COMPARE:
        raise ToolError(
            "too_many_to_compare",
            f"{len(ids)} products is more than a useful comparison; the limit is {_MAX_COMPARE}.",
            f"Pick the {_MAX_COMPARE} strongest candidates and compare those.",
        )

    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for pid in ids:
        p = catalog.product(pid)
        if p:
            rows.append(p.to_dict())
        else:
            missing.append(pid)

    if missing:
        raise ToolError(
            "unknown_product",
            "Some of those are not products in this catalogue: " + ", ".join(missing),
            "Search the catalogue and compare product_id values from the results.",
            unknown_product_ids=missing,
        )

    result = pricing.compare(rows, priorities=priorities, need=str(need or ""))
    await offercache.remember(result["ranked"], kind="product")

    categories = {r.get("category") for r in rows}
    result["cross_category"] = len(categories) > 1
    if result["cross_category"]:
        # Not refused — "a backpack or a laptop bag?" is a real question. But the
        # attribute specs come from a single category, so with a mixed set the ranking
        # falls back to price, rating and stock. Saying so keeps the agent from
        # explaining a spec comparison that did not happen.
        result["comparison_note"] = (
            "These are in different categories, so the ranking uses price, rating and "
            "availability only. Attribute tradeoffs are not comparable across "
            "categories — compare within one, or explain the choice as a category "
            "decision rather than a spec decision."
        )

    result["need"] = str(need or "")
    result["products_returned"] = len(result["ranked"])
    result["count"] = len(result["ranked"])

    if not result["criteria"] and not result["cross_category"]:
        result["criteria_note"] = (
            "No priorities were given and the stated need matched no use case in this "
            "category, so the ranking is price, rating and availability. Ask what they "
            "will use it for if the recommendation is close."
        )

    top = result["ranked"][0]
    runner = result["ranked"][1] if len(result["ranked"]) > 1 else None
    message = f"Best fit: {top['title']} at ${top['price_usd']:,.2f}"
    if top.get("why"):
        message += " — " + "; ".join(top["why"][:2])
    if runner:
        message += (
            f". Runner-up: {runner['title']} at ${runner['price_usd']:,.2f}."
        )
    result["message"] = message

    # A comparison is a funnel stage, not decoration: "shown products" and "helped them
    # choose between products" are different levels of engagement, and the second is the
    # one that predicts a cart. Emitted as a business event rather than left on the tool
    # record because a tool record carries only the four allow-listed scalars, and the
    # UI's comparison panel needs the ids and the criteria that decided it.
    telemetry.business_event(
        "comparison_presented",
        product_ids=[r["product_id"] for r in result["ranked"]],
        winner_id=top["product_id"],
        criteria=list(result.get("criteria") or []),
        cross_category=result["cross_category"],
        need=result["need"],
        # The ranking and the tradeoffs travel with the event because the comparison
        # panel is the one screen in this product that has to show its working. A panel
        # that says "we recommend the Pulse Plus" and nothing else is the recommendation
        # engine the brief asks us not to build; the *reasons* and the "here is what you
        # give up" line are the deliverable. Projected rather than passed whole — the
        # full rows carry descriptions, tags and scores that nobody reads in a table.
        ranked=[
            {
                "product_id": r["product_id"],
                "title": r["title"],
                "brand": r.get("brand", ""),
                "price_usd": r.get("price_usd"),
                "rating": r.get("rating"),
                "rank": r.get("rank"),
                "in_stock": r.get("in_stock", True),
                "why": list(r.get("why") or []),
            }
            for r in result["ranked"]
        ],
        tradeoffs=result.get("tradeoffs") or [],
        note=str(result.get("comparison_note") or result.get("criteria_note") or ""),
    )
    return result


@shop_tool("recommendation")
async def recommend_for_need(
    category: str,
    need: str,
    max_price: float | None = None,
    limit: int = 3,
) -> dict[str, Any]:
    """Search a category for a stated use and rank the results in one step.

    Shorthand for ``search_catalog`` followed by ``compare_products`` when the shopper
    has named a category and a use but no specific products — "I need running shoes for
    a marathon, under $200". Returns the same ``ranked`` and ``tradeoffs`` as
    ``compare_products``, plus ``matters_for_need``: the attributes this category says
    matter for that use.

    Args:
        category: A category id or label.
        need: What they will use it for, in their own words.
        max_price: Highest unit price in USD, if they gave a budget.
        limit: How many to rank. Defaults to 3.
    """
    cat = catalog.category(str(category or ""))
    if not cat:
        raise ToolError(
            "unknown_category",
            f"{category!r} is not a category in this catalogue.",
            "Call list_categories, or discover_categories with the shopper's own words.",
            stocked_categories=[c["label"] for c in catalog.categories()],
        )

    matters = catalog.attributes_for_need(cat["id"], str(need or ""))
    found = catalog.search_products(
        str(need or ""),
        category_id=cat["id"],
        max_price=float(max_price) if max_price is not None else None,
        in_stock_only=True,
        sort="rating",
        limit=max(_MIN_COMPARE, min(int(limit or 3), _MAX_COMPARE)),
    )

    if not found["products"]:
        band = catalog.category_price_band(cat["id"])
        return {
            "category": cat["id"],
            "category_label": cat["label"],
            "need": str(need or ""),
            "ranked": [],
            "tradeoffs": [],
            "matters_for_need": matters,
            "price_band": band,
            "excluded_counts": found["excluded_counts"],
            "near_misses": found["near_misses"],
            "found_nothing": True,
            "message": (
                f"Nothing in {cat['label']} matches that"
                + (f" under ${float(max_price):,.2f}" if max_price is not None else "")
                + f". They start at ${band.get('min_usd', 0):,.2f}."
            ),
            "simulated": catalog.SIMULATED,
        }

    result = pricing.compare(found["products"], need=str(need or ""))
    await offercache.remember(result["ranked"], kind="product")

    result["category"] = cat["id"]
    result["category_label"] = cat["label"]
    result["need"] = str(need or "")
    result["matters_for_need"] = matters
    result["max_price"] = float(max_price) if max_price is not None else None
    result["products_returned"] = len(result["ranked"])
    result["count"] = len(result["ranked"])

    top = result["ranked"][0]
    result["message"] = (
        f"For {need or 'that'}: {top['title']} at ${top['price_usd']:,.2f}, "
        f"rated {top['rating']}"
        + (f" — {top['why'][0]}" if top.get("why") else "")
        + f". {len(result['ranked'])} compared."
    )
    return result
