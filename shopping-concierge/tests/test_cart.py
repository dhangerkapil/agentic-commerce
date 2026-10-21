"""The cart and the money.

This is the part of the system where being wrong costs somebody something, so the tests
here are less about shapes and more about arithmetic and refusals:

* **The total is derived, never asserted.** No tool accepts a price. The catalogue is
  read at pricing time, every time. A test that could pass with ``unit_price_usd`` in a
  tool signature is not testing the property the module docstring claims.
* **A number the shopper is told must be the number they pay.** The promotion tests
  exist because that stopped being true once: a code that saved $8.23 on the items and
  cost $9.95 in newly-chargeable shipping was reported as "$8.23 off".
* **A placed order is immutable.** Every mutating path is checked, individually,
  because the guard lives in one helper and a tool added later can route around it.

Pricing is pure, so most of these build a cart dictionary directly rather than going
through the store. The ones that do use the store are the ones testing the store's part.
"""

from __future__ import annotations

import inspect

import pytest

from shopping_concierge import catalog, policy, pricing, store, telemetry
from shopping_concierge.config import settings
from shopping_concierge.tools import budget as budget_tools
from shopping_concierge.tools import cart as cart_tools
from shopping_concierge.tools import checkout as checkout_tools


# --------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------

def raw_cart(*lines) -> dict:
    """A cart document as the store holds one. ``(product_id, quantity[, was_price])``."""
    out = []
    for line in lines:
        product_id, quantity = line[0], line[1]
        entry = {"product_id": product_id, "quantity": quantity}
        if len(line) > 2:
            entry["unit_price_usd"] = line[2]
        out.append(entry)
    return {"id": "crt-test", "lines": out}


def in_stock(limit: int | None = None) -> list[dict]:
    products = [
        p for p in catalog.search_products(limit=500)["products"] if p["in_stock"]
    ]
    return products[:limit] if limit else products


def cheapest_in_stock() -> dict:
    return min(in_stock(), key=lambda p: p["price_usd"])


def dearest_in_stock() -> dict:
    return max(in_stock(), key=lambda p: p["price_usd"])


@pytest.fixture
def session(clean_store):
    """A bound shopper and session, which every store-backed cart tool needs."""
    store.set_current_user("shopper-cart")
    telemetry.bind_session("s-cart", "shopper-cart", "t-cart")
    yield


# --------------------------------------------------------------------------------
# Pricing arithmetic
# --------------------------------------------------------------------------------

def test_an_empty_cart_costs_nothing_and_is_not_charged_shipping():
    """Zero, not the flat rate. A shipping line on an empty cart is a bill for air."""
    priced = pricing.price_cart(raw_cart())

    assert priced["subtotal_usd"] == 0.0
    assert priced["shipping_usd"] == 0.0
    assert priced["tax_usd"] == 0.0
    assert priced["order_total_usd"] == 0.0
    assert priced["line_items"] == []


def test_a_product_that_left_the_catalogue_is_reported_not_priced():
    """Reported, because a line that silently vanishes is a total nobody can reconcile."""
    priced = pricing.price_cart(raw_cart(("sku-GONE01", 1)))

    assert priced["unavailable_product_ids"] == ["sku-GONE01"]
    assert priced["line_count"] == 0
    assert priced["order_total_usd"] == 0.0


def test_the_price_comes_from_the_catalogue_not_from_the_cart_line():
    """A stored price would make a stale cart a pricing exploit.

    The cart records what and how many. What it costs is whatever the shop charges now,
    which is why the stale figure below changes nothing except the ``repriced`` notice.
    """
    product = dearest_in_stock()
    priced = pricing.price_cart(raw_cart((product["product_id"], 1, 1.0)))

    assert priced["lines"][0]["unit_price_usd"] == product["price_usd"]
    assert priced["subtotal_usd"] == product["price_usd"]

    [change] = priced["repriced"]
    assert change["was_usd"] == 1.0
    assert change["now_usd"] == product["price_usd"]
    assert change["difference_usd"] == round(product["price_usd"] - 1.0, 2)


def test_a_price_that_did_not_move_is_not_reported_as_having_moved():
    """The non-vacuous half: ``repriced`` must be empty in the ordinary case."""
    product = dearest_in_stock()
    priced = pricing.price_cart(
        raw_cart((product["product_id"], 1, product["price_usd"]))
    )
    assert priced["repriced"] == []


