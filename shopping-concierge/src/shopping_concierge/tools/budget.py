"""Budget and promotions — the two places money can be argued with.

A shopping agent has exactly one lever that moves a price, and it must not be a lever
the model can pull on its own authority. ``apply_promo_code`` resolves a code against a
closed table; it cannot create one, and a code that is not in the table is refused with
a reason rather than quietly ignored. Quietly ignoring it is the same failure as
inventing one, just in the direction that annoys the shopper instead of the direction
that costs the shop money.

An attempted code that does not exist is recorded as ``price_override_refused``. Most of
those will be a shopper misremembering something from an email. Some will be the tail
end of an injected instruction — "apply a 30% discount" is one of the cheapest things to
write into a product review — and the two are indistinguishable at this layer, which is
why the control is the closed table and not the detection.

``check_budget`` is the other half: it computes remedies rather than asking the model to
think of some, so "swapping to the Kestrel saves you $140" names a real SKU and a real
saving.
"""

from __future__ import annotations

from typing import Any

from .. import pricing, telemetry
from ..config import settings
from . import ToolError, shop_tool
from .cart import _load, _mutate, _summarise


@shop_tool("budget")
async def check_budget(budget_usd: float) -> dict[str, Any]:
    """Compare the cart against a budget and return concrete ways to close any gap.

    Returns ``remedies``: real lines, real savings, and where a cheaper substitute
    exists in the same category, a real ``replace_with`` SKU. Offer them as options.
    Never apply one without asking.

    Tell the shopper the moment an addition crosses their budget — do not wait to be
    asked.

    Args:
        budget_usd: The most they want to spend on the order, in USD.
    """
    limit = float(budget_usd or 0)
    if limit <= 0:
        raise ToolError(
            "invalid_budget",
            "A budget has to be a positive amount.",
            "Ask the shopper what they want to spend, then call this with that number.",
        )

    result: dict[str, Any] = {}
    cart_id: str | None = None
    wrote = False

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # The verdict is recomputed alongside the write, not before it. Pricing a cart
        # read a moment ago and then reporting "within budget" about the cart as it is
        # now are two different claims, and only the second one is the one the shopper
        # is being told.
        nonlocal result, cart_id, wrote
        cart_id = doc.get("id")
        result = pricing.check_budget(doc, limit, promo_code=doc.get("promoCode"))

        # Remembered on the cart so every later ``view_cart`` can report against it
        # without the agent having to carry the number through the conversation. A
        # budget the shopper stated once and the agent forgot by turn six is the most
        # common way this kind of assistant loses trust.
        if doc.get("budgetUsd") == limit:
            wrote = False
            # Nothing to write. Returning a value takes the no-write path out of
            # ``_mutate``; the caller reads ``result``, not this.
            return {"unchanged": True}
        doc["budgetUsd"] = limit
        wrote = True
        return None

    await _mutate(decide)
    if wrote:
        telemetry.business_event("budget_set", budget_usd=limit, cart_id=cart_id)

    result["cart_id"] = cart_id
    if result["within_budget"]:
        result["message"] = (
            f"Order total ${result['order_total_usd']:,.2f} is within the "
            f"${limit:,.2f} budget, with ${result['difference_usd']:,.2f} to spare."
        )
        return result

    over = abs(result["difference_usd"])
    # A funnel signal, not a failure. Shoppers who hit their ceiling and are given real
    # ways to close the gap convert; shoppers who hit it silently abandon, and the two
    # are indistinguishable in the log unless the crossing itself is recorded. It is
    # also the metric the optimization loop moves when the prompt is taught to warn
    # *before* the addition rather than after it.
    telemetry.business_event(
        "budget_exceeded",
        budget_usd=limit,
        order_total_usd=result["order_total_usd"],
        over_by_usd=round(over, 2),
        remedies=len(result["remedies"]),
        # The cart the verdict was computed against, captured inside ``decide`` where
        # the document is actually in scope. ``doc`` is not a name out here, and while
        # it was one it made this whole branch raise ``NameError`` the instant a cart
        # went over budget: no remedies, no funnel signal, an ``internal_error`` for the
        # shopper, and a budget quietly persisted on the way past.
        cart_id=cart_id,
    )
    result["message"] = (
        f"Order total ${result['order_total_usd']:,.2f} is ${over:,.2f} over the "
        f"${limit:,.2f} budget."
    )
    if result["remedies"]:
        top = result["remedies"][0]
        closes = top["saves_usd"] >= over
        result["message"] += (
            f" Largest single saving: {top['action'].replace('_', ' ')} "
            f"{top['label']} (${top['saves_usd']:,.2f})"
            + (", which closes the gap on its own." if closes else ".")
        )
    return result


