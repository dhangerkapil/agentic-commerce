"""Single-product lookup, and availability as its own question.

Two tools rather than one, because the two answers have different shelf lives. A
product's specifications are stable for the length of a conversation; whether it can be
bought right now is the field most likely to have moved since the shopper saw it. Making
availability a separate call means the agent can re-check it cheaply before asking
anyone to commit, and ``policy.check_order`` does exactly that at checkout rather than
trusting what was true when the item went into the cart.

``get_product`` also answers the question the agent is otherwise tempted to answer from
memory: return window, warranty, delivery estimate. Those are the facts a shopper acts
on and the model has no way to know.
"""

from __future__ import annotations

from typing import Any

from .. import catalog, offercache
from . import ToolError, shop_tool


def _unknown(product_id: str) -> ToolError:
    return ToolError(
        "unknown_product",
        f"There is no product {product_id!r} in this catalogue.",
        "Search the catalogue and use a product_id from the results. "
        "Do not construct SKUs — they are not guessable.",
        product_id=str(product_id),
    )


@shop_tool("search")
async def get_product(product_id: str) -> dict[str, Any]:
    """Everything known about one product: specs, price, delivery, returns, warranty.

    Call this before recommending something you only saw in a search summary, and
    whenever the shopper asks about delivery, returns or warranty. Those are catalogue
    facts, not things to state from memory.

    Args:
        product_id: The SKU, e.g. ``sku-HENM03``.
    """
    p = catalog.product(str(product_id or ""))
    if not p:
        raise _unknown(str(product_id))

    row = p.to_dict()
    await offercache.remember([row], kind="product")

    specs = [
        f"{name.replace('_', ' ')}: {value}"
        for name, value in row["attributes"].items()
        if not isinstance(value, bool) or value
    ]
    row["spec_summary"] = specs
    row["delivery_note"] = (
        f"arrives in about {p.shipping_days} day(s) once ordered"
        if p.in_stock
        else "cannot be ordered — out of stock"
    )
    row["returns_note"] = (
        f"{p.return_window_days}-day returns, {p.warranty_months}-month warranty"
    )
    # ``products_returned`` so the funnel counts a product the agent opened as a
    # product the shopper was shown. It was: the agent describes it in the reply.
    row["products_returned"] = 1
    row["count"] = 1
    row["message"] = (
        f"{p.title} — ${p.price_usd:,.2f}"
        + (f" (was ${p.list_price_usd:,.2f}, {p.discount_pct:g}% off)" if p.discount_pct else "")
        + f", rated {p.rating} from {p.review_count:,} reviews, "
        + ("in stock" if p.in_stock else "out of stock")
        + "."
    )
    return row


@shop_tool("catalog")
async def check_availability(product_id: str, quantity: int = 1) -> dict[str, Any]:
    """Check whether a product can be bought right now, and how many.

    Availability is re-read live. Check it before asking the shopper to confirm an
    order, and whenever a conversation has run long enough that the cart is older than
    the last time you looked.

    Args:
        product_id: The SKU to check.
        quantity: How many they want. Defaults to 1.
    """
    stock = catalog.stock_for(str(product_id or ""))
    if not stock.get("known"):
        raise _unknown(str(product_id))

    p = catalog.product(str(product_id))
    assert p is not None
    wanted = max(1, int(quantity or 1))
    enough = bool(stock["in_stock"]) and int(stock["stock_units"]) >= wanted

    out = {
        "product_id": stock["product_id"],
        "title": p.title,
        "in_stock": stock["in_stock"],
        "stock_units": stock["stock_units"],
        "quantity_requested": wanted,
        "can_fulfil": enough,
        "shipping_days": stock["shipping_days"],
        "price_usd": p.price_usd,
        "simulated": stock["simulated"],
    }

    if enough:
        out["message"] = (
            f"{p.title}: {stock['stock_units']} available, "
            f"ships in about {stock['shipping_days']} day(s)."
        )
        return out

    # An alternative is attached to the refusal rather than left for a second call.
    # "Out of stock" ends a conversation; "out of stock, but the Plus is $40 more and
    # ships tomorrow" continues it, and the agent gets a real SKU rather than composing
    # a substitute from what it remembers of the category.
    #
    # Banded around the unwanted product's own price rather than sorted by rating across
    # the whole category. Rating alone recommends the flagship: a shopper who wanted a
    # $180 machine was being offered a $1,220 one as the "closest in stock", which is not
    # a substitute, it is an upsell wearing a substitute's clothes.
    alternatives = catalog.search_products(
        category_id=p.category,
        min_price=p.price_usd * 0.6,
        max_price=p.price_usd * 1.4,
        in_stock_only=True,
        sort="rating",
        limit=3,
    )["products"]
    alternatives = [a for a in alternatives if a["product_id"] != p.product_id][:2]
    if not alternatives:
        # Nothing at a comparable price. Widening beats saying nothing, but the agent is
        # told the price moved so it does not present a different tier as like-for-like.
        alternatives = [
            a
            for a in catalog.search_products(
                category_id=p.category, in_stock_only=True, sort="rating", limit=3
            )["products"]
            if a["product_id"] != p.product_id
        ][:2]
        if alternatives:
            out["alternatives_note"] = (
                f"Nothing in stock near ${p.price_usd:,.2f}. These are the best "
                f"available in the category at a different price point — say so rather "
                f"than presenting them as equivalents."
            )
    await offercache.remember(alternatives, kind="product")

    out["alternatives"] = alternatives
    if not stock["in_stock"]:
        out["message"] = f"{p.title} is out of stock."
    else:
        out["message"] = (
            f"Only {stock['stock_units']} of {p.title} left; {wanted} were requested."
        )
    if alternatives:
        alt = alternatives[0]
        out["message"] += (
            f" Closest in stock: {alt['title']} at ${alt['price_usd']:,.2f}, "
            f"rated {alt['rating']}."
        )
    return out