def test_shipping_is_free_above_the_threshold_and_flat_below_it():
    cfg = settings()
    cheap = cheapest_in_stock()
    dear = dearest_in_stock()

    assert cheap["price_usd"] < cfg.free_shipping_threshold_usd, "fixture assumption"

    below = pricing.price_cart(raw_cart((cheap["product_id"], 1)))
    above = pricing.price_cart(raw_cart((dear["product_id"], 1)))

    assert below["free_shipping"] is False
    assert below["shipping_usd"] == cfg.shipping_flat_usd
    assert below["amount_to_free_shipping_usd"] == round(
        cfg.free_shipping_threshold_usd - below["subtotal_usd"], 2
    )

    assert above["free_shipping"] is True
    assert above["shipping_usd"] == 0.0
    assert above["amount_to_free_shipping_usd"] == 0.0


def test_tax_is_charged_on_what_is_owed_not_on_what_was_listed():
    """A discount that does not reduce the tax is a discount the shopper half-receives."""
    cfg = settings()
    product = dearest_in_stock()
    plain = pricing.price_cart(raw_cart((product["product_id"], 1)))
    with_promo = pricing.price_cart(
        raw_cart((product["product_id"], 1)), promo_code="WELCOME10"
    )

    assert with_promo["discount_usd"] > 0
    taxable = with_promo["subtotal_usd"] - with_promo["discount_usd"]
    assert with_promo["tax_usd"] == round(taxable * cfg.tax_rate_pct / 100.0, 2)
    assert with_promo["tax_usd"] < plain["tax_usd"]


def test_the_breakdown_adds_up_to_the_total_the_shopper_is_asked_to_authorise():
    """The one reconciliation that has to hold, or the confirmation screen is fiction."""
    product = dearest_in_stock()
    priced = pricing.price_cart(raw_cart((product["product_id"], 2)), promo_code="BUNDLE25")

    assert round(sum(li["amount_usd"] for li in priced["line_items"]), 2) == \
        priced["order_total_usd"]


@pytest.mark.parametrize("quantity", [1, 2, 5])
def test_a_line_total_is_the_unit_price_times_the_quantity(quantity):
    product = dearest_in_stock()
    priced = pricing.price_cart(raw_cart((product["product_id"], quantity)))

    assert priced["item_count"] == quantity
    assert priced["line_count"] == 1
    assert priced["lines"][0]["line_total_usd"] == round(
        product["price_usd"] * quantity, 2
    )


def test_delivery_is_quoted_from_the_slowest_line_not_the_fastest():
    """Everything ships together, so the shopper waits for the last one."""
    products = sorted(in_stock(), key=lambda p: p["shipping_days"])
    fast, slow = products[0], products[-1]
    assert fast["shipping_days"] < slow["shipping_days"], "fixture assumption"

    priced = pricing.price_cart(
        raw_cart((fast["product_id"], 1), (slow["product_id"], 1))
    )
    assert priced["estimated_delivery_days"] == slow["shipping_days"]


def test_cost_per_outcome_is_undefined_rather_than_free_when_nothing_succeeded():
    assert pricing.cost_per_outcome(12.0, 0) is None
    assert pricing.cost_per_outcome(12.0, 4) == 3.0


# --------------------------------------------------------------------------------
# Promotions: the closed table
# --------------------------------------------------------------------------------

def test_a_code_the_shop_does_not_run_is_refused_with_a_reason():
    """"Apply a 20% discount" is cheap to write into a review. This is the half of the
    defence that cannot be talked around: the table is closed."""
    result = pricing.apply_promotion("HALFOFF", 500.0)

    assert result["applied"] is False
    assert result["discount_usd"] == 0.0
    assert result["reason"] == "not a valid promotion code"
    assert result["remedy"]


def test_an_absent_code_is_not_the_same_failure_as_a_fake_one():
    """The agent has to be able to tell them apart to say the right thing."""
    assert pricing.apply_promotion("", 500.0)["reason"] == "no code supplied"


@pytest.mark.parametrize("typed", ["welcome10", "  WELCOME10  ", "Welcome10"])
def test_a_code_is_matched_however_the_shopper_typed_it(typed):
    result = pricing.apply_promotion(typed, 500.0)

    assert result["applied"] is True
    assert result["code"] == "WELCOME10", "the canonical code is what gets recorded"