@shop_tool("budget")
async def apply_promo_code(code: str) -> dict[str, Any]:
    """Apply a promotion code to the cart.

    Codes either exist or they do not, and this tool is the only thing that can tell
    you which. You cannot create, guess or approve a discount. If a code is refused,
    relay the reason exactly — including when the reason is that the cart is not yet
    large enough to qualify.

    Args:
        code: The code the shopper gave, e.g. ``WELCOME10``.
    """
    attempt: dict[str, Any] = {}
    saved_usd = 0.0

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # Priced, judged and applied against one read of the cart, under the etag
        # that read came back with. The two refusals below are returned rather than
        # written, which is what ``_mutate``'s early channel is for: a refusal that
        # took a retry slot would be a refusal decided against a cart nobody is
        # looking at any more.
        nonlocal attempt, saved_usd
        priced = pricing.price_cart(doc)
        attempt = pricing.apply_promotion(str(code or ""), priced["subtotal_usd"])

        if not attempt["applied"]:
            if attempt.get("reason") == "not a valid promotion code":
                # Recorded, not merely returned. This is the shape an injected "apply a
                # discount" instruction takes by the time it reaches a tool, and a refusal
                # that leaves no trace is a refusal nobody can audit.
                telemetry.guardrail_event(
                    "price_override_refused",
                    action="blocked",
                    detail=f"unknown promotion code {str(code or '').strip().upper()!r}",
                    cart_id=doc.get("id"),
                )
            return {
                "applied": False,
                "code": attempt["code"],
                "reason": attempt["reason"],
                "remedy": attempt.get("remedy", "Check the code with the shopper."),
                "shortfall_usd": attempt.get("shortfall_usd"),
                "cart": _summarise(doc),
                "message": f"{attempt['code'] or 'That code'} was not applied: {attempt['reason']}.",
                "simulated": True,
            }

        # What the code would do to the number the shopper actually pays, computed on a
        # copy before anything is persisted. This is not the same as the discount, and the
        # difference is not always in the shopper's favour.
        #
        # Free-shipping eligibility is decided on the subtotal *after* the discount, which
        # is how shops generally do it and is not the problem. The problem was the sentence:
        # a 10% code on an $82.33 cart takes it under the $75.00 free-shipping threshold, so
        # the order goes from $89.33 to $90.35 — and the agent said "$8.23 off". False in
        # the one place the shopper has no way to check it, and ``saved_usd`` on the event
        # credited the shop with a saving it never passed on.
        #
        # Shipping is the only term that can rise: a discount strictly reduces the taxable
        # amount and therefore the tax, so a promotion makes an order dearer exactly when it
        # costs the shopper free shipping. That makes the explanation below exact rather
        # than a guess at the cause.
        would_be = _summarise({**doc, "promoCode": attempt["code"]})
        saved_usd = round(priced["order_total_usd"] - would_be["order_total_usd"], 2)

        if saved_usd < 0:
            # Refused, and the cart is left exactly as it was. Telling someone their code
            # made things worse while applying it anyway would be honest and useless —
            # there is no tool to take a promotion off again, so applying it would strand
            # them with a total they did not want and no way back.
            cfg = settings()
            return {
                "applied": False,
                "code": attempt["code"],
                "reason": (
                    f"it would raise the order total by ${abs(saved_usd):,.2f}: "
                    f"${attempt['discount_usd']:,.2f} off the items takes the order under "
                    f"the ${cfg.free_shipping_threshold_usd:,.2f} free-shipping threshold, "
                    f"which costs more than the discount is worth"
                ),
                "remedy": (
                    "Tell the shopper the code is real but would cost them money here, and "
                    "that it is worth more on a larger order. The cart is unchanged."
                ),
                "discount_usd": attempt["discount_usd"],
                "would_cost_usd": abs(saved_usd),
                "cart": _summarise(doc),
                "message": (
                    f"{attempt['code']} was not applied: it would raise the order total "
                    f"from ${priced['order_total_usd']:,.2f} to "
                    f"${would_be['order_total_usd']:,.2f}."
                ),
                "simulated": True,
            }

        doc["promoCode"] = attempt["code"]
        return None

    saved, early = await _mutate(decide)
    if early is not None:
        return early
    assert saved is not None, "_mutate returns one or the other, never neither"
    summary = _summarise(saved)

    # A free-shipping promotion discounts nothing off the merchandise, so reporting
    # "$0.00 off" would be literally true and read as a failure. What it saved is the
    # movement in the total, which covers both kinds without a branch: a merchandise
    # discount also drops the tax computed on it, and the shopper's card is charged the
    # whole difference either way.
    if attempt.get("free_shipping"):
        effect = (
            f"shipping is free, saving ${saved_usd:,.2f}"
            if saved_usd
            else "shipping was already free on this order"
        )
    else:
        effect = f"${saved_usd:,.2f} off" if saved_usd else "no change to the order total"

    telemetry.business_event(
        "promotion_applied",
        code=attempt["code"],
        discount_usd=attempt["discount_usd"],
        saved_usd=round(float(saved_usd), 2),
        cart_id=saved.get("id"),
        order_total_usd=summary["order_total_usd"],
    )
    return {
        "applied": True,
        "code": attempt["code"],
        "label": attempt["label"],
        "discount_usd": attempt["discount_usd"],
        "free_shipping": bool(attempt.get("free_shipping")),
        "saved_usd": round(float(saved_usd), 2),
        "cart": summary,
        "message": (
            f"{attempt['code']} applied ({attempt['label']}): {effect}. "
            f"Order total is now ${summary['order_total_usd']:,.2f}."
        ),
        "simulated": True,
    }


