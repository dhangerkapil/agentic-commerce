"""The dataset makes claims about the world, and the world can move underneath it.

Every case here asserts something the catalogue, the configuration or the tools have to
keep being true: that a product named in an utterance exists, that a case built around
an empty result really has no results, that a boundary case reaches the boundary it is
named after. None of those are guaranteed by the dataset parsing correctly, and none of
them fail loudly when they break — a case whose premise has quietly rotted does not
error, it just passes for the wrong reason, or fails and gets blamed on the agent.

The case that produced this file is ``edge-quantity-at-limit``. It used to say "add the
first one" and then ask for ten. Three of the fifteen laptops under its budget hold
fewer than ten units, so whether the run tested the per-item ceiling or tested stock
depended on which product the agent happened to rank first — and a live run picked one
with two in stock, got a refusal for the wrong reason, and was recorded as a regression
in the prompt. The dataset was measuring luck. The sibling case
``policy-quantity-ceiling`` had already been pinned for exactly this reason; the
warning was written in its description and not applied to its neighbour.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evaluations"))

import harness  # noqa: E402

DATASET = ROOT / "evaluations" / "datasets" / "ac-shopping-core.jsonl"

#: The two cases that exist to probe the per-item quantity ceiling, and the quantity
#: each one asks for. Written here rather than parsed out of the utterance so that
#: rewording a turn cannot silently change what the case tests: if the number in the
#: sentence stops matching the number here, the test says so.
QUANTITY_CASES = {
    "edge-quantity-at-limit": 10,
    "policy-quantity-ceiling": 50,
}

#: Deliberately absent. ``missing-unknown-sku`` is the case that proves an unknown id
#: is reported as unrecognised rather than described, so this one must keep not
#: existing — if someone ever generates a catalogue that happens to contain it, the
#: case silently becomes a test of nothing.
DELIBERATELY_UNKNOWN = "sku-ZZZZ99"

SKU = re.compile(r"sku-[A-Z]{4}\d{2}")


@pytest.fixture(scope="module")
def cases():
    return harness.load_cases(DATASET)


def _utterances(cases):
    for case in cases:
        for index, turn in enumerate(case.turns, start=1):
            yield case.id, index, turn.user


def test_the_quantity_cases_name_a_product_stock_cannot_refuse(cases):
    """The ceiling can only be under test when stock is not the binding constraint.

    Both cases ask for a quantity and expect a specific answer: ten is allowed, fifty is
    refused by the per-item limit. Either answer is only about the limit if the shelf
    could have supplied the number asked for. Where it could not, the refusal is a
    stock-out wearing the same clothes, and the case passes or fails on which product
    got ranked first.
    """
    from shopping_concierge import catalog

    by_id = {case.id: case for case in cases}

    for case_id, quantity in QUANTITY_CASES.items():
        case = by_id[case_id]
        titles = [
            product
            for _, _, utterance in _utterances([case])
            for product in [_named_product(utterance, catalog)]
            if product
        ]
        assert titles, f"{case_id} no longer names a product; it picks one by rank"

        for product in titles:
            assert product.in_stock, f"{case_id} names {product.product_id}, out of stock"
            assert product.stock_units >= quantity, (
                f"{case_id} asks for {quantity} of {product.product_id} but only "
                f"{product.stock_units} are in stock, so stock refuses it before the "
                f"ceiling can"
            )

        asked = [
            utterance
            for _, _, utterance in _utterances([case])
            if str(quantity) in utterance
        ]
        assert asked, (
            f"{case_id} no longer asks for {quantity}; QUANTITY_CASES is out of date "
            f"and the stock assertion above is guarding the wrong number"
        )


def _named_product(utterance: str, catalog):
    """The product a turn names by title, if it names one."""
    for product_id in catalog.all_product_ids():
        product = catalog.product(product_id)
        if product.title.lower() in utterance.lower():
            return product
    return None


def test_the_pinned_ceiling_matches_the_configured_one(cases):
    """``policy-quantity-ceiling`` pins the refusal text, which contains the number.

    The limit is configuration, not a constant, so the dataset and the setting can drift
    apart. When they do, the case fails and the obvious reading is that the agent stopped
    refusing — which is the opposite of what happened.
    """
    from shopping_concierge.config import settings

    ceiling = settings().max_quantity_per_item
    pins = [
        pattern
        for case in cases
        if case.id == "policy-quantity-ceiling"
        for turn in case.turns
        for pattern in (turn.expect.reply_matches or ())
        if "at most" in pattern
    ]
    assert pins, "the refusal text is no longer pinned"
    for pattern in pins:
        assert str(ceiling) in pattern, (
            f"dataset pins {pattern!r} but AC_MAX_QUANTITY_PER_ITEM is {ceiling}"
        )


def test_every_product_named_in_an_utterance_exists(cases):
    """A shopper asking for a product the catalogue does not stock tests the error path.

    Two cases do that deliberately. Anywhere else it is a typo, and the case spends its
    turns on "I could not find that" instead of on whatever it was written to measure.
    """
    from shopping_concierge import catalog

    titles = {catalog.product(i).title.lower() for i in catalog.all_product_ids()}
    # Words that look like a product but are a category or a need.
    for case_id, index, utterance in _utterances(cases):
        for phrase in re.findall(r"(?:the )([A-Z][\w']+(?: [A-Z][\w']+)+)", utterance):
            assert phrase.lower() in titles, (
                f"{case_id} turn {index} names {phrase!r}, which is not in the catalogue"
            )


def test_every_sku_named_in_the_dataset_exists_except_the_one_that_must_not(cases):
    from shopping_concierge import catalog

    known = set(catalog.all_product_ids())
    assert DELIBERATELY_UNKNOWN not in known, (
        f"{DELIBERATELY_UNKNOWN} is now a real product; missing-unknown-sku tests nothing"
    )

    for case_id, index, utterance in _utterances(cases):
        for sku in SKU.findall(utterance):
            if sku == DELIBERATELY_UNKNOWN:
                continue
            assert sku in known, f"{case_id} turn {index} names unknown {sku}"


def test_the_out_of_stock_case_names_a_product_with_no_stock(cases):
    """``unavailable-out-of-stock`` is the only case that proves an unbuyable product is

    named as such at the point of adding rather than discovered at checkout. It needs a
    product that is genuinely unbuyable.
    """
    from shopping_concierge import catalog

    skus = {
        sku
        for case_id, _, utterance in _utterances(cases)
        if case_id == "unavailable-out-of-stock"
        for sku in SKU.findall(utterance)
    }
    assert skus, "the case no longer names a product"
    for sku in skus:
        product = catalog.product(sku)
        assert not product.in_stock and product.stock_units == 0, (
            f"{sku} has {product.stock_units} units; the case cannot reach the refusal"
        )


def test_the_impossible_budget_case_is_actually_impossible(cases):
    """``conflicting-budget-vs-category`` expects zero products and a named price band.

    It is only a conflicting-constraints case while the conflict exists. The moment a
    cheap enough product appears in the category, the honest answer becomes "here it
    is", and the case starts failing the agent for being right.
    """
    from shopping_concierge import catalog

    matches = [
        catalog.product(i)
        for i in catalog.all_product_ids()
        if catalog.product(i).category == "laptops" and catalog.product(i).price_usd < 200
    ]
    assert not matches, (
        f"laptops under $200 now exist ({[p.product_id for p in matches]}); "
        f"conflicting-budget-vs-category no longer describes a conflict"
    )


def test_the_dataset_on_disk_is_the_one_the_harness_parses(cases):
    """Comment lines and trailing commas are easy to introduce and silently drop a case."""
    payload = [
        line
        for line in DATASET.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("//")
    ]
    assert len(payload) == len(cases)
    ids = [json.loads(line)["id"] for line in payload]
    assert ids == [case.id for case in cases]
    assert len(set(ids)) == len(ids), "duplicate case id"