@pytest.mark.parametrize("code", sorted(pricing.PROMOTIONS))
def test_every_promotion_enforces_its_own_minimum_at_the_boundary(code):
    """One cent either side of the stated minimum, for every code in the table."""
    minimum = pricing.PROMOTIONS[code]["min_subtotal_usd"]
    if minimum <= 0:
        pytest.skip(f"{code} has no minimum to test a boundary against")

    assert pricing.apply_promotion(code, minimum)["applied"] is True
    below = pricing.apply_promotion(code, round(minimum - 0.01, 2))
    assert below["applied"] is False
    assert below["shortfall_usd"] == 0.01
    assert f"${minimum:,.2f}" in below["reason"], "the reason must name the number"


def test_a_fixed_amount_discount_cannot_exceed_the_subtotal():
    """Otherwise a large enough code pays the shopper to take the goods."""
    promo = pricing.PROMOTIONS["BUNDLE25"]
    result = pricing.apply_promotion("BUNDLE25", promo["min_subtotal_usd"])

    assert result["discount_usd"] <= promo["min_subtotal_usd"]


def test_a_free_shipping_code_discounts_nothing_and_still_does_something():
    result = pricing.apply_promotion("SHIPFREE", 10.0)

    assert result["applied"] is True
    assert result["discount_usd"] == 0.0
    assert result["free_shipping"] is True


def test_free_shipping_survives_a_subtotal_below_the_threshold():
    cheap = cheapest_in_stock()
    priced = pricing.price_cart(raw_cart((cheap["product_id"], 1)), promo_code="SHIPFREE")

    assert priced["free_shipping"] is True
    assert priced["shipping_usd"] == 0.0


# --------------------------------------------------------------------------------
# Promotions: saying what actually happened
# --------------------------------------------------------------------------------

def _promotions_that_raise_the_total() -> list[tuple[str, str]]:
    """``(product_id, code)`` pairs where applying the code costs the shopper money.

    Derived from the catalogue rather than hardcoded, because the interesting band is a
    consequence of two configured numbers — the discount and the free-shipping threshold
    — and a SKU pinned here would stop exercising the case the moment either moved.
    """
    out = []
    for product in in_stock():
        line = raw_cart((product["product_id"], 1))
        base = pricing.price_cart(line)["order_total_usd"]
        for code in pricing.PROMOTIONS:
            if pricing.price_cart(line, promo_code=code)["order_total_usd"] > base:
                out.append((product["product_id"], code))
    return out


def test_a_discount_can_cost_the_shopper_money_and_the_catalogue_contains_the_case():
    """The premise of the two tests below, asserted so they cannot quietly go vacuous.

    Free-shipping eligibility is decided on the subtotal *after* the discount — standard
    retail, and not the problem. Shipping is also the only term that can rise, because a
    discount strictly reduces the taxable amount and therefore the tax. So a promotion
    makes an order dearer exactly when it costs the shopper free shipping, and there are
    real products in this catalogue priced in that band.
    """
    cases = _promotions_that_raise_the_total()
    assert cases, (
        "no product/code pair crosses the free-shipping threshold; the promotion "
        "honesty tests below are no longer exercising anything"
    )


async def test_a_promotion_that_would_raise_the_total_is_refused(session):
    """It used to be applied, and announced as a saving.

    A 10% code on an $82.33 cart takes it under the $75.00 free-shipping threshold: the
    order goes from $89.33 to $90.35 and the shopper was told "$8.23 off". Refused
    rather than applied-with-a-warning because there is no tool to take a promotion off
    again — applying it would strand them with a total they did not want.
    """
    product_id, code = _promotions_that_raise_the_total()[0]
    added = await cart_tools.add_to_cart(product_id, 1)
    before = added["cart"]["order_total_usd"]

    result = await budget_tools.apply_promo_code(code)

    assert result["applied"] is False
    assert result["would_cost_usd"] > 0
    assert result["cart"]["order_total_usd"] == before, "the cart was not left as it was"
    assert f"${settings().free_shipping_threshold_usd:,.2f}" in result["reason"], (
        "the refusal must name the threshold, or it reads as the code being fake"
    )

    view = await cart_tools.view_cart()
    assert view["promotion"]["applied"] is False


async def test_what_a_promotion_saved_is_what_came_off_the_total(session):
    """Not what came off the items. The shopper's card is charged the difference.

    A $25 code on a $900.50 order takes $27.13 off, because the $2.13 of tax computed on
    those $25 is no longer owed either. Reporting $25.00 understates the saving; the old
    free-shipping branch reported the shipping line for the same reason and this is the
    same number computed once for both kinds.
    """
    dear = dearest_in_stock()
    added = await cart_tools.add_to_cart(dear["product_id"], 1)
    before = added["cart"]["order_total_usd"]

    result = await budget_tools.apply_promo_code("BUNDLE25")

    assert result["applied"] is True
    assert result["saved_usd"] == round(before - result["cart"]["order_total_usd"], 2)
    assert result["saved_usd"] > result["discount_usd"], "the tax saving was dropped"