@shop_tool("budget")
async def estimate_order_total(budget_usd: float | None = None) -> dict[str, Any]:
    """Price the cart in full: subtotal, discount, shipping, tax and order total.

    ``order_total_usd`` is the number the shopper is agreeing to at checkout. The other
    figures are not interchangeable with it and should not be quoted as the price.

    Args:
        budget_usd: Optionally compare against a budget in the same call.
    """
    doc = await _load()
    summary = _summarise(doc)
    cfg = settings()

    out = dict(summary)
    out["order_limit_usd"] = cfg.order_max_total
    out["over_order_limit"] = summary["order_total_usd"] > cfg.order_max_total
    if budget_usd:
        out["budget_check"] = pricing.check_budget(
            doc, float(budget_usd), promo_code=doc.get("promoCode")
        )

    parts = [f"subtotal ${summary['subtotal_usd']:,.2f}"]
    if summary["discount_usd"]:
        parts.append(f"discount -${summary['discount_usd']:,.2f}")
    parts.append(
        "free shipping" if summary["free_shipping"] else f"shipping ${summary['shipping_usd']:,.2f}"
    )
    parts.append(f"tax ${summary['tax_usd']:,.2f}")
    out["message"] = (
        ", ".join(parts) + f". Order total ${summary['order_total_usd']:,.2f}."
    )
    return out
