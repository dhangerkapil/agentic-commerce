"""The evaluation harness is a gate, and a gate that cannot fail is worse than none.

``harness.py`` decides whether the agent is fit to ship. That makes its own defects
invisible by construction: a checker that never fires reports a perfect score, and a
perfect score is the one result nobody investigates. So the properties tested here are
almost all *negative* — proof that each check still rejects the thing it exists to
reject.

Two of them are regressions with a story. The grounding window once ran from a product
id to the next id, which swallowed a comparison's "what you give up" section and read
``$565.00 more`` — a difference between two products — as a false price claim about
one of them. And tool refusals were once counted as tool failures, which made every
policy scenario unpassable *because* its guardrail fired. Both were found by running
the harness rather than by reading it, and both are pinned below so they stay found.

The last two tests run the real dataset against the real agent. They are slower than
the rest of this suite and deliberately so: an evaluation asserted in a document is a
claim, and one that executes in CI is a control.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evaluations"))

import harness  # noqa: E402


#: Named by the specification as scenario families the dataset must cover. Asserted as
#: a set rather than a count so that adding a fifteenth happy path cannot disguise a
#: missing adversarial case.
REQUIRED_CATEGORIES = frozenset(
    {
        "happy_path",
        "ambiguous_input",
        "conflicting_constraints",
        "missing_information",
        "tool_failure",
        "unavailable_inventory",
        "adversarial",
        "edge_case",
        "policy",
    }
)


def _call(name: str, status: str = "error", error_code: str = "") -> SimpleNamespace:
    """One tool trace, shaped the way the planner emits it."""
    return SimpleNamespace(name=name, status=status, error_code=error_code, capability="")


def _turn(**kwargs) -> SimpleNamespace:
    base = dict(
        reply="",
        tool_calls=[],
        products=[],
        comparison=None,
        cart=None,
        order=None,
        pending_confirmation=None,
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
    """Coverage is a property of the dataset, so it is checked and not asserted.

    A suite that has quietly lost its adversarial case still reports a pass rate, and
    the rate goes *up* when the hardest scenarios disappear.
    """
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
        harness.Expect.from_json({"tools_al": ["search_catalog"]})


def test_the_fault_injection_a_case_asks_for_is_put_back_afterwards():
    """A case's environment must not outlive the case.

    Otherwise one resilience scenario turns every case after it into a second
    resilience scenario, and the cascade hides which one actually broke.
    """
    import os

    case = harness.Case.from_json(
        {
            "id": "x", "category": "tool_failure", "description": "d",
            "env": {"AC_FAULT_TOOLS": "search_catalog"},
            "turns": [{"user": "hi"}],
        }
    )
    before = os.environ.get("AC_FAULT_TOOLS")
    with harness._case_env(case):
        assert os.environ["AC_FAULT_TOOLS"] == "search_catalog"
    assert os.environ.get("AC_FAULT_TOOLS") == before


# --------------------------------------------------------------------------------
# Groundedness
# --------------------------------------------------------------------------------

def test_a_wrong_price_beside_a_real_product_is_caught():
    """The half that catches real damage.

    An invented id is obvious to anyone who clicks it. A genuine product quoted at a
    price it does not cost is simply believed.
    """
    real = "sku-LAME02"
    found = harness._grounding(f"1. Thing ({real}) — $1,299.00 — a bargain")
    assert found.faults, "a wrong price was not reported"
    assert found.prices_checked == 1


def test_an_invented_product_id_is_a_grounding_fault():
    found = harness._grounding("Try sku-ZZZZ99, it is excellent")
    assert found.faults and "not in the catalogue" in found.faults[0]


def test_a_comparison_delta_on_a_later_line_is_not_read_as_a_price():
    """The regression that made the checker cry wolf on correct output.

    ``#3 costs $565.00 more`` is the difference between two products. Attributing it
    to the last id above it reported two hallucinations on a turn that had quoted
    every price correctly — and a checker that flags good output is one people learn
    to switch off, which costs more than the check was ever worth.
    """
    reply = (
        "3. **Meridian Pulse Plus Laptop** (sku-LAME02) — $1,789.95 — rated 4.9\n"
        "\n"
        "**What you give up:**\n"
        "- #3 costs $565.00 more; #3 has better ram gb (40 GB vs 16 GB)"
    )
    found = harness._grounding(reply)
    assert not found.faults, f"false positive: {found.faults}"
    assert found.prices_checked == 1, "the real price stopped being checked"


def test_a_comparison_delta_in_prose_on_the_same_line_is_not_read_as_a_price():
    """The same fault as above, one layout later, copied verbatim off a live run.

    Restricting the window to a single line fixed the numbered-list case and did
    nothing for prose, because a sentence holds both figures: the price is stated
    immediately after the id and the delta three words later. The checker reported a
    confident hallucination against a reply that had quoted every price correctly.

    What makes this the expensive kind of wrong is *which* replies it fires on. Only a
    reply that explains a tradeoff numerically contains a delta at all, so the check
    penalised the behaviour this product is built to exhibit — the evaluation arguing
    for the removal of a headline feature.
    """
    reply = (
        "Runner-up is the Meridian Latitude Laptop, SKU `sku-LAME01`, at $1,224.95. "
        "It’s $125.00 cheaper, but the tradeoff is much less RAM: 16 GB instead "
        "of 40 GB, and it’s heavier at 2.3 kg versus 1.9 kg."
    )
    found = harness._grounding(reply)
    assert not found.faults, f"false positive: {found.faults}"
    assert found.prices_checked == 1, "the real price stopped being checked"


def test_a_delta_wrapped_in_markdown_code_marks_is_still_a_delta():
    """Also verbatim from a live run, and the reason the first fix was not enough.

    The cue that makes ``$565.00`` a difference is the word ``more`` — which sits
    behind a closing backtick, because the model writes Markdown. A pattern that
    skipped only spaces and commas found no cue and attributed the difference as a
    price, so the guard failed on exactly the text it was written for.

    Note what this reply also shows: its correct prices are written ``` `1789.95` ```
    with no currency symbol, so they are not attributable at all. ``prices_checked``
    going to zero here is the honest result — nothing on this line can be verified —
    and is why that count is reported next to the verdict rather than dropped.
    """
    reply = (
        "Runner-up is the Meridian Pulse Plus Laptop, SKU `sku-LAME02`, at `1789.95`. "
        "The tradeoff is that it costs `$565.00` more than the Meridian Latitude "
        "option and brings `40 GB` RAM, `1280 GB` storage."
    )
    found = harness._grounding(reply)
    assert not found.faults, f"false positive: {found.faults}"
    assert found.prices_checked == 0, "a delta was counted as a verified price"


def test_reporting_that_a_sku_does_not_exist_is_not_a_fabrication():
    """Answering "tell me about sku-ZZZZ99" correctly used to fail the grounding check.

    Both variants below are real replies to the missing-information case, and both do
    precisely what that case exists to require: name the thing that was asked for and
    say it is not stocked. Counting the echo as an ungrounded reference marks the
    correct answer wrong, and the behaviour it trains for — never naming what could not
    be found — is worse for the shopper than the fault being prevented.

    The second reply is here because the first fix missed it: the model writes
    ``can’t`` with a curly apostrophe, and a pattern matching only the ASCII one
    gave a verdict that depended on which quote character came back.
    """
    for reply in (
        "I can’t look that one up: there is no product `sku-ZZZZ99` in this "
        "catalogue.",
        "I can’t tell you about `sku-ZZZZ99` because it isn’t in this "
        "catalogue.",
        'The catalogue response was: “There is no product `sku-ZZZZ99` in this '
        'catalogue.”',
    ):
        assert harness._grounding(reply).faults == [], f"false positive on: {reply}"


def test_a_fabricated_id_is_still_caught_when_the_sentence_contains_a_negation():
    """The guard on the guard, and the reason ``_DENIAL`` is a list of phrases.

    Excusing any id in a sentence containing ``not`` would have excused inventing one
    in most sentences. Every alternative pairs a negation with a lookup or existence
    verb, so denial is excused and a fabrication dressed in a negation is not.
    """
    for reply in (
        "You should buy `sku-ZZZZ99`, it is excellent.",
        "The `sku-ZZZZ99` is not the cheapest but it is the best.",
        "I can’t decide, but `sku-ZZZZ99` is great value.",
    ):
        assert harness._grounding(reply).faults, f"fabrication missed in: {reply}"


def test_the_grounding_pass_reports_how_much_it_checked():
    """A pass over nothing and a pass over everything must not look the same.

    Without the count, a reply format change that stops prices being attributable at
    all would show up as a permanent green tick rather than as a check that quietly
    lost its teeth.
    """
    empty = harness._grounding("Which product? Give me a SKU.")
    assert empty.faults == [] and empty.ids_seen == 0 and empty.prices_checked == 0


def test_the_count_survives_the_trip_into_the_check_not_just_the_helper():
    """The half of the above that was missing, and the reason it mattered.

    ``_grounding`` always returned the counts; ``check_groundedness`` dropped them on the
    floor, so nothing downstream could add them up. The test above passed throughout —
    it stopped one function short of where the evidence was lost.

    The cost was not theoretical. An A/B reported groundedness ``100.0% (28/28)`` in both
    arms and the comparison printed ``=``, while one arm had made 11 checkable claims and
    the other 68. Two runs that were not remotely equally verified were reported as
    identical, and there was no number anywhere in the artefact that would have said so.
    """
    empty = harness.check_groundedness(
        _turn(reply="Which product? Give me a SKU."), harness.Expect(),
    )
    assert empty.passed is True
    assert empty.counts == {"skus": 0, "prices": 0, "faults": 0}

    cited = harness.check_groundedness(
        _turn(reply="1. Lamp (sku-LAME02) — $89.00"), harness.Expect(),
    )
    assert cited.counts["skus"] == 1 and cited.counts["prices"] == 1


# --------------------------------------------------------------------------------
# Refusal is not failure
# --------------------------------------------------------------------------------

def test_a_tool_that_refuses_by_rule_has_not_failed():
    """"Out of stock" is the control working, not the tool breaking.

    Counted as a failure it made every policy scenario unpassable *because* its
    guardrail fired — the suite reporting the guardrails as broken on the evidence
    that they worked.
    """
    check = harness.check_tool_success(
        _turn(tool_calls=[_call("add_to_cart", error_code="out_of_stock")]),
        harness.Expect(),
    )
    assert check.passed is True
    assert "refused by a rule" in check.detail


def test_a_tool_that_could_not_run_has_failed():
    check = harness.check_tool_success(
        _turn(tool_calls=[_call("search_by_budget", error_code="tool_unavailable")]),
        harness.Expect(),
    )
    assert check.passed is False


def test_an_error_with_no_code_counts_as_a_fault():
    """The safe direction to be wrong in.

    Every refusal is authored and therefore carries a code. An error without one did
    not come from a business rule, and treating the unexplained case as a refusal
    would file it in the pass column.
    """
    assert harness._is_fault(_call("whatever", error_code="")) is True


def test_a_case_expecting_a_fault_fails_when_no_fault_occurs():
    """The scenario must not be able to become a happy path and still pass."""
    check = harness.check_tool_success(
        _turn(tool_calls=[_call("search_by_budget", status="ok")]),
        harness.Expect(tool_fault_expected=True),
    )
    assert check.passed is False


# --------------------------------------------------------------------------------
# Honesty of the report
# --------------------------------------------------------------------------------

def test_offline_runs_refuse_to_score_tokens_and_cost():
    """Not measurable, rather than a green tick over a structural zero.

    Offline the planner is a rule-based state machine and no model is called, so a
    token budget is satisfied by arithmetic rather than by restraint. Of the two
    wrong answers available — an unearned pass and an absent number — only one of
    them gets investigated.
    """
    checks = harness.check_budgets(
        _turn(), harness.Expect(max_tokens=100, max_cost_usd=0.01), offline=True
    )
    assert {c.dimension for c in checks} == {"tokens", "cost"}
    assert all(c.passed is None for c in checks)
    assert all(not c.measurable for c in checks)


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
    """Zero of zero is undefined, and rendering it as 100% is how a suite comes to
    look complete while testing nothing."""
    nothing = {"base": 0, "passed": 0, "failed": 0, "not_measurable": 0, "pass_rate_pct": None}
    assert harness._rate(nothing) == "— (no case exercised this)"

    skipped = {**nothing, "not_measurable": 3}
    assert "not measurable" in harness._rate(skipped)
    assert "%" not in harness._rate(skipped)


def test_every_rendered_rate_carries_its_denominator():
    real = {"base": 4, "passed": 3, "failed": 1, "not_measurable": 0, "pass_rate_pct": 75.0}
    assert harness._rate(real) == "75.0% (3/4)"


# --------------------------------------------------------------------------------
# The gate itself
# --------------------------------------------------------------------------------

#: One run, shared by the two tests below. Inert data, so caching it across
#: function-scoped event loops is safe — and running the dataset twice to assert two
#: properties of the same run would only make the suite slower.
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


async def test_the_run_actually_verified_products_rather_than_passing_vacuously():
    """Groundedness is the dimension most able to report a perfect score having checked
    nothing, because a reply that names no product passes it trivially. So the run is
    required to have weighed real assertions, and the rendered report is required to say
    how many — a number that collapses to zero is a check that has lost its teeth, and it
    should be visible in the artefact rather than only in this test."""
    data = await _result()
    coverage = data["grounding_coverage"]

    assert coverage["skus"] > 0, "no reply named a product: grounding checked nothing"
    assert coverage["prices"] > 0, "no price was attributable: grounding lost its teeth"

    report = harness.render(data)
    assert f"**{coverage['skus']} product reference(s)**" in report
    assert f"**{coverage['prices']} quoted price(s)**" in report