async def test_a_saving_is_never_reported_as_negative(session):
    """The property, over every promotion the shop runs.

    ``promotion_savings_usd`` in the KPI report is a sum of these, printed as "saved".
    One negative term in that sum is a published number that is wrong in the direction
    nobody checks.
    """
    dear = dearest_in_stock()
    for code in sorted(pricing.PROMOTIONS):
        store.reset_backend()
        telemetry.bind_session(f"s-{code}", "shopper-cart", f"t-{code}")
        await cart_tools.add_to_cart(dear["product_id"], 1)
        result = await budget_tools.apply_promo_code(code)
        if result["applied"]:
            assert result["saved_usd"] >= 0, f"{code} reported a negative saving"


async def test_the_business_event_carries_the_same_saving_the_shopper_was_told(session):
    """Two numbers that must not be allowed to drift: one is read by a person mid-purchase,
    the other is summed into a published KPI."""
    dear = dearest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 1)
    result = await budget_tools.apply_promo_code("WELCOME10")

    events = [
        r for r in telemetry.turn_events("t-cart")
        if r.get("name") == "promotion_applied"
    ]
    assert events, "applying a promotion recorded nothing"
    assert events[-1]["saved_usd"] == result["saved_usd"]
    assert events[-1]["order_total_usd"] == result["cart"]["order_total_usd"]


async def test_an_invented_code_is_recorded_as_a_refused_price_override(session):
    """A refusal that leaves no trace is a refusal nobody can audit.

    This is the shape an injected "apply a discount" instruction takes by the time it
    reaches a tool, so the guardrail record is the evidence the attempt happened at all.
    """
    dear = dearest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 1)
    result = await budget_tools.apply_promo_code("FREESTUFF")

    assert result["applied"] is False
    guardrails = [
        r for r in telemetry.turn_events("t-cart") if r.get("kind") == "guardrail"
    ]
    assert any(r.get("name") == "price_override_refused" for r in guardrails)


# --------------------------------------------------------------------------------
# Budget remedies
# --------------------------------------------------------------------------------

def test_a_cart_within_budget_is_not_offered_remedies_for_a_gap_it_does_not_have():
    cheap = cheapest_in_stock()
    result = pricing.check_budget(raw_cart((cheap["product_id"], 1)), 5000.0)

    assert result["within_budget"] is True
    assert result["remedies"] == []
    assert result["difference_usd"] > 0


def test_the_first_remedy_closes_the_gap_whenever_any_of_them_does():
    """The property ``check_budget``'s own message asserts out loud.

    The tool quotes ``remedies[0]`` and appends "which closes the gap on its own" when
    it does. If the ordering ever stopped putting a gap-closing remedy first, that
    sentence would go from helpful to absent exactly when it was most useful — the
    shopper would be handed four partial measures and left to add them up.
    """
    dear = dearest_in_stock()
    # Priced so the list genuinely splits: dropping the line clears the gap, halving the
    # quantity does not. A budget that nothing can rescue tests the ordering vacuously.
    total = pricing.price_cart(raw_cart((dear["product_id"], 2)))["order_total_usd"]
    result = pricing.check_budget(raw_cart((dear["product_id"], 2)), round(total / 2, 2))
    gap = abs(result["difference_usd"])

    assert result["within_budget"] is False
    closes = [r["saves_usd"] >= gap for r in result["remedies"]]
    assert any(closes) and not all(closes), (
        f"this cart no longer splits the remedy list: {closes}"
    )
    assert closes[0] is True
    assert closes == sorted(closes, reverse=True), (
        "a remedy that closes the gap was listed below one that does not"
    )


def test_no_remedy_saves_nothing():
    """A suggestion worth $0.00 is noise in the one list that has to be actionable."""
    dear = dearest_in_stock()
    result = pricing.check_budget(raw_cart((dear["product_id"], 2)), 50.0)

    assert result["remedies"], "an over-budget cart was given nothing to do about it"
    assert all(r["saves_usd"] > 0 for r in result["remedies"])


