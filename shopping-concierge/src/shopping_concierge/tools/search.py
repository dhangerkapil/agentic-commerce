"""Catalogue search — and, when it finds nothing, why.

The half of this file that matters is the empty-result path. A search tool that
returns ``[]`` hands the model nothing, and a model handed nothing about a shopping
question will fill the silence — usually by describing a product that does not exist,
at a price nobody charges. Returning the binding constraint (``excluded_counts``) and
the nearest misses keeps the next turn anchored to the catalogue even when the answer
is "no".

## Constraints go in ``requirements``, not in the query text

"Good battery life" as free text matches the word "battery" in a description. As
``{"battery_life_hours": 30}`` it is a filter. The signature pushes the agent towards
the second, and ``instructions/optimized.md`` says so explicitly — the measured
difference between the two prompt variants is largely this.

## Everything shown is remembered

Results go into :mod:`offercache` keyed by ``product_id``. That is what lets
``add_to_cart`` distinguish a SKU the shopper was actually shown from one the model
produced from its own head, and what lets the funnel count "presented" against
"added".
"""

from __future__ import annotations

from typing import Any

from .. import catalog, offercache
from . import ToolError, shop_tool

#: Sorts the catalogue understands. Anything else is a typo, and silently falling back
#: to relevance would make "sort by price" a request that appears to work.
_SORTS = ("relevance", "price_asc", "price_desc", "rating")


