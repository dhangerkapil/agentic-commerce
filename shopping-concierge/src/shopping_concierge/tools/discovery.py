"""Discovery — for the shopper who arrives with a problem, not a product.

"Something for my commute." "A gift for someone who runs." "My kitchen is tiny and I
want decent coffee." None of those is a search query, and running them through a
catalogue search returns either nothing or everything.

This tool answers the question one level up: *which category solves this?* — with the
reasons attached, and the price each category starts at, so the agent can say "a
backpack, and they start at $86" rather than guessing at a budget.

The mapping from a shopper's words to a category lives in the catalogue definition,
not in the prompt. That is what keeps the answer grounded: the agent recommends from
``match_reasons`` it was handed, and the groundedness evaluator checks the reply
against exactly those fields.
"""

from __future__ import annotations

from typing import Any

from .. import catalog
from . import ToolError, shop_tool


@shop_tool("discovery")
async def discover_categories(
    need: str,
    budget_usd: float | None = None,
    limit: int = 4,
) -> dict[str, Any]:
    """Work out what kind of product solves a stated need.

    Use this when the shopper describes a problem rather than naming a product —
    "something for my bike commute", "a present for a runner". Recommend from the
    ``match_reasons`` returned, and quote ``price_from_usd`` rather than estimating.

    If they already named a product type, skip this and go straight to
    ``search_catalog``.

    Args:
        need: The shopper's own words about what they are trying to solve.
        budget_usd: What they are willing to spend, if they said.
        limit: How many categories to return. Defaults to 4.
    """
    text = str(need or "").strip()
    if not text:
        raise ToolError(
            "no_need_stated",
            "Discovery needs something to work from.",
            "Ask the shopper what they are trying to solve, then call this with their words.",
        )

    budget = float(budget_usd) if budget_usd else None
    results = catalog.discover_categories(need=text, budget_usd=budget, limit=int(limit or 4))

    if not results:
        stocked = [c["label"] for c in catalog.categories()]
        raise ToolError(
            "no_category_match",
            "Nothing in this catalogue matches that.",
            "Tell the shopper what is stocked and ask which is closest: "
            + ", ".join(stocked),
            stocked_categories=stocked,
        )

    top = results[0]
    if top["caveats"]:
        # A budget the catalogue cannot meet belongs in the first sentence, not four
        # fields down. "Headphones from $82.33" read against a $20 budget is a correct
        # answer that invites exactly the wrong next turn.
        message = (
            f"{len(results)} category/categories match that. Closest: "
            f"{top['label']}, but " + "; ".join(top["caveats"]) + "."
        )
    else:
        message = (
            f"{len(results)} category/categories match that. Top: "
            f"{top['label']} from ${top['price_from_usd']:,.2f}."
        )

    return {
        "need": text,
        "budget_usd": budget,
        "categories": results,
        # ``products_returned`` rather than ``count``: the tool wrapper reads this key
        # to emit the ``products_presented`` funnel event, and the discovery stage of
        # the funnel is counted from it.
        "products_returned": len(results),
        "count": len(results),
        "stocked_categories": [c["id"] for c in catalog.categories()],
        "message": message,
        "simulated": catalog.SIMULATED,
    }


@shop_tool("discovery")
async def list_categories() -> dict[str, Any]:
    """List everything this shop stocks, with price ranges.

    Use this when the shopper asks what is available, or when discovery finds nothing
    and you need to tell them what there is. Do not guess at the catalogue — there are
    eight categories and this is the list.
    """
    rows = []
    for cat in catalog.categories():
        band = catalog.category_price_band(cat["id"])
        rows.append(
            {
                "category_id": cat["id"],
                "label": cat["label"],
                "subcategories": cat["subcategories"],
                "common_needs": sorted(cat.get("use_cases", {}))[:6],
                "price_from_usd": band.get("min_usd"),
                "price_to_usd": band.get("max_usd"),
                "median_price_usd": band.get("median_usd"),
            }
        )
    return {
        "categories": rows,
        "count": len(rows),
        "products_returned": len(rows),
        "message": f"{len(rows)} categories stocked.",
        "simulated": catalog.SIMULATED,
    }