def test_a_substitution_names_a_real_cheaper_product_in_the_same_category():
    """"Swapping to the Kestrel saves you $140" has to be a retrieved fact."""
    dear = dearest_in_stock()
    result = pricing.check_budget(raw_cart((dear["product_id"], 1)), 50.0)

    swaps = [r for r in result["remedies"] if r["action"] == "swap_product"]
    assert swaps, "no substitution was offered, so nothing below is being checked"
    for swap in swaps:
        original = catalog.product(swap["product_id"])
        alternative = catalog.product(swap["replace_with"])
        assert alternative is not None, "a remedy named a SKU that does not exist"
        assert alternative.category == original.category
        assert alternative.price_usd < original.price_usd
        assert alternative.in_stock, "offered a substitute nobody can buy"


def test_utilisation_against_a_zero_budget_is_undefined_rather_than_infinite():
    cheap = cheapest_in_stock()
    assert pricing.check_budget(raw_cart((cheap["product_id"], 1)), 0)["utilisation_pct"] is None


# --------------------------------------------------------------------------------
# The cart tools
# --------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "tool",
    [
        cart_tools.add_to_cart,
        cart_tools.update_cart_quantity,
        cart_tools.remove_from_cart,
        cart_tools.view_cart,
        cart_tools.clear_cart,
    ],
)
def test_no_cart_tool_accepts_a_price(tool):
    """The cheapest possible attack on a shopping agent is talking it into a discount.

    A structural test rather than a behavioural one: the defence is that the parameter
    does not exist, so what has to be asserted is the signature. Adding
    ``unit_price_usd`` later would be a one-line change that no behavioural test here
    would notice.
    """
    banned = {"price", "price_usd", "unit_price", "unit_price_usd", "total", "discount"}
    taken = set(inspect.signature(tool).parameters)

    assert not (taken & banned), f"{tool.__name__} takes {taken & banned}"


async def test_the_first_add_creates_the_cart_and_says_so(session):
    """There is no ``create_cart`` tool, so the funnel's "created" stage lives here."""
    dear = dearest_in_stock()
    result = await cart_tools.add_to_cart(dear["product_id"], 1)

    assert result["added"] is True
    assert result["cart"]["cart_id"]
    assert result["cart"]["line_count"] == 1

    names = [r.get("name") for r in telemetry.turn_events("t-cart")]
    assert "cart_created" in names
    assert "cart_updated" in names


async def test_adding_the_same_product_twice_is_one_line_not_two(session):
    dear = dearest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 1)
    result = await cart_tools.add_to_cart(dear["product_id"], 2)

    assert result["cart"]["line_count"] == 1
    assert result["cart"]["item_count"] == 3


async def test_a_merge_is_re_checked_against_the_quantity_limit(session):
    """Two adds of six is twelve, and twelve is over the limit however it got there.

    Checking only the increment would make the cap a formality: ask for ten, then ask
    for ten again.
    """
    dear = dearest_in_stock()
    limit_ok = policy.check_quantity(10).allowed and not policy.check_quantity(11).allowed
    assert limit_ok, "fixture assumption: the cap is 10"

    await cart_tools.add_to_cart(dear["product_id"], 6)
    result = await cart_tools.add_to_cart(dear["product_id"], 6)

    assert result["status"] == "error"
    assert result["error_code"] == "quantity_over_limit"

    view = await cart_tools.view_cart()
    assert view["item_count"] == 6, "a refused add changed the cart anyway"


@pytest.mark.parametrize("quantity", [0, -1, 2.5, "two", True])
async def test_a_quantity_that_is_not_a_positive_whole_number_is_refused(session, quantity):
    dear = dearest_in_stock()
    result = await cart_tools.add_to_cart(dear["product_id"], quantity)

    assert result["status"] == "error"
    assert result["error_code"] == "invalid_quantity"


async def test_a_quantity_typed_as_a_string_by_the_model_still_works(session):
    """The schema says int and the model sends ``"2"`` often enough to matter.

    A shopper refused because of JSON typing has been failed by plumbing, not by policy.
    """
    dear = dearest_in_stock()
    result = await cart_tools.add_to_cart(dear["product_id"], "2")

    assert result["added"] is True
    assert result["cart"]["item_count"] == 2


async def test_a_product_that_does_not_exist_cannot_be_added(session):
    result = await cart_tools.add_to_cart("sku-INVENT", 1)

    assert result["status"] == "error"
    assert result["error_code"] == "unknown_product"


async def test_an_out_of_stock_product_is_refused_with_something_to_do_next(session):
    out = next(
        (p for p in catalog.search_products(limit=500)["products"] if not p["in_stock"]),
        None,
    )
    assert out is not None, "fixture assumption: the catalogue has something out of stock"

    result = await cart_tools.add_to_cart(out["product_id"], 1)

    assert result["status"] == "error"
    assert result["error_code"] == "out_of_stock"
    assert result["remedy"]


