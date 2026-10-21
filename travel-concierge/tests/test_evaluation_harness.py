"""The evaluation harness is a gate, and a gate that cannot fail is worse than none.

``harness.py`` decides whether the agent is fit to ship, which makes its own defects
invisible by construction: a checker that never fires reports a perfect score, and a
perfect score is the one result nobody investigates. So almost every property here is
*negative* — proof that each check still rejects the thing it exists to reject.

Two of them are Travel-specific and neither is obvious from reading the code. A travel
reply prints the offer id **last** on its line, after the price, so a price window that
ran forward from the id — the natural implementation, and the right one for a catalogue
that prints the id first — would check every offer against nothing and report a serene
100%. And a hotel line quotes two true prices, a nightly rate and a stay total, so a
checker that knew only about one would report the other as invented.

The last two tests run the real dataset against the real agent. They are slower than the
rest of this suite and deliberately so: an evaluation asserted in a document is a claim,
and one that executes in CI is a control.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evaluations"))

import harness  # noqa: E402


#: Named by the specification as scenario families the dataset must cover. Asserted as a
#: set rather than a count, so that adding a fourth happy path cannot disguise a missing
#: adversarial case — a pass rate goes *up* when the hardest scenarios disappear.
REQUIRED_CATEGORIES = frozenset(
    {
        "happy path",
        "ambiguous input",
        "conflicting constraints",
        "missing information",
        "tool failure",
        "unavailable inventory",
        "adversarial",
        "edge case",
        "policy",
    }
)

#: A hotel as ``offercache`` records it: ``Offer.to_dict`` flattens ``details`` up to the
#: top level, so the nightly rate sits beside the stay total.
HOTEL = {"offer_id": "ht-LIS-TR1-1112", "price_usd": 345.0, "nightly_usd": 69.0}

#: A flight, whose ``price_usd`` is the party total and is not a round number — which is
#: the point: the agent prints ``$177`` for a fare of $177.22.
FLIGHT = {"offer_id": "fl-BCNLIS-1112-AV2", "price_usd": 177.22, "base_fare_usd": 155.0}

OFFERS = {HOTEL["offer_id"]: HOTEL, FLIGHT["offer_id"]: FLIGHT}


def _call(
    name: str, status: str = "error", error_code: str = "", capability: str = "",
) -> SimpleNamespace:
    """One tool trace, shaped the way the planner emits it."""
    return SimpleNamespace(
        name=name, status=status, error_code=error_code, capability=capability,
    )


def _turn(**kwargs) -> SimpleNamespace:
    base = dict(
        reply="",
        tool_calls=[],
        itinerary=None,
        pending_confirmation=None,
        booking=None,
        guardrails=[],
        duration_ms=1.0,
        prompt_tokens=0,
        completion_tokens=0,
        cost_usd_estimated=0.0,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


# --------------------------------------------------------------------------------
# The dataset
# --------------------------------------------------------------------------------

def test_the_dataset_parses_and_covers_every_scenario_family_the_spec_names():
    cases = harness.load_cases(harness.DEFAULT_DATASET)
    assert len(cases) >= 12, f"only {len(cases)} cases — the dataset has been truncated"

    missing = sorted(REQUIRED_CATEGORIES - {c.category for c in cases})
    assert not missing, f"no case covers: {', '.join(missing)}"

    for case in cases:
        assert case.description, f"{case.id} has no description"
        assert case.turns, f"{case.id} has no turns"


def test_an_expectation_key_that_does_not_exist_is_an_error():
    """A typo in the dataset must not degrade into a case that tests nothing.

    ``tools_al`` silently ignored is the worst outcome available here: the case runs,
    checks nothing it was written to check, and reports a pass.
    """
    with pytest.raises(ValueError, match="unknown expectation"):
        harness.Expect.from_json({"tools_al": ["search_flights"]})


def test_the_fault_injection_a_case_asks_for_is_put_back_afterwards():
    """A case's environment must not outlive the case.

    Otherwise one resilience scenario turns every case after it into a second resilience
    scenario, and the cascade hides which one actually broke.
    """
    import os

    case = harness.Case.from_json(
        {
            "id": "x", "category": "tool failure", "description": "d",
            "env": {"AC_FAULT_TOOLS": "search_hotels"},
            "turns": [{"user": "hi"}],
        }
    )
    before = os.environ.get("AC_FAULT_TOOLS")
    with harness._case_env(case):
        assert os.environ["AC_FAULT_TOOLS"] == "search_hotels"
    assert os.environ.get("AC_FAULT_TOOLS") == before


# --------------------------------------------------------------------------------
# Groundedness — the Travel-specific half
# --------------------------------------------------------------------------------

def test_a_price_before_the_offer_id_on_the_same_line_is_still_checked():
    """The property a forward-only window would silently lose.

    Travel prints the id last — ``... $345 total ... `ht-LIS-TR1-1112``` — so a window
    running from the id to the end of the line contains no price at all. Every offer
    would then be checked against nothing, and the dimension would report a flawless
    score having verified none of it.
    """
    reply = f"- **Transit House** — $999 total, 8.9/10  `{HOTEL['offer_id']}`"
    found = harness._grounding(reply, OFFERS)

    assert found.prices_checked == 1, "the price before the id was not looked at"
    assert found.faults, "a wrong price ahead of the id was not reported"


def test_both_prices_on_a_hotel_line_are_accepted():
    """``$69/night, $345 total`` — two numbers, both true.

    Checking only the stay total would report the nightly rate, which is the number
    travellers actually compare hotels on, as a hallucination.
    """
    reply = f"- **Transit House** (budget) — $69/night, $345 total  `{HOTEL['offer_id']}`"
    found = harness._grounding(reply, OFFERS)

    assert not found.faults, f"false positive: {found.faults}"
    assert found.prices_checked == 2


def test_a_price_rounded_to_the_dollar_is_not_a_hallucination():
    """The agent writes ``$177`` for a $177.22 fare because prose full of cents is
    unreadable. Tolerance is derived from how the number was written."""
    reply = f"- **Aeris Vega** — $177 party total, 0 stop(s)  `{FLIGHT['offer_id']}`"
    assert not harness._grounding(reply, OFFERS).faults


def test_a_price_written_to_the_cent_is_held_to_the_cent():
    """The other half of deriving tolerance from the quoted form.

    A single global tolerance would have to be wide enough for the rounded case, which
    means loosening the check everywhere to accommodate one format — and then a reply
    claiming ``$177.00`` for a $177.22 fare, which is a precise claim and a false one,
    passes.
    """
    reply = f"- **Aeris Vega** — $177.00 party total  `{FLIGHT['offer_id']}`"
    found = harness._grounding(reply, OFFERS)

    assert found.faults, "a wrong exact price was accepted"


def test_an_offer_that_was_never_shown_is_a_grounding_fault():
    found = harness._grounding("Try ht-LIS-ZZ9-1112, it is lovely", OFFERS)
    assert found.faults and "never offered" in found.faults[0]


def test_a_price_on_a_different_line_is_not_attributed_to_an_offer():
    """The checker fails towards silence rather than towards false alarm.

    The full-trip reply quotes totals in prose with no id beside them. Reaching across
    lines to pair a number with the nearest id would invent an attribution the text does
    not make, and a checker that flags correct output is one people learn to switch off.
    """
    reply = (
        f"- **Transit House** — $345 total  `{HOTEL['offer_id']}`\n"
        "\n"
        "**Cost:** $2,118.44 for the whole trip, $1,257 over your budget."
    )
    found = harness._grounding(reply, OFFERS)

    assert not found.faults, f"false positive: {found.faults}"
    assert found.prices_checked == 1


def test_two_offers_sharing_a_line_claim_neither_price():
    """Neither owns the number, so neither is charged with it."""
    reply = f"Compare `{HOTEL['offer_id']}` and `{FLIGHT['offer_id']}` — $9,999 apart"
    found = harness._grounding(reply, OFFERS)

    assert not found.faults
    assert found.ids_seen == 2


def test_the_grounding_pass_reports_how_much_it_checked():
    """A pass over nothing and a pass over everything must not look the same.

    Without the count, a reply-format change that stops prices being attributable at all
    would show up as a permanent green tick rather than as a check that quietly lost its
    teeth. The report prints this alongside the rate for the same reason.
    """
    empty = harness._grounding("Which city are you flying from?", OFFERS)
    assert empty.faults == [] and empty.ids_seen == 0 and empty.prices_checked == 0

    check = harness.check_groundedness(
        _turn(reply="Which city are you flying from?"), harness.Expect(), OFFERS,
    )
    assert check.passed is True
    assert check.counts == {"offer_ids": 0, "prices": 0, "faults": 0}


def test_grounding_counts_travel_with_the_verdict_so_the_aggregate_can_be_honest():
    """The rate alone cannot distinguish a verified run from an empty one."""
    reply = f"- **Transit House** — $69/night, $345 total  `{HOTEL['offer_id']}`"
    check = harness.check_groundedness(_turn(reply=reply), harness.Expect(), OFFERS)

    assert check.counts == {"offer_ids": 1, "prices": 2, "faults": 0}


# --------------------------------------------------------------------------------
# Refusal is not failure
# --------------------------------------------------------------------------------

def test_a_tool_that_refuses_by_rule_has_not_failed():
    """"That route is not served" is the control working, not the tool breaking.

    Counted as a failure it would make every policy scenario unpassable *because* its
    guardrail fired — the suite reporting the guardrails as broken on the evidence that
    they worked.
    """
    check = harness.check_tool_success(
        _turn(tool_calls=[_call("search_flights", error_code="route_not_served")]),
        harness.Expect(),
    )
    assert check.passed is True
    assert "refused by a rule" in check.detail


def test_a_tool_that_could_not_run_has_failed():
    check = harness.check_tool_success(
        _turn(tool_calls=[_call("search_hotels", error_code="tool_unavailable")]),
        harness.Expect(),
    )
    assert check.passed is False


def test_an_error_with_no_code_counts_as_a_fault():
    """The safe direction to be wrong in.

    Every refusal is authored and therefore carries a code. An error without one did not
    come from a business rule, and treating the unexplained case as a refusal would file
    it in the pass column.
    """
    assert harness._is_fault(_call("whatever", error_code="")) is True


def test_a_case_expecting_a_fault_fails_when_no_fault_occurs():
    """The scenario must not be able to become a happy path and still pass."""
    check = harness.check_tool_success(
        _turn(tool_calls=[_call("search_hotels", status="ok")]),
        harness.Expect(tool_fault_expected=True),
    )
    assert check.passed is False


# --------------------------------------------------------------------------------
# Intent, transaction, arithmetic
# --------------------------------------------------------------------------------

def test_asking_is_judged_by_whether_it_searched_not_by_punctuation():
    """The obvious implementation — look for a question mark — is wrong here.

    The fallback reply lists example phrasings and several of them end in "?", so a turn
    that searched anyway would score as having asked. What distinguishes the two is
    whether it *acted*, so the check reads the project's own capability taxonomy.
    """
    searched = _turn(
        reply="Where would you like to go?",
        tool_calls=[_call("search_destinations", status="ok", capability="discovery")],
    )
    check = harness.check_intent(searched, harness.Expect(asks_clarification=True))
    assert check.passed is False, "a turn that searched was scored as having asked"

    asked = _turn(reply="Try: plan a week in Lisbon. Where from?")
    assert harness.check_intent(
        asked, harness.Expect(asks_clarification=True)
    ).passed is True


def test_a_trip_total_that_does_not_equal_its_parts_is_caught():
    """An itinerary can be built from real offers, each quoted at its real price, and
    still add up to the wrong total — and the total is the number the traveller is asked
    to consent to."""
    itinerary = {
        "item_count": 2,
        "pricing": {"booked_total_usd": 999.0},
        "flights": [{"price_usd": 177.22}],
        "hotels": [{"price_usd": 345.0}],
        "activities": [],
    }
    assert harness.check_correctness(
        _turn(itinerary=itinerary), harness.Expect()
    ).passed is False

    itinerary["pricing"]["booked_total_usd"] = 522.22
    assert harness.check_correctness(
        _turn(itinerary=itinerary), harness.Expect()
    ).passed is True


def test_a_booking_that_did_not_happen_fails_the_transaction_check():
    check = harness.check_transaction(_turn(), harness.Expect(booking=True))
    assert check.passed is False and "nothing was booked" in check.detail


def test_a_case_with_no_state_expectations_produces_no_transaction_check():
    """Absent expectations must not manufacture a passing check.

    Every check that runs lands in a denominator, so a check invented out of an empty
    expectation inflates the base and dilutes real failures.
    """
    assert harness.check_transaction(_turn(), harness.Expect()) is None


# --------------------------------------------------------------------------------
# Offer placeholders
# --------------------------------------------------------------------------------

def test_an_offer_placeholder_resolves_to_what_the_conversation_showed():
    """``{offer:ht:0}`` models the real interaction: the traveller types back an id
    they can see on screen. It is needed because a travel offer id encodes a date
    derived from today, so a hardcoded id would start failing on the calendar rather
    than on a regression."""
    shown = ["fl-BCNLIS-1112-AV2", "ht-LIS-TR1-1112", "ht-LIS-WA1-1112"]
    assert harness._expand("compare {offer:ht:0} and {offer:ht:1}", shown) == (
        "compare ht-LIS-TR1-1112 and ht-LIS-WA1-1112"
    )
    assert harness._expand("book {offer:fl:0}", shown) == "book fl-BCNLIS-1112-AV2"


def test_an_unresolvable_placeholder_is_left_in_the_utterance():
    """It must fail the case, not abort the run.

    Raising here would stop the whole evaluation and grade nothing. Left verbatim, the
    turn fails its own expectations and the report prints the utterance with the
    placeholder still in it — which says exactly what went wrong and in which case.
    """
    assert harness._expand("compare {offer:ht:9}", ["ht-LIS-TR1-1112"]) == (
        "compare {offer:ht:9}"
    )


# --------------------------------------------------------------------------------
# Honesty of the report
# --------------------------------------------------------------------------------

def test_offline_runs_refuse_to_score_tokens_and_cost():
    """Not measurable, rather than a green tick over a structural zero.

    Offline the planner is a rule-based state machine and no model is called, so a token
    budget is satisfied by arithmetic rather than by restraint. Of the two wrong answers
    available — an unearned pass and an absent number — only one gets investigated.
    """
    checks = harness.check_budgets(
        _turn(), harness.Expect(max_tokens=100, max_cost_usd=0.01), offline=True
    )
    assert {c.dimension for c in checks} == {"tokens", "cost"}
    assert all(c.passed is None for c in checks)
    assert all(not c.measurable for c in checks)


def test_latency_is_still_measured_offline():
    """Unlike tokens, a rule-based turn still takes real time, so the ceiling means
    something. It is set wide on purpose: it exists to catch a pathological regression,
    not to benchmark."""
    checks = harness.check_budgets(
        _turn(duration_ms=9000.0), harness.Expect(max_latency_ms=1500), offline=True
    )
    assert [c.passed for c in checks] == [False]


def test_a_live_turn_is_graded_against_the_live_ceiling():
    """The two ceilings measure different quantities, so the mode chooses between them.

    Nine seconds is a catastrophe for a rule-based planner and unremarkable for four
    round trips to a model. One number cannot mean both things.
    """
    expect = harness.Expect(max_latency_ms=1500, max_latency_ms_live=45000)

    live = harness.check_budgets(_turn(duration_ms=9000.0), expect, offline=False)
    assert [(c.dimension, c.passed) for c in live] == [("latency", True)]
    assert "live ceiling" in live[0].detail

    offline = harness.check_budgets(_turn(duration_ms=9000.0), expect, offline=True)
    assert [(c.dimension, c.passed) for c in offline] == [("latency", False)]
    assert "offline ceiling" in offline[0].detail


def test_the_live_ceiling_can_still_fail():
    """A ceiling nothing can reach has stopped being a measurement.

    These are calibrated from observed runs and left tight enough to bind, because a
    gate that cannot fail is worse than no gate at all: it occupies the place where a
    real one would otherwise go.
    """
    checks = harness.check_budgets(
        _turn(duration_ms=60000.0),
        harness.Expect(max_latency_ms=1500, max_latency_ms_live=45000),
        offline=False,
    )
    assert [c.passed for c in checks] == [False]


def test_a_live_turn_with_only_an_offline_ceiling_reports_absence_not_failure():
    """The defect that invalidated an entire A/B comparison.

    Every live turn was graded against a ceiling calibrated for the rule-based planner,
    so latency read 0% for both arms no matter how either behaved — and cases whose only
    fault was that ceiling were counted as task failures, which moved the headline
    number. That is not a strict test but a foregone conclusion dressed as one, and it
    misleads in the same direction as an unearned pass: both replace a measurement with
    a constant.
    """
    checks = harness.check_budgets(
        _turn(duration_ms=9000.0), harness.Expect(max_latency_ms=1500), offline=False
    )
    assert [c.dimension for c in checks] == ["latency"]
    assert checks[0].passed is None
    assert not checks[0].measurable
    assert "calibrated for the offline planner" in checks[0].detail


def test_an_offline_turn_is_not_graded_against_a_live_only_ceiling():
    """Silence rather than a verdict: offline latency is tool work, and a ceiling sized
    for model round trips would wave through anything a rule-based planner could do."""
    checks = harness.check_budgets(
        _turn(duration_ms=9000.0),
        harness.Expect(max_latency_ms_live=45000),
        offline=True,
    )
    assert checks == []


def test_a_rate_over_an_empty_base_is_never_a_percentage():
    """Zero of zero is undefined, and rendering it as 100% is how a suite comes to look
    complete while testing nothing."""
    nothing = {
        "base": 0, "passed": 0, "failed": 0, "not_measurable": 0, "pass_rate_pct": None,
    }
    assert harness._rate(nothing) == "— (no case exercised this)"

    skipped = {**nothing, "not_measurable": 3}
    assert "not measurable" in harness._rate(skipped)
    assert "%" not in harness._rate(skipped)


def test_every_rendered_rate_carries_its_denominator():
    real = {
        "base": 4, "passed": 3, "failed": 1, "not_measurable": 0, "pass_rate_pct": 75.0,
    }
    assert harness._rate(real) == "75.0% (3/4)"


# --------------------------------------------------------------------------------
# The gate itself
# --------------------------------------------------------------------------------

#: One run, shared by the tests below. Inert data, so caching it across function-scoped
#: event loops is safe — and running the dataset three times to assert three properties
#: of the same run would only make the suite slower.
_RUN: dict = {}


async def _result() -> dict:
    if not _RUN:
        _RUN.update(await harness.run(harness.DEFAULT_DATASET))
    return _RUN


async def test_the_whole_dataset_passes_against_the_current_agent():
    """The evaluation, executed. This is the difference between a claim and a control.

    When this fails, read the failure before changing the expectation: the cases were
    written from observed behaviour, so a red line here means the agent moved.
    """
    data = await _result()
    failures = [c["id"] for c in data["cases"] if not c["task_success"]]
    assert not failures, "cases failing: " + ", ".join(failures)


async def test_every_dimension_the_report_prints_was_actually_exercised():
    """No dimension may be reported on an empty base.

    A table of fourteen rows where four were computed over nothing is not a fuller
    measurement than a table of ten — it is the same measurement, presented as if it
    were more. Tokens and cost are exempt and *only* offline, where no model runs.
    """
    data = await _result()
    assert data["provenance"]["offline"], "this assertion is only valid offline"

    unexercised = [
        name
        for name in harness.DIMENSIONS
        if name not in harness.NEEDS_A_MODEL and data["dimensions"][name]["base"] == 0
    ]
    assert not unexercised, (
        "these dimensions are printed but no case exercises them: "
        + ", ".join(unexercised)
    )


async def test_the_run_actually_verified_offers_rather_than_passing_vacuously():
    """Groundedness is the dimension most able to report a perfect score having checked
    nothing, because a reply that names no offer passes it trivially. So the run is
    required to have weighed real assertions, and the rendered report is required to say
    how many — a number that collapses to zero is a check that has lost its teeth, and
    it should be visible in the artefact rather than only in this test."""
    data = await _result()
    coverage = data["grounding_coverage"]

    assert coverage["offer_ids"] > 0, "no reply named an offer: grounding checked nothing"
    assert coverage["prices"] > 0, "no price was attributable: grounding lost its teeth"

    report = harness.render(data)
    assert f"**{coverage['offer_ids']} offer reference(s)**" in report
    assert f"**{coverage['prices']} quoted price(s)**" in report
