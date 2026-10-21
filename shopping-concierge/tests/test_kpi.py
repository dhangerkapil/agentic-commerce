"""The numbers that get put on a slide.

Everything in this module is arithmetic over an event log, which means every bug in it
produces a plausible number rather than an error. That is the whole risk: a funnel with
the wrong denominator, an average order value that sums where it should mean, or a rate
that renders ``0.0%`` because nothing was in its base will all be read aloud in a room
and believed.

So the tests here are mostly about *honesty properties* rather than values:

* a rate with an empty base is undefined, not zero;
* every rate travels with the thing it divides by;
* a metric that improves by going down is not celebrated for going up;
* a rate whose base moved is not called an improvement at all;
* a ratio with a zero denominator says why it is absent instead of printing a big number.

Each of those was a real reporting bug at some point in this project, and the one that
did the most damage — an injected fault that made *cart abandonment improve* because
fewer sessions reached a cart — is pinned twice.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from shopping_concierge import kpi

BASE = datetime(2026, 9, 26, 10, 0, 0, tzinfo=timezone.utc)


def ev(kind: str, name: str = "", *, session: str = "s1", offset: int = 0, **fields):
    """One event, with the envelope every real event carries."""
    return {
        "kind": kind,
        "name": name,
        "session_id": session,
        "user_id": "u1",
        "solution": "shopping",
        "ts": (BASE + timedelta(seconds=offset)).isoformat(),
        **fields,
    }


def turn(session: str, *, offset: int = 0, failed: bool = False, mode: str = "offline",
         duration_ms: float = 40.0, **fields):
    return ev("business", "turn_completed", session=session, offset=offset,
              failed=failed, mode=mode, duration_ms=duration_ms, **fields)


def rolls_for(events):
    return list(kpi.sessionise(events).values())


# --------------------------------------------------------------------------------
# The honesty rule: an empty base has no answer
# --------------------------------------------------------------------------------

def test_a_rate_with_nothing_in_its_base_is_undefined_not_zero():
    """``0.0`` here is the tempting shortcut and it is wrong in a flattering direction.

    "Cart abandonment 0.0% of sessions that created a cart" reads as *no cart was
    abandoned* when in truth no cart existed, and "checkout completion 0.0%" reads as
    *every checkout failed* when none was requested. One of those looks like success and
    the other like a crisis, and both are the same absence of data.
    """
    assert kpi._pct(0, 0) is None
    assert kpi._pct(5, 0) is None
    assert kpi._pct(0, 4) == 0.0, "a real zero out of four is still a zero"


def test_a_missing_rate_renders_as_a_dash_and_never_as_the_word_none():
    """``f"{value}%"`` on a ``None`` produces ``None%``.

    That string is exactly how a missing denominator escapes into a report that is
    otherwise careful about them, and it is one keystroke away at every call site.
    """
    assert kpi._pct_str(None) == "—"
    assert kpi._pct_str(33.3) == "33.3%"
    assert "None" not in kpi._pct_str(None)


def test_sub_cent_money_is_not_rendered_as_free():
    """Per-session model cost lives in the fourth decimal place.

    Two-decimal formatting renders all of it as ``$0.00``, which reads as free and makes
    the entire cost half of the ROI statement look like it was never measured.
    """
    assert kpi._rate(0.00042) == "$0.00042"
    assert kpi._rate(0.00040) == "$0.0004", "trailing zeros are noise, not precision"
    assert kpi._rate(0) == "$0.00"
    assert kpi._rate(12.5) == "$12.50"
    assert kpi._rate(None) == "—"


def test_money_that_is_not_a_number_is_a_dash():
    assert kpi._money(None) == "—"
    assert kpi._money(303.75) == "$303.75"


def test_every_kpi_rate_is_published_with_the_thing_it_divides_by():
    """A conversion rate without its base is a number two people read two ways.

    Enumerated from the output rather than from a list here, so a rate added later
    without a denominator beside it fails this test instead of reaching a slide.
    """
    kpis = kpi.business_kpis(rolls_for([turn("s1")]))

    rates = [k for k in kpis if k.endswith("_rate_pct")]
    assert rates, "no rates in the KPI block — this test has stopped testing anything"
    for rate in rates:
        stem = rate[: -len("_rate_pct")]
        assert f"{stem}_denominator" in kpis, f"{rate} is published without its base"


# --------------------------------------------------------------------------------
# Session roll-up
# --------------------------------------------------------------------------------

def test_events_with_no_session_are_dropped_rather_than_pooled():
    """Bucketing them under ``""`` invents one enormous session.

    They come from direct tool calls and from Playground requests with no session
    header; pooled, they corrupt every per-session rate in the report at once.
    """
    events = [turn("s1"), turn("", offset=1), ev("business", "cart_created", session="")]
    rolls = kpi.sessionise(events)

    assert set(rolls) == {"s1"}


def test_a_session_that_adds_four_products_has_created_one_cart():
    """``carts`` is a set because ``cart_updated`` fires once per change.

    Counted as a tally, a shopper filling a basket would inflate cart creation — the
    stage immediately above conversion — and make the funnel's worst drop-off vanish.
    """
    events = [
        turn("s1"),
        ev("business", "cart_created", cart_id="c1"),
        *[ev("business", "cart_updated", cart_id="c1", action="add", offset=i)
          for i in range(1, 5)],
    ]
    roll = rolls_for(events)[0]

    assert roll.carts == {"c1"}
    assert roll.cart_created is True
    assert roll.cart_adds == 4

    kpis = kpi.business_kpis([roll])
    assert kpis["carts_created"] == 1
    assert kpis["cart_adds"] == 4


def test_a_cart_created_and_never_filled_still_counts_as_created():
    """Otherwise "created" silently means "created and populated".

    The drop-off between those two is the one most worth seeing, and folding them
    together removes it from the funnel without removing the stage.
    """
    roll = rolls_for([turn("s1"), ev("business", "cart_created", cart_id="c1")])[0]

    assert roll.cart_created is True
    assert roll.cart_adds == 0


def test_a_satisfied_short_conversation_is_not_an_abandoned_cart():
    """Abandonment is "built a cart and left", not "did not order".

    Counting every order-less session as abandonment fills the number with successful
    short conversations — and cart abandonment is the one retail metric everybody in the
    room already has an instinct about, so a wrong denominator there is the fastest way
    to lose them.
    """
    asked_a_price = rolls_for([turn("s1"), ev("business", "products_presented", count=3)])[0]
    assert asked_a_price.abandoned is False

    left_a_cart = rolls_for([
        turn("s2"),
        ev("business", "cart_created", session="s2", cart_id="c2"),
    ])[0]
    assert left_a_cart.abandoned is True


def test_an_unknown_business_event_is_ignored_rather_than_guessed_at():
    """Adding an event to the vocabulary changes published numbers, so it is deliberate."""
    events = [turn("s1"), ev("business", "shopper_sneezed", session="s1")]
    roll = rolls_for(events)[0]

    assert roll.turns == 1
    assert "shopper_sneezed" not in kpi.KNOWN_BUSINESS_EVENTS


def test_a_session_that_spanned_a_restart_is_reported_as_mixed():
    """Not silently as whichever mode happened to be last.

    An offline turn has no model call. A session reported as ``live`` that was half
    scripted has a cost and a latency that belong to neither mode.
    """
    events = [turn("s1", mode="offline"), turn("s1", mode="live", offset=5)]
    assert rolls_for(events)[0].mode == "mixed"

    assert rolls_for([turn("s1", mode="live")])[0].mode == "live"
    assert kpi.SessionRoll(session_id="empty").mode == "unknown"


# --------------------------------------------------------------------------------
# Values: orders are not sessions
# --------------------------------------------------------------------------------

def test_average_order_value_is_the_mean_of_orders_not_of_sessions():
    """A session may order twice — the double-spend guard is per cart, not per session.

    Derived from a session total, a window whose only two orders were $180 each reports
    an average order value of $360, which is a number no order in the system had.
    """
    events = [
        turn("s1"),
        ev("business", "order_placed", order_total_usd=180.0, item_count=1, offset=1),
        ev("business", "order_placed", order_total_usd=180.0, item_count=1, offset=2),
    ]
    kpis = kpi.business_kpis(rolls_for(events))

    assert kpis["orders"] == 2
    assert kpis["ordering_sessions"] == 1
    assert kpis["average_order_value_usd"] == 180.0
    assert kpis["total_order_value_usd"] == 360.0


def test_conversion_counts_conversations_and_value_counts_transactions():
    """The two units in one function, pinned apart.

    Conversion asks "did this conversation reach an order", which is a question about
    the conversation. Value asks what was bought. Confusing them makes a conversion rate
    that can exceed 100%.
    """
    events = [
        turn("s1"),
        ev("business", "order_placed", order_total_usd=100.0, offset=1),
        ev("business", "order_placed", order_total_usd=100.0, offset=2),
        turn("s2"),
    ]
    kpis = kpi.business_kpis(rolls_for(events))

    assert kpis["orders"] == 2
    assert kpis["conversion_rate_pct"] == 50.0, "two orders in one of two sessions is 50%"
    assert kpis["conversion_rate_pct"] <= 100.0


def test_one_reference_twice_is_one_order_however_far_apart_the_copies_are():
    """The other half of a fix that lives in two modules, tested where the fold is.

    ``confirm_checkout`` re-emits ``order_placed`` when it recovers a transaction whose
    response was lost, because the alternative — a sale the report never counted —
    cannot be repaired afterwards from an append-only log. That choice is only safe if
    the duplicate is recognisable here, and the reference is what makes it so.

    Two copies in different sessions, because that is what the retry actually produces:
    the second request is a new conversation. A dedupe scoped to one session would fold
    both and report two baskets sold for a reference that exists once.

    Neither copy carries a cart id, so this exercises the *fallback* half of
    :func:`kpi.transaction_identity` — what a stored event written before the field
    existed still folds on. The cart-keyed path the live emitter actually takes is
    covered in ``test_consent_gate`` section 6b.
    """
    events = [
        turn("s1"),
        ev("business", "order_placed", order_reference="AC-SAME01",
           order_total_usd=150.0, item_count=2, offset=1),
        turn("s2", offset=10),
        ev("business", "order_placed", session="s2", order_reference="AC-SAME01",
           order_total_usd=150.0, item_count=2, reconciled=True, offset=11),
    ]
    rolls = kpi.sessionise(events)
    kpis = kpi.business_kpis(list(rolls.values()))

    assert kpis["orders"] == 1
    assert kpis["total_order_value_usd"] == 150.0
    assert kpis["average_order_value_usd"] == 150.0

    # First copy wins, so the sale stays with the session that actually made it — the
    # stream is chronological, and attributing it to the retry would move revenue onto
    # whichever conversation happened to notice the loss.
    assert rolls["s1"].order_completed is True
    assert rolls["s2"].order_completed is False
    assert kpis["ordering_sessions"] == 1


def test_two_references_in_one_session_are_still_two_orders():
    """The control for the test above: the dedupe keys on a transaction, not a session.

    Without this, a dedupe that simply counted ``order_placed`` once per session — or
    once per report — would pass the test above and silently delete the legitimate
    second order that ``test_average_order_value…`` exists to protect.
    """
    events = [
        turn("s1"),
        ev("business", "order_placed", order_reference="AC-ONE",
           order_total_usd=180.0, item_count=1, offset=1),
        ev("business", "order_placed", order_reference="AC-TWO",
           order_total_usd=180.0, item_count=1, offset=2),
    ]
    kpis = kpi.business_kpis(rolls_for(events))

    assert kpis["orders"] == 2
    assert kpis["total_order_value_usd"] == 360.0


def test_a_transaction_event_with_no_identity_at_all_is_never_silently_dropped():
    """Deduplication must not become a filter for events that predate both fields.

    An event carrying neither a cart id nor an ``order_reference`` cannot be matched
    against anything, and the two available answers are "count it" and "drop it".
    Dropping is the one that loses money it cannot get back, so the identity-less event
    is always folded — the risk is a double count in a case nothing in this codebase
    produces, against a guaranteed undercount in one it used to.

    Two of them, so the assertion distinguishes "folded because unmatchable" from
    "folded once and the second thrown away": both are counted.
    """
    events = [
        turn("s1"),
        ev("business", "order_placed", order_total_usd=99.0, item_count=1, offset=1),
        ev("business", "order_placed", order_total_usd=99.0, item_count=1, offset=2),
    ]
    kpis = kpi.business_kpis(rolls_for(events))

    assert kpis["orders"] == 2
    assert kpis["total_order_value_usd"] == 198.0


def test_a_transaction_event_with_no_reference_is_still_identified_by_its_basket():
    """A missing field narrows the identity; it does not remove the record.

    The reference is part of the key, not a fallback for the cart id — two commits
    against the same cart are two transactions, which is what
    ``test_a_cart_reordered_after_a_reversal_is_counted`` in the consent-gate suite
    exists to hold. What this one fixes is the other half of that rule: an event that
    carries no reference contributes an empty string rather than dropping out of the
    fold entirely.

    ``confirm_checkout`` always sends both fields, but a stored event written before the
    reference existed — or a guardrail emitted from a turn that never got one back —
    carries only the cart id. Such an event is still identified, by the owner and the
    basket with an empty third field, so it is counted once and a replay of it turning up
    in a later conversation is still recognised as the same basket.
    """
    events = [
        turn("s1"),
        ev("business", "order_placed", cart_id="c1",
           order_total_usd=99.0, item_count=1, offset=1),
        turn("s2", offset=10),
        ev("business", "order_placed", session="s2", cart_id="c1",
           order_total_usd=99.0, item_count=1, offset=11),
    ]
    kpis = kpi.business_kpis(rolls_for(events))

    assert kpis["orders"] == 1
    assert kpis["total_order_value_usd"] == 99.0


# --------------------------------------------------------------------------------
# Latency
# --------------------------------------------------------------------------------

def test_a_percentile_is_always_a_latency_something_actually_took():
    """Nearest-rank, not interpolated.

    Interpolation produces a number nobody experienced, which is fine for a chart and
    misleading in a table headed "p95".
    """
    values = [10.0, 20.0, 30.0, 40.0]
    for p in (50, 95, 99):
        assert kpi._percentile(values, p) in values

    assert kpi._percentile([], 95) == 0.0
    assert kpi._percentile([7.0], 99) == 7.0


def test_latency_is_split_by_mode():
    """Averaging a 40 ms scripted turn with a 6 s live one describes neither.

    Worse, it makes a change of execution mode look like a latency win.
    """
    events = [turn("s1", mode="offline", duration_ms=40.0),
              turn("s2", mode="live", duration_ms=6000.0)]
    rolls = rolls_for(events)
    tech = kpi.technical(events, rolls)

    assert set(tech["latency_ms_by_mode"]) == {"offline", "live"}
    assert tech["latency_ms_by_mode"]["offline"]["p50"] == 40.0
    assert tech["latency_ms_by_mode"]["live"]["p50"] == 6000.0


# --------------------------------------------------------------------------------
# The funnel
# --------------------------------------------------------------------------------

def test_the_funnel_reports_share_of_all_and_step_conversion_separately():
    """They differ at every stage below the first, and conflating them is a 3x error.

    One session in three ordering is 33% of all sessions *and* 100% of the sessions that
    asked to check out. Both are true; quoting one under the other's label is not.
    """
    events = [
        turn("s1"),
        ev("business", "products_presented", count=3, offset=1),
        ev("business", "cart_created", cart_id="c1", offset=2),
        ev("business", "checkout_requested", cart_id="c1", offset=3),
        ev("business", "order_placed", cart_id="c1", order_total_usd=99.0, offset=4),
        turn("s2"),
        ev("business", "products_presented", session="s2", count=2, offset=1),
        turn("s3"),
        ev("business", "products_presented", session="s3", count=2, offset=1),
    ]
    stages = {s["key"]: s for s in kpi.funnel(rolls_for(events))}

    assert stages["order_completed"]["share_of_all_pct"] == 33.3
    assert stages["order_completed"]["step_conversion_pct"] == 100.0
    assert stages["cart_created"]["dropped"] == 2


def test_a_stage_somebody_entered_from_outside_reports_no_step_conversion():
    """The funnel's stages are not nested, and pretending they are prints 150%.

    "add sku-HEAU01 to my cart" creates a cart having been shown nothing, so that session
    reaches ``cart_created`` without reaching ``discovered``. Two sessions that searched
    plus one that went straight to the SKU is three carts from two discoveries — and
    "step conversion" means "of the sessions that got here, how many went on", which is
    simply false once somebody arrived from elsewhere.
    """
    searched = [
        e
        for s in ("s1", "s2")
        for e in (turn(s), ev("business", "products_presented", session=s, count=3, offset=1),
                  ev("business", "cart_created", session=s, cart_id=f"c-{s}", offset=2))
    ]
    direct = [turn("s3"), ev("business", "cart_created", session="s3", cart_id="c3", offset=1)]

    stages = {s["key"]: s for s in kpi.funnel(rolls_for(searched + direct))}

    assert stages["discovered"]["sessions"] == 2
    assert stages["cart_created"]["sessions"] == 3
    assert stages["cart_created"]["bypassed"] == 1
    assert stages["cart_created"]["step_conversion_pct"] is None, (
        "a stage with more sessions than the one above it reported a step conversion"
    )


def test_a_properly_nested_stage_still_reports_its_rate():
    """Non-vacuous in the other direction: the guard must not blank every rate."""
    events = [
        turn("s1"),
        ev("business", "products_presented", count=3, offset=1),
        ev("business", "cart_created", cart_id="c1", offset=2),
        ev("business", "checkout_requested", cart_id="c1", offset=3),
        ev("business", "order_placed", cart_id="c1", order_total_usd=99.0, offset=4),
    ]
    stages = {s["key"]: s for s in kpi.funnel(rolls_for(events))}

    assert all(s["bypassed"] == 0 for s in stages.values())
    assert stages["order_completed"]["step_conversion_pct"] == 100.0


def test_no_step_conversion_ever_exceeds_one_hundred_percent():
    """The property, over a deliberately awkward mixture of session shapes.

    A rate whose numerator can exceed its denominator is a reporting bug whatever
    produced it, and this is the shape that produces it here.
    """
    events = [
        # Searched and stopped.
        turn("s1"), ev("business", "products_presented", session="s1", count=2, offset=1),
        # Straight to a SKU, then bought it.
        turn("s2"),
        ev("business", "cart_created", session="s2", cart_id="c2", offset=1),
        ev("business", "checkout_requested", session="s2", cart_id="c2", offset=2),
        ev("business", "order_placed", session="s2", cart_id="c2", order_total_usd=50.0, offset=3),
        # Searched, carted, left.
        turn("s3"), ev("business", "products_presented", session="s3", count=2, offset=1),
        ev("business", "cart_created", session="s3", cart_id="c3", offset=2),
    ]
    for stage in kpi.funnel(rolls_for(events)):
        rate = stage["step_conversion_pct"]
        if rate is not None:
            assert rate <= 100.0, f"{stage['key']} reported {rate}%"


def test_every_funnel_stage_is_a_predicate_the_roll_actually_has():
    """The label table and the counting code are separate, and can drift apart."""
    for key, label in kpi.FUNNEL:
        assert label, f"{key} has no label"
        if key != "sessions":
            assert hasattr(kpi.SessionRoll(session_id="x"), key), key


# --------------------------------------------------------------------------------
# Comparison — the optimization loop's arithmetic
# --------------------------------------------------------------------------------

def _report_with(**business):
    """A minimal report skeleton carrying the paths :data:`kpi.COMPARED` reads."""
    return {
        "provenance": {"sessions": business.pop("_sessions", 100),
                       "prompt_variants": ["baseline"], "execution_modes": ["offline"]},
        "business_kpis": business,
        "technical": {},
        "human_feedback": {},
    }


def test_a_metric_that_improves_by_going_down_is_not_celebrated_for_going_up():
    """``improved`` comes from ``higher_is_better``, never from the sign of the delta.

    A report that renders every increase green will one day announce a rise in cart
    abandonment as a success.
    """
    before = _report_with(abandonment_rate_pct=20.0, carts_created=50)
    after = _report_with(abandonment_rate_pct=35.0, carts_created=50)

    row = next(r for r in kpi.compare(before, after)["rows"] if r["path"].endswith("abandonment_rate_pct"))

    assert row["delta"] == 15.0
    assert row["higher_is_better"] is False
    assert row["improved"] is False


def test_a_rate_whose_base_moved_is_not_called_an_improvement_at_all():
    """The bug that would have recommended breaking the availability check.

    Injecting a tool failure into this project's own fixture made cart abandonment
    *improve*, because fewer sessions reached a cart and the metric's base shrank faster
    than its numerator. Nothing about the experience got better. A naive before/after
    table reports that as a win, so ``compare`` refuses to call a direction when the
    denominator moved by more than the tolerance.
    """
    before = _report_with(abandonment_rate_pct=40.0, carts_created=100)
    after = _report_with(abandonment_rate_pct=10.0, carts_created=20)

    result = kpi.compare(before, after)
    row = next(r for r in result["rows"] if r["path"].endswith("abandonment_rate_pct"))

    assert row["denominator_shifted"] is True
    assert row["improved"] is None, "a rate whose base collapsed was called an improvement"
    assert result["not_comparable"] >= 1
    assert row["denominator_before"] == 100
    assert row["denominator_after"] == 20


def test_a_base_that_barely_moved_is_still_comparable():
    """Non-vacuous in the other direction.

    A tolerance set too tight marks everything not-comparable, which is the same as
    having no comparison at all — and reads as caution rather than as a broken test.
    """
    before = _report_with(abandonment_rate_pct=40.0, carts_created=100)
    after = _report_with(abandonment_rate_pct=30.0, carts_created=105)

    row = next(r for r in kpi.compare(before, after)["rows"]
               if r["path"].endswith("abandonment_rate_pct"))

    assert row["denominator_shifted"] is False
    assert row["improved"] is True


def test_an_unchanged_metric_is_neither_improved_nor_regressed():
    before = _report_with(conversion_rate_pct=30.0)
    after = _report_with(conversion_rate_pct=30.0)

    result = kpi.compare(before, after)
    row = next(r for r in result["rows"] if r["path"].endswith("conversion_rate_pct"))

    assert row["improved"] is None
    assert result["unchanged"] >= 1
    assert result["improved"] == 0
    assert result["regressed"] == 0


def test_the_comparison_carries_the_caveat_that_makes_it_readable():
    """The caveat travels with the number or the number is not printed."""
    result = kpi.compare(_report_with(conversion_rate_pct=10.0),
                         _report_with(conversion_rate_pct=20.0))

    assert f"{kpi.DENOMINATOR_TOLERANCE:.0%}" in result["caveat"]
    assert result["same_mode"] is True


def test_comparing_runs_from_different_execution_modes_is_flagged():
    """Offline and live are not the same system, and the table cannot tell on its own."""
    before = _report_with(conversion_rate_pct=10.0)
    after = _report_with(conversion_rate_pct=40.0)
    after["provenance"]["execution_modes"] = ["live"]

    assert kpi.compare(before, after)["same_mode"] is False


@pytest.mark.parametrize("path, label, higher_is_better, unit, denom", kpi.COMPARED)
def test_every_compared_metric_declares_a_direction_and_a_denominator(
    path, label, higher_is_better, unit, denom
):
    """A row with no denominator path cannot be checked for a shifted base.

    ``compare`` skips a row whose value is not numeric, *silently* — so a typo in either
    path removes a metric from the optimization table with no error anywhere. The test
    below resolves both against a real report; this one checks the table is well-formed.
    """
    assert isinstance(higher_is_better, bool), f"{label} has no declared direction"
    assert denom, f"{label} declares no denominator"
    assert path != denom, f"{label} divides by itself"
    assert unit in {"%", "USD", ""}, f"{label} has an unrecognised unit {unit!r}"


# --------------------------------------------------------------------------------
# ROI
# --------------------------------------------------------------------------------

def test_returns_are_deducted_before_margin_is_taken():
    """A shopping ledger that omits returns flatters itself by exactly the return rate.

    It is also the first number a retailer in the room would ask about, so getting it
    wrong costs the whole statement its credibility rather than one line of it.
    """
    kpis = {
        "total_order_value_usd": 1000.0, "carts_created": 0, "orders": 4,
        "total_estimated_model_cost_usd": 0.0,
    }
    out = kpi.roi(kpis)

    rate = float(out["assumptions"]["return_rate_pct"]) / 100.0
    margin = float(out["assumptions"]["margin_pct"]) / 100.0

    assert out["returns_deducted_usd"] == round(1000.0 * rate, 2)
    assert out["net_order_value_usd"] == round(1000.0 - 1000.0 * rate, 2)
    assert out["gross_margin_usd"] == round((1000.0 - 1000.0 * rate) * margin, 2)


def test_an_offline_run_reports_no_return_multiple_and_says_why():
    """Dividing a benefit by zero model spend produces either a crash or a huge number.

    The huge number is worse: it is the most quotable figure in the report and it is an
    artefact of the execution mode, not a result.
    """
    out = kpi.roi({
        "total_order_value_usd": 1000.0, "carts_created": 10, "orders": 4,
        "total_estimated_model_cost_usd": 0.0,
    })

    assert out["return_multiple"] is None
    assert out["return_multiple_note"], "an absent ratio with no explanation is just a gap"
    assert "offline" in out["return_multiple_note"]


def test_a_live_run_reports_a_ratio_and_drops_the_note():
    out = kpi.roi({
        "total_order_value_usd": 1000.0, "carts_created": 10, "orders": 4,
        "total_estimated_model_cost_usd": 2.0,
    })

    assert isinstance(out["return_multiple"], float)
    assert out["return_multiple_note"] is None


def test_handling_time_accrues_on_carts_not_orders():
    """The contact-centre agent would have spent the time whether or not it converted.

    Charging it only to completed orders understates the saving and, worse, makes the
    benefit move with conversion — so an optimization that improved conversion would
    appear to have improved staffing costs too, double-counting one change.
    """
    converted = kpi.roi({"total_order_value_usd": 0.0, "carts_created": 10, "orders": 10,
                         "total_estimated_model_cost_usd": 0.0})
    abandoned = kpi.roi({"total_order_value_usd": 0.0, "carts_created": 10, "orders": 0,
                         "total_estimated_model_cost_usd": 0.0})

    assert converted["handling_cost_avoided_usd"] == abandoned["handling_cost_avoided_usd"]
    assert converted["handling_cost_avoided_usd"] > 0


def test_the_simulated_numbers_say_they_are_simulated():
    """The brief requires it and a screenshot travels further than its caption.

    Every block a reader could crop out of the report carries the flag itself.
    """
    kpis = kpi.business_kpis(rolls_for([turn("s1")]))

    assert kpis["simulated"] is True
    assert kpis["note"]
    assert kpi.roi(kpis)["simulated"] is True
    assert kpi.roi(kpis)["note"]


def test_the_roi_assumptions_are_printed_beside_the_result():
    """A ledger whose inputs are invisible is a number with no argument behind it."""
    out = kpi.roi({"total_order_value_usd": 100.0, "carts_created": 1, "orders": 1,
                   "total_estimated_model_cost_usd": 0.1})

    for key in ("margin_pct", "return_rate_pct", "human_minutes_per_order",
                "human_hourly_usd", "infrastructure_cost"):
        assert key in out["assumptions"], key


# --------------------------------------------------------------------------------
# End to end, against a report built from real traffic
# --------------------------------------------------------------------------------

@pytest.fixture
def live_report(clean_store):
    """A report over a real run: three sessions, one of which buys something.

    Synthetic events test the arithmetic; this tests that the arithmetic is reading the
    events the system actually emits. A renamed business event passes every test above
    and empties the funnel here.
    """
    import asyncio

    from fastapi.testclient import TestClient

    from shopping_concierge import api, feedback, telemetry
    from shopping_concierge.agent import CLIENT_USER_HEADER

    headers = {CLIENT_USER_HEADER: "kpi-user"}
    with TestClient(api.create_app()) as client:
        def say(message: str, session: str) -> dict:
            return client.post(
                "/api/chat", json={"message": message, "session_id": session},
                headers=headers,
            ).json()

        first = say("I need headphones for long flights, budget 300", "k1")
        say("add the Meridian Pulse Plus to my cart", "k1")
        say("check out", "k1")
        say("yes", "k1")
        say("what do you sell", "k2")
        say("laptops under 900", "k3")
        say("add the Halvard Beacon Laptop to my cart", "k3")

        async def rate() -> None:
            telemetry.bind_session("k1", "kpi-user", first["turn_id"])
            await feedback.record(
                metric_name="task_completion", score=1,
                turn_id=first["turn_id"], session_id="k1",
            )

        asyncio.run(rate())

    return kpi.report(events=list(telemetry._recent))


def test_the_funnel_is_populated_by_the_events_the_system_really_emits(live_report):
    stages = {s["key"]: s["sessions"] for s in live_report["funnel"]}

    assert stages["sessions"] == 3
    assert stages["discovered"] == 3
    assert stages["cart_created"] == 2, "one session bought, one left a cart"
    assert stages["order_completed"] == 1


def test_the_abandoned_cart_in_a_real_run_is_the_one_that_was_abandoned(live_report):
    kpis = live_report["business_kpis"]

    assert kpis["abandoned_carts"] == 1
    assert kpis["abandonment_rate_pct"] == 50.0
    assert kpis["conversion_rate_pct"] == 33.3


def test_nothing_was_added_that_the_shopper_was_never_shown(live_report):
    """Should be zero, and is a KPI rather than a log line for a reason.

    A non-zero value means the resolution path put a product in a cart on the model's
    word alone, with no step in which the shopper saw it.
    """
    assert live_report["business_kpis"]["unshown_product_adds"] == 0


@pytest.mark.parametrize("path, label, _hib, _unit, denom", kpi.COMPARED)
def test_every_compared_path_resolves_against_a_real_report(
    path, label, _hib, _unit, denom, live_report
):
    """``compare`` drops a row whose value is not numeric, and says nothing.

    So a metric renamed in ``business_kpis`` or ``technical`` disappears from the
    optimization table silently — the run still produces a before/after, it just stops
    mentioning the thing that changed. Resolved against a report built from real traffic
    so a path can only pass by actually being there.
    """
    value = kpi._dig(live_report, path)
    base = kpi._dig(live_report, denom)

    assert isinstance(value, (int, float)), f"{label}: {path} resolved to {value!r}"
    assert isinstance(base, (int, float)), f"{label}: denominator {denom} resolved to {base!r}"


def test_the_rendered_report_never_prints_a_none(live_report):
    """The last line of defence on the whole ``_pct``/``_pct_str`` rule.

    Whatever is missing upstream, the document a person reads must not contain the word
    ``None`` — it is the one artefact that makes a careful report look careless.
    """
    rendered = kpi.render_markdown(live_report)

    assert "None%" not in rendered
    assert "None" not in rendered
    assert "$None" not in rendered


def test_a_report_names_the_process_that_counted_it(live_report):
    """Which replica answered, in the payload and in the rendered document.

    ``provenance.source`` looks like it already says this and does not: it is the event
    log's path, which is identical inside every container of a deployment that shares
    none of them. Two replicas of one release therefore published different totals
    under byte-identical provenance — measured, one caller, eight reads of an unchanged
    window, five saying five sessions had started and three saying one. Without a token
    that differs, that reads as one instance changing its mind.
    """
    from shopping_concierge import telemetry

    instance = live_report["provenance"]["instance"]
    assert instance == telemetry.instance_id()
    assert instance.startswith("instance-"), instance
    assert "`" + instance + "`" in kpi.render_markdown(live_report), (
        "a report a person reads has to carry it too — the JSON is not what gets pasted "
        "into a comparison"
    )


def test_the_rendered_report_labels_its_simulated_numbers(live_report):
    rendered = kpi.render_markdown(live_report).lower()

    assert "simulated" in rendered


def test_a_comparison_of_a_report_against_itself_shows_no_movement(live_report):
    """Sanity on the whole pipeline: identical inputs cannot produce a direction."""
    result = kpi.compare(live_report, live_report)

    assert result["improved"] == 0
    assert result["regressed"] == 0
    assert result["rows"], "no rows compared — the paths have drifted"
    assert all(r["delta"] == 0 for r in result["rows"])
    assert "None" not in kpi.render_comparison(result)