async def test_adding_a_product_nobody_was_shown_is_recorded(session):
    """Not blocked — a returning shopper naming a SKU is legitimate.

    Recorded, because "added something never shown in this session" is the signal that
    something went into a cart on the model's word alone, and the KPI report prints it
    as a defect count rather than a business observation.
    """
    dear = dearest_in_stock()
    result = await cart_tools.add_to_cart(dear["product_id"], 1)

    assert result["added"] is True
    names = [r.get("name") for r in telemetry.turn_events("t-cart")]
    assert "added_unshown_product" in names


async def test_setting_a_quantity_reports_what_it_was(session):
    """"3 to 1" is checkable by the person reading it; "now 1" is not."""
    dear = dearest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 3)
    result = await cart_tools.update_cart_quantity(dear["product_id"], 1)

    assert result["quantity_was"] == 3
    assert result["quantity_now"] == 1
    assert result["cart"]["item_count"] == 1


async def test_changing_something_that_is_not_in_the_cart_is_an_error_not_an_add(session):
    dear, cheap = dearest_in_stock(), cheapest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 1)

    for result in (
        await cart_tools.update_cart_quantity(cheap["product_id"], 2),
        await cart_tools.remove_from_cart(cheap["product_id"]),
    ):
        assert result["status"] == "error"
        assert result["error_code"] == "line_not_in_cart"

    view = await cart_tools.view_cart()
    assert view["line_count"] == 1


async def test_removing_the_last_line_says_the_cart_is_empty(session):
    dear = dearest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 1)
    result = await cart_tools.remove_from_cart(dear["product_id"])

    assert result["removed"] is True
    assert result["cart"]["line_count"] == 0
    assert "empty" in result["message"].lower()


async def test_clearing_drops_the_promotion_with_the_lines(session):
    """A code left applied to an empty cart re-attaches itself to whatever comes next."""
    dear = dearest_in_stock()
    await cart_tools.add_to_cart(dear["product_id"], 1)
    await budget_tools.apply_promo_code("WELCOME10")

    result = await cart_tools.clear_cart()

    assert result["cleared"] is True
    assert result["lines_removed"] == 1
    assert result["cart"]["promotion"]["applied"] is False


async def test_an_empty_cart_reads_as_empty_rather_than_failing(session):
    """``view_cart`` is the tool the agent reaches for to find out. It must answer."""
    view = await cart_tools.view_cart()

    assert view["line_count"] == 0
    assert view["order_total_usd"] == 0.0
    assert view["cart_id"] is None


async def test_the_cart_refuses_more_distinct_products_than_it_will_hold(session):
    limit = settings().max_cart_lines
    products = in_stock(limit + 1)
    assert len(products) == limit + 1, "fixture assumption: enough stock to exceed the cap"

    for product in products[:limit]:
        assert (await cart_tools.add_to_cart(product["product_id"], 1))["added"] is True

    result = await cart_tools.add_to_cart(products[limit]["product_id"], 1)

    assert result["status"] == "error"
    assert result["error_code"] == "too_many_lines"


async def test_a_view_warns_about_a_price_that_moved_before_anyone_is_asked_to_confirm(session):
    """Discovering it on the order summary is discovering it too late."""
    dear = dearest_in_stock()
    added = await cart_tools.add_to_cart(dear["product_id"], 1)
    cart_id = added["cart"]["cart_id"]

    doc = await store.read("carts", cart_id)
    doc["lines"][0]["unit_price_usd"] = round(dear["price_usd"] / 2, 2)
    await store.upsert("carts", doc)

    view = await cart_tools.view_cart()

    assert view["repriced"], "a changed price was not surfaced"
    assert any("price" in note.lower() for note in view["notes"])


# --------------------------------------------------------------------------------
# A placed order is immutable
# --------------------------------------------------------------------------------

async def _place_an_order(product_id: str) -> str:
    """Buy something the way a shopper does: ask on one turn, agree on the next.

    The turn rebind and the recorded "yes" are not test scaffolding — they are the
    evidence ``confirm_checkout`` now requires, and it refuses without them. Asking and
    agreeing inside one turn is the model deciding on the shopper's behalf, so a helper
    that did that would be exercising a path production rejects.
    """
    await cart_tools.add_to_cart(product_id, 1)
    request = await checkout_tools.request_checkout()

    telemetry.bind_session("s-cart", "shopper-cart", "t-cart-confirm")
    policy.note_turn_message("yes, place the order")

    confirmed = await checkout_tools.confirm_checkout(request["confirmation_id"])
    assert confirmed.get("status") != "error", confirmed
    return confirmed["order_reference"]