def _clean_requirements(requirements: Any) -> dict[str, Any]:
    """Drop the empty shapes a model reaches for when it has no constraint to state.

    ``{}``, ``{"battery_life_hours": None}`` and ``{"noise_cancelling": ""}`` all mean
    "no requirement". Passing them through to the filter would reject everything,
    because "not specified" counts as a miss — the search would come back empty and the
    stated reason would be a constraint the shopper never made.
    """
    if not isinstance(requirements, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in requirements.items():
        if value is None or value == "":
            continue
        name = str(key).strip().lower().replace(" ", "_").replace("-", "_")
        if name:
            out[name] = value
    return out


@shop_tool("search")
async def search_catalog(
    query: str = "",
    category: str | None = None,
    max_price: float | None = None,
    min_price: float | None = None,
    min_rating: float | None = None,
    brand: str | None = None,
    requirements: dict[str, Any] | None = None,
    in_stock_only: bool = True,
    sort: str = "relevance",
    limit: int = 6,
) -> dict[str, Any]:
    """Search the product catalogue with the shopper's constraints applied.

    Put hard requirements in ``requirements`` rather than in ``query`` — the filter
    does the work, and the result tells you which constraint excluded what.

    When nothing comes back, read ``excluded_counts`` (how many products each
    constraint removed) and ``near_misses`` (the closest products and what they
    missed). Relay that instead of saying you found nothing, and never invent a
    product to fill the gap.

    Args:
        query: Free text — what the shopper called it. Leave empty when you are
            filtering rather than searching.
        category: A category id or label, e.g. ``headphones``, ``running-shoes``.
            Use ``list_categories`` if unsure what is stocked.
        max_price: Highest unit price in USD.
        min_price: Lowest unit price in USD. Rarely useful; prefer ``min_rating``.
        min_rating: Lowest average review score, 0-5.
        brand: Restrict to one brand. Only brands in this catalogue exist.
        requirements: Attribute constraints, e.g.
            ``{"noise_cancelling": true, "battery_life_hours": 30}``. Numbers are
            treated as minimums, booleans as must-haves, strings as must-contain.
        in_stock_only: Hide products that cannot be bought. Defaults to true.
        sort: ``relevance``, ``price_asc``, ``price_desc`` or ``rating``.
        limit: How many products to return. Defaults to 6.
    """
    order = str(sort or "relevance").strip().lower()
    if order not in _SORTS:
        raise ToolError(
            "unknown_sort",
            f"{sort!r} is not a sort this catalogue supports.",
            f"Use one of: {', '.join(_SORTS)}.",
            supported=list(_SORTS),
        )

    if max_price is not None and min_price is not None and float(max_price) < float(min_price):
        raise ToolError(
            "impossible_price_range",
            f"max_price (${float(max_price):,.2f}) is below min_price "
            f"(${float(min_price):,.2f}), so nothing can match.",
            "Check which the shopper actually said and pass only that one.",
        )

    attrs = _clean_requirements(requirements)
    result = catalog.search_products(
        str(query or "").strip(),
        category_id=str(category).strip() if category else None,
        brand=str(brand).strip() if brand else None,
        min_price=float(min_price) if min_price is not None else None,
        max_price=float(max_price) if max_price is not None else None,
        min_rating=float(min_rating) if min_rating is not None else None,
        in_stock_only=bool(in_stock_only),
        attributes=attrs,
        sort=order,
        limit=max(1, min(int(limit or 6), 12)),
    )

    await offercache.remember(result["products"], kind="product")

    result["query"] = str(query or "").strip()
    result["requirements_applied"] = attrs
    result["count"] = result["products_returned"]

    if not result["products"]:
        # Not a ``ToolError``. An empty result is a legitimate answer to a legitimate
        # search, and raising would throw away the two fields — the binding constraint
        # and the nearest misses — that make the answer useful. The agent needs this
        # payload, not a failure.
        result["message"] = _explain_empty(result, attrs, max_price)
        result["found_nothing"] = True
        return result

    top = result["products"][0]
    result["message"] = (
        f"{result['products_returned']} of {result['total_considered']} products match. "
        f"Top: {top['title']} at ${top['price_usd']:,.2f}, rated {top['rating']}."
    )
    return result


def _explain_empty(
    result: dict[str, Any],
    attrs: dict[str, Any],
    max_price: float | None,
) -> str:
    """Turn the exclusion counts into a sentence the agent can relay verbatim."""
    excluded = result.get("excluded_counts") or {}
    if not excluded:
        where = result.get("category_label") or "this catalogue"
        return f"Nothing in {where} matches that."

    binding, count = max(excluded.items(), key=lambda kv: kv[1])
    reasons = {
        "over_budget": f"{count} product(s) were over the price cap",
        "below_min_price": f"{count} product(s) were under the price floor",
        "attributes": f"{count} product(s) missed a stated requirement",
        "rating": f"{count} product(s) were below the rating floor",
        "out_of_stock": f"{count} product(s) are out of stock",
        "brand": f"{count} product(s) are a different brand",
        "no_match": f"{count} product(s) did not match the words used",
    }
    lead = f"No matches. The binding constraint is {binding}: " + reasons.get(
        binding, f"{count} product(s) were excluded by {binding}"
    )

    near = result.get("near_misses") or []
    if not near:
        return lead + "."

    closest = near[0]
    if "over_by_usd" in closest:
        tail = (
            f" Closest is {closest['title']} at ${closest['price_usd']:,.2f}, "
            f"${closest['over_by_usd']:,.2f} over."
        )
    else:
        tail = (
            f" Closest is {closest['title']} at ${closest['price_usd']:,.2f}, missing: "
            + "; ".join(closest.get("missing", [])[:2])
            + "."
        )
    hint = ""
    if attrs and max_price is not None:
        hint = " Offer to relax either the price cap or one requirement, and say which."
    return lead + "." + tail + hint


@shop_tool("search")
async def search_by_budget(
    category: str,
    budget_usd: float,
    need: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """Find the best-rated products in a category at or under a budget.

    Use this when the shopper leads with money — "what's the best laptop I can get for
    $900?" — rather than with a feature. Results come back sorted by rating, not by
    price, because the question is "what is good here", not "what is cheapest".

    Args:
        category: A category id or label.
        budget_usd: The most the shopper wants to spend per item, in USD.
        need: The shopper's own words about the use, if they gave any. Used to
            report which attributes matter for that use.
        limit: How many products to return. Defaults to 5.
    """
    cat = catalog.category(str(category or ""))
    if not cat:
        stocked = [c["label"] for c in catalog.categories()]
        raise ToolError(
            "unknown_category",
            f"{category!r} is not a category in this catalogue.",
            "Call list_categories and pick the closest, or ask the shopper.",
            stocked_categories=stocked,
        )

    budget = float(budget_usd or 0)
    band = catalog.category_price_band(cat["id"])
    result = catalog.search_products(
        category_id=cat["id"],
        max_price=budget,
        in_stock_only=True,
        sort="rating",
        limit=max(1, min(int(limit or 5), 12)),
    )
    await offercache.remember(result["products"], kind="product")

    result["budget_usd"] = round(budget, 2)
    result["price_band"] = band
    result["matters_for_need"] = catalog.attributes_for_need(cat["id"], need) if need else []
    result["count"] = result["products_returned"]

    if not result["products"]:
        # The price band is the honest answer to "nothing under $X". It is a retrieved
        # number, so the agent can say "they start at $189" instead of estimating how
        # far off the shopper is.
        result["found_nothing"] = True
        result["message"] = (
            f"Nothing in {cat['label']} at or under ${budget:,.2f}. "
            f"They start at ${band.get('min_usd', 0):,.2f} and the median is "
            f"${band.get('median_usd', 0):,.2f}."
        )
        return result

    top = result["products"][0]
    result["message"] = (
        f"{result['products_returned']} {cat['label']} at or under ${budget:,.2f}. "
        f"Best rated: {top['title']}, {top['rating']}* at ${top['price_usd']:,.2f}."
    )
    return result