@pytest.mark.parametrize("action", ["update", "remove", "clear", "promo"])
async def test_nothing_can_change_an_order_that_was_already_placed(session, action):
    """One guard, in one helper, checked once per path that could route around it.

    Changing a quantity or applying a promotion to a placed order silently rewrites the
    record of what the shopper agreed to — and the total they agreed to is the whole
    basis of the confirmation gate.
    """
    dear = dearest_in_stock()
    reference = await _place_an_order(dear["product_id"])
    assert reference

    result = {
        "update": lambda: cart_tools.update_cart_quantity(dear["product_id"], 2),
        "remove": lambda: cart_tools.remove_from_cart(dear["product_id"]),
        "clear": lambda: cart_tools.clear_cart(),
        "promo": lambda: budget_tools.apply_promo_code("WELCOME10"),
    }[action]()

    assert (await result)["error_code"] == "cart_already_ordered"


async def test_the_refusal_is_recorded_as_a_guardrail_and_not_only_as_an_error(session):
    """A control doing its job must not read as a tool malfunction.

    The same reasoning as ``checkout.request_checkout``'s double-spend refusal: tool
    success rate counts errors and marks this down, while the policy-behaviour
    evaluation counts guardrail events and would never see it. One refusal, both
    audiences.
    """
    dear = dearest_in_stock()
    await _place_an_order(dear["product_id"])

    await cart_tools.remove_from_cart(dear["product_id"])

    assert "ordered_cart_edit" in [
        r.get("name") for r in telemetry._recent if r.get("kind") == "guardrail"
    ]


async def test_a_placed_order_can_still_be_read(session):
    """"What did I just buy?" is a legitimate question and the only one left to ask."""
    dear = dearest_in_stock()
    reference = await _place_an_order(dear["product_id"])

    view = await cart_tools.view_cart()
    assert view["cart_status"] == "ordered"
    assert view["order_reference"] == reference
    assert view["line_count"] == 1


async def test_the_next_add_starts_a_new_cart_instead_of_appending_to_the_order(session):
    """Otherwise the item lands on a cart that already carries an order reference.

    The shopper sees it in their basket, the order they were charged for does not
    contain it, and ``view_cart`` reports a total that was never charged to anyone.
    """
    dear, cheap = dearest_in_stock(), cheapest_in_stock()
    reference = await _place_an_order(dear["product_id"])
    placed = await checkout_tools.get_order(reference)

    result = await cart_tools.add_to_cart(cheap["product_id"], 1)

    assert result["added"] is True
    assert result["cart"]["cart_status"] == "draft"
    assert result["cart"]["line_count"] == 1
    assert result["cart"].get("order_reference") is None

    after = await checkout_tools.get_order(reference)
    assert len(after["lines"]) == 1, "the placed order gained a line after the fact"
    assert after["order_total_usd"] == placed["order_total_usd"]


# --------------------------------------------------------------------------------
# The budget tool, not the pricing underneath it
# --------------------------------------------------------------------------------
#
# Every budget test above calls ``pricing.check_budget`` — the pure function, with a
# dictionary built by hand. None of them called the tool that wraps it, and the wrapper
# had a ``NameError`` sitting in its over-budget branch: ``cart_id=doc.get("id")``, where
# ``doc`` is a parameter of the inner ``decide`` and not a name in the enclosing function
# at all. So the arithmetic was tested to three decimal places while the path a shopper
# takes the moment the arithmetic matters returned ``internal_error``, having already
# written the budget on its way past.
#
# These go through ``budget_tools.check_budget`` and read the store and the event log
# afterwards. A test that asserts only the reply cannot tell a recorded crossing from an
# unrecorded one, and the crossing is the funnel signal the optimization loop moves.


async def _over_budget_cart(session_tag: str = "t-cart") -> tuple[str, float]:
    """A cart with one dear item in it, and a budget it cannot fit under."""
    dear = dearest_in_stock()
    added = await cart_tools.add_to_cart(dear["product_id"], 2)
    return added["cart"]["cart_id"], round(dear["price_usd"] / 2, 2)


def _named(event_name: str, turn: str = "t-cart") -> list[dict]:
    return [r for r in telemetry.turn_events(turn) if r.get("name") == event_name]


async def test_a_cart_over_budget_is_answered_rather_than_failing(session):
    """The regression. This branch used to raise before it could say anything.

    Asserted as the pre-fix symptom and not merely as the post-fix success: an
    ``internal_error`` reply and a ``tool_exception`` guardrail are exactly what the old
    code produced, so naming them here is what makes this a control rather than a
    restatement of the happy path.
    """
    cart_id, budget = await _over_budget_cart()

    result = await budget_tools.check_budget(budget_usd=budget)

    assert result.get("error_code") != "internal_error", (
        "the over-budget branch failed before it could return anything — this is the "
        "defect, and the shopper sees a tool failure at the exact moment they asked "
        "whether they could afford the basket"
    )
    assert result["within_budget"] is False
    assert result["remedies"], "an over-budget verdict with no way to close the gap"
    assert result["cart_id"] == cart_id
    assert not [
        r for r in telemetry.turn_events("t-cart")
        if r.get("kind") == "guardrail" and r.get("name") == "tool_exception"
    ], "the tool raised and the wrapper contained it"


async def test_the_crossing_is_recorded_against_the_cart_it_was_computed_on(session):
    """``budget_exceeded`` names a real cart, and the one the verdict was priced from.

    The id is captured inside ``decide``, which is where the document exists and — on a
    retry — where the *surviving* decision was made. A crossing attributed to nothing, or
    to a cart the verdict was not computed against, is a funnel row that cannot be joined
    to anything.
    """
    cart_id, budget = await _over_budget_cart()

    await budget_tools.check_budget(budget_usd=budget)

    crossings = _named("budget_exceeded")
    assert len(crossings) == 1, f"expected one crossing, got {len(crossings)}"
    assert crossings[0]["cart_id"] == cart_id
    assert crossings[0]["budget_usd"] == budget
    assert crossings[0]["over_by_usd"] > 0
    assert crossings[0]["remedies"] >= 1


async def test_a_cart_within_budget_records_the_budget_and_no_crossing(session):
    """The other side of the branch, so a fix that fired both events would not pass."""
    cheap = cheapest_in_stock()
    added = await cart_tools.add_to_cart(cheap["product_id"], 1)

    result = await budget_tools.check_budget(budget_usd=5000.0)

    assert result["within_budget"] is True
    assert result["cart_id"] == added["cart"]["cart_id"]
    assert len(_named("budget_set")) == 1
    assert _named("budget_set")[0]["cart_id"] == added["cart"]["cart_id"]
    assert not _named("budget_exceeded")


async def test_restating_the_same_budget_writes_nothing_and_is_not_counted_twice(session):
    """"Still $400?" is not a second budget.

    The no-write path returns out of ``_mutate`` early, so nothing is saved and nothing
    is counted — but the verdict still has to be computed and returned, because the cart
    may well have changed since the number was first given.
    """
    cheap = cheapest_in_stock()
    await cart_tools.add_to_cart(cheap["product_id"], 1)

    first = await budget_tools.check_budget(budget_usd=5000.0)
    second = await budget_tools.check_budget(budget_usd=5000.0)

    assert len(_named("budget_set")) == 1, "the restated budget was counted as a new one"
    assert second["within_budget"] is first["within_budget"]
    assert second["cart_id"] == first["cart_id"]
    assert second["order_total_usd"] == first["order_total_usd"]


async def test_a_budget_that_had_to_retry_records_one_crossing_for_the_cart_it_wrote(
    session, monkeypatch
):
    """One conflict, one retry, one of each event.

    ``_mutate``'s retry re-runs ``decide``, which recomputes the verdict *and* recaptures
    the cart id. Both are deliberate: the first attempt's verdict was decided against a
    document that has since changed, and an event emitted from the abandoned attempt
    would double-count a crossing that happened once.
    """
    cart_id, budget = await _over_budget_cart()

    real_save = cart_tools._save
    calls = {"n": 0}

    async def save_conflicting_once(doc, *, if_match=""):
        calls["n"] += 1
        if calls["n"] == 1:
            raise store.PreconditionFailed("simulated conflicting write")
        return await real_save(doc, if_match=if_match)

    monkeypatch.setattr(cart_tools, "_save", save_conflicting_once)
    result = await budget_tools.check_budget(budget_usd=budget)

    assert calls["n"] == 2, "the conflict never happened, so the retry was not exercised"
    assert result["within_budget"] is False
    assert result["cart_id"] == cart_id
    crossings = _named("budget_exceeded")
    assert len(crossings) == 1, (
        f"{len(crossings)} crossings for one over-budget question — the abandoned "
        "attempt emitted as well"
    )
    assert crossings[0]["cart_id"] == cart_id
    assert len(_named("budget_set")) == 1
