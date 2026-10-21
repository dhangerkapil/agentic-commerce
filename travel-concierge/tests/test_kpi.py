"""The funnel arithmetic, tested against hand-built event streams.

Synthetic events rather than a live run, deliberately. A test that drives the agent
and then asserts "conversion is 25%" is really asserting that the *fixture* still has
three bookings in it, and it breaks every time someone edits a scripted conversation.
These build the exact stream each rule needs, so a failure names the rule.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from travel_concierge import kpi, telemetry

T0 = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)


def ev(kind, name, *, session="s1", offset=0, **fields):
    return {
        "ts": (T0 + timedelta(seconds=offset)).isoformat(),
        "kind": kind,
        "name": name,
        "solution": "travel",
        "session_id": session,
        "user_id": "u1",
        "turn_id": f"{session}-t{offset}",
        "prompt_variant": "optimized",
        **fields,
    }


def turn(session, offset=0, *, mode="offline", duration_ms=10.0, failed=False):
    return [
        ev("business", "turn_started", session=session, offset=offset, mode=mode),
        ev("business", "turn_completed", session=session, offset=offset + 1,
           mode=mode, duration_ms=duration_ms, failed=failed),
    ]


def browsed(session):
    """A session that saw offers and stopped."""
    return [
        *turn(session),
        ev("business", "offers_presented", session=session, category="discovery", count=5),
    ]


def planned(session, *, itinerary=None, kinds=("flight", "hotel", "activity")):
    """A session that built an itinerary out of ``kinds``. One itinerary per session.

    The id used to be a single constant shared by every session, for the same reason and
    with the same consequence as the reference in :func:`booked` — two travellers
    independently building the itinerary the ledger stores under one id is not a thing
    that can happen, so a fixture that said so was asserting something false about the
    system. It stopped being harmless when ``sessionise`` began recognising a replay by
    the itinerary it names: three sessions all booking ``it1`` folded into one sale.
    """
    itinerary = itinerary or f"it-{session}"
    events = [
        *turn(session),
        ev("business", "offers_presented", session=session, category="flights", count=4),
        ev("business", "itinerary_created", session=session, itinerary_id=itinerary),
    ]
    for kind in kinds:
        events.append(ev(
            "business", "itinerary_item_added", session=session,
            itinerary_id=itinerary, offer_kind=kind, offer_id=f"{kind}-1", price_usd=100.0,
        ))
    return events


def booked(session, *, total=1000.0, destination="LIS", travellers=2, reference=None,
           itinerary=None):
    """A session that booked. One trip per session unless one is passed in.

    The reference used to be a single constant shared by every session, which was
    harmless while nothing read it and became a bug the moment ``sessionise`` started
    deduplicating on it — two sessions booking the same reference is not a thing that
    can happen, so a fixture that said so was quietly asserting something false.
    Passing ``reference`` explicitly is how the replay tests build the case that *can*.

    ``itinerary`` is the same story and matters more, because the itinerary id — not the
    reference — is what the booking ledger is keyed on and therefore what identifies a
    transaction. A replay has to pass both: the recovering session re-emits the *same*
    trip under the *same* reference, and a fixture that changed either would be
    describing two sales rather than one seen twice.
    """
    reference = reference or f"AC-{session.upper()}01"
    itinerary = itinerary or f"it-{session}"
    return [
        *planned(session, itinerary=itinerary),
        ev("business", "booking_requested", session=session,
           itinerary_id=itinerary, total_usd=total),
        ev("business", "booking_completed", session=session, itinerary_id=itinerary,
           booking_reference=reference, total_usd=total, travellers=travellers,
           destination=destination, item_count=3),
    ]


# --------------------------------------------------------------------------------
# Funnel
# --------------------------------------------------------------------------------

def test_funnel_counts_each_stage_once_per_session():
    events = [*browsed("a"), *planned("b"), *booked("c")]
    stages = {s["key"]: s["sessions"] for s in kpi.funnel(kpi.sessionise(events).values())}

    assert stages["sessions"] == 3
    assert stages["discovered"] == 3
    assert stages["itinerary_created"] == 2
    assert stages["itinerary_complete"] == 2
    assert stages["booking_requested"] == 1
    assert stages["booking_completed"] == 1


def test_the_funnel_nests_today_and_reports_no_bypasses():
    """The property the step-conversion column depends on, checked rather than assumed.

    Every path through this planner searches before it builds, so each stage really is a
    subset of the one above it. That is what makes "of the sessions that got here, how
    many went on" a true sentence — and it is a property of the *planner*, not of this
    module, so it is the kind of thing a new feature can quietly end.
    """
    events = [*browsed("a"), *planned("b"), *booked("c")]
    stages = kpi.funnel(kpi.sessionise(events).values())

    assert all(s["bypassed"] == 0 for s in stages), (
        "a session reached a stage without the one above it — see funnel()'s docstring"
    )
    counts = [s["sessions"] for s in stages]
    assert counts == sorted(counts, reverse=True), counts


def test_a_stage_entered_from_outside_reports_no_step_conversion():
    """The guard, exercised on a session shape the planner cannot currently produce.

    A shortcut that books a known offer id without searching would create exactly this:
    an itinerary from a session that never reached discovery. Two planners and one such
    session is three itineraries from two discoveries, and an unguarded table prints
    150% — a number that looks like a bug in the funnel and is really a bug in its
    premise.
    """
    events = [
        *planned("a"), *planned("b"),
        # No ``offers_presented``: straight to an itinerary.
        *turn("c"),
        ev("business", "itinerary_created", session="c", itinerary_id="it-c"),
    ]
    stages = {s["key"]: s for s in kpi.funnel(kpi.sessionise(events).values())}

    assert stages["discovered"]["sessions"] == 2
    assert stages["itinerary_created"]["sessions"] == 3
    assert stages["itinerary_created"]["bypassed"] == 1
    assert stages["itinerary_created"]["step_conversion_pct"] is None

    # And no rate anywhere in the table exceeds its own meaning.
    for stage in stages.values():
        rate = stage["step_conversion_pct"]
        assert rate is None or rate <= 100.0, f"{stage['key']} reported {rate}%"


def test_a_session_with_no_session_id_is_dropped_not_bucketed():
    """Direct tool calls and Playground requests have no session. They must not merge.

    Bucketing them under "" would make one enormous shared session and every
    per-session rate in the report would be wrong in an invisible way.
    """
    stray = ev("business", "booking_completed", session="", total_usd=999.0)
    rolls = kpi.sessionise([*booked("c"), stray])
    assert set(rolls) == {"c"}


def test_itinerary_created_but_empty_still_counts_as_created():
    """Otherwise the created→complete drop-off — the one worth seeing — vanishes."""
    events = [
        *turn("a"),
        ev("business", "itinerary_created", session="a", itinerary_id="it9"),
    ]
    roll = kpi.sessionise(events)["a"]
    assert roll.itinerary_created
    assert not roll.itinerary_complete


@pytest.mark.parametrize(
    "kinds, complete",
    [
        (("flight", "hotel", "activity"), True),
        (("flight", "activity"), True),      # rail-less city break, no hotel booked
        (("hotel", "activity"), True),       # drove there
        (("flight", "hotel"), False),        # nothing to do
        (("activity",), False),              # no way there and nowhere to stay
        ((), False),
    ],
)
def test_itinerary_completeness_needs_a_core_component_and_an_activity(kinds, complete):
    roll = kpi.sessionise(planned("a", kinds=kinds))["a"]
    assert roll.itinerary_complete is complete


def test_abandonment_excludes_sessions_that_never_built_anything():
    """A one-question session was satisfied, not abandoned.

    Counting it inflates abandonment with successful short conversations and points
    the optimization work at a problem that is not there.
    """
    rolls = kpi.sessionise([*browsed("a"), *planned("b"), *booked("c")])
    assert rolls["a"].abandoned is False     # browsed and left
    assert rolls["b"].abandoned is True      # built a trip, did not book
    assert rolls["c"].abandoned is False     # booked

    kpis = kpi.business_kpis(list(rolls.values()))
    assert kpis["abandoned_sessions"] == 1
    assert kpis["abandonment_rate_pct"] == 50.0      # 1 of 2 completed itineraries
    assert kpis["abandonment_denominator"] == "sessions that completed an itinerary"


# --------------------------------------------------------------------------------
# Business KPIs
# --------------------------------------------------------------------------------

def test_business_kpis_denominators():
    events = [*browsed("a"), *planned("b"), *booked("c", total=2000.0)]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))

    assert kpis["sessions"] == 3
    assert kpis["conversion_rate_pct"] == 33.3                 # 1 of 3 sessions
    assert kpis["booking_completion_rate_pct"] == 100.0        # 1 of 1 requested
    assert kpis["itinerary_completion_rate_pct"] == 66.7       # 2 of 3 sessions
    assert kpis["total_booked_value_usd"] == 2000.0
    assert kpis["average_trip_value_usd"] == 2000.0
    assert kpis["simulated"] is True


def test_a_session_that_books_twice_is_two_bookings_and_two_trip_values():
    """The funnel counts conversations; the value metrics count transactions.

    Every other fixture in this file books exactly once per session, which makes the
    two units indistinguishable — and that is how ``average_trip_value_usd`` came to be
    derived from a session *total*. A session that books a second itinerary then
    reported one booking at twice the price, which is what the drawer showed: a $3,975
    "average trip value" in a window whose only trips were $1,987 each.

    The double-spend guard does not prevent this. It refuses a repeat confirmation of
    the *same* itinerary; building a second one and booking that is a legitimate thing
    for a traveller to do.
    """
    events = [
        *booked("c", total=1200.0),
        ev("business", "itinerary_created", session="c", itinerary_id="it2"),
        ev("business", "booking_requested", session="c", itinerary_id="it2", total_usd=800.0),
        ev("business", "booking_completed", session="c", itinerary_id="it2",
           booking_reference="AC-TEST02", total_usd=800.0, travellers=2,
           destination="BCN", item_count=3),
    ]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))

    assert kpis["bookings"] == 2
    assert kpis["booked_sessions"] == 1
    assert kpis["total_booked_value_usd"] == 2000.0
    assert kpis["average_trip_value_usd"] == 1000.0      # not 2000.0
    assert kpis["median_trip_value_usd"] == 1000.0

    # The funnel keeps its session unit — one conversation converted, not two.
    assert kpis["sessions"] == 1
    assert kpis["conversion_rate_pct"] == 100.0


def test_one_reference_twice_is_one_booking_however_far_apart_the_copies_are():
    """The other half of a fix that lives in two modules, tested where the fold is.

    ``confirm_booking`` re-emits ``booking_completed`` when it recovers a transaction
    whose response was lost, because the alternative — a sale the report never counted —
    cannot be repaired afterwards from an append-only log. That choice is only safe if
    the duplicate is recognisable here, and the reference is what makes it so.

    Two copies in different sessions, because that is what the retry actually produces:
    the second request is a new conversation. A dedupe scoped to one session would fold
    both and report two trips sold for a reference that exists once.

    Both copies name the same itinerary as well as the same reference, which is what a
    recovery actually re-emits — the ledger is keyed on the trip, so a replay that named
    a different one would not be a replay.
    """
    events = [
        *booked("a", total=1500.0, reference="AC-SAME01", itinerary="it-same"),
        *booked("b", total=1500.0, reference="AC-SAME01", itinerary="it-same"),
    ]
    rolls = kpi.sessionise(events)
    kpis = kpi.business_kpis(list(rolls.values()))

    assert kpis["bookings"] == 1
    assert kpis["total_booked_value_usd"] == 1500.0
    assert kpis["average_trip_value_usd"] == 1500.0

    # First copy wins, so the sale stays with the session that actually made it —
    # the stream is chronological, and attributing it to the retry would move revenue
    # onto whichever conversation happened to notice the loss.
    assert rolls["a"].booking_completed is True
    assert rolls["b"].booking_completed is False
    assert kpis["booked_sessions"] == 1


def test_two_references_in_one_session_are_still_two_bookings():
    """The control for the test above: the dedupe keys on a transaction, not a session.

    Without this, a dedupe that simply counted ``booking_completed`` once per session —
    or once per report — would pass the test above and silently delete the legitimate
    second booking that ``test_a_session_that_books_twice…`` exists to protect.
    """
    events = [
        *booked("c", total=1200.0, reference="AC-ONE"),
        ev("business", "booking_requested", session="c", itinerary_id="it2", total_usd=800.0),
        ev("business", "booking_completed", session="c", itinerary_id="it2",
           booking_reference="AC-TWO", total_usd=800.0, travellers=2,
           destination="BCN", item_count=3),
    ]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))

    assert kpis["bookings"] == 2
    assert kpis["total_booked_value_usd"] == 2000.0


def test_a_transaction_event_with_no_reference_is_still_identified_by_its_trip():
    """A missing field narrows the identity; it does not remove the record.

    The reference is part of the key, not a fallback for the itinerary — two commits at
    the same itinerary are two transactions, which is what
    ``test_a_trip_rebooked_after_a_reversal_is_counted`` in the consent-gate suite exists
    to hold. What this one fixes is the other half of that rule: an event that carries no
    reference contributes an empty string rather than dropping out of the fold entirely.

    ``confirm_booking`` always sends both fields, but a stored event written before the
    reference existed — or a guardrail emitted from a turn that never got one back —
    carries only the itinerary. Such an event is still identified, by the owner and the
    trip with an empty third field, so it is counted once and a replay of it turning up
    in a later conversation is still recognised as the same trip.
    """
    events = [
        *planned("c", itinerary="it-c"),
        ev("business", "booking_requested", session="c", itinerary_id="it-c", total_usd=900.0),
        ev("business", "booking_completed", session="c", itinerary_id="it-c",
           total_usd=900.0, travellers=2, destination="LIS", item_count=3),
        # The replay, in a later conversation, carrying the same trip and no reference.
        ev("business", "booking_completed", session="d", itinerary_id="it-c",
           total_usd=900.0, travellers=2, destination="LIS", item_count=3),
    ]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))

    assert kpis["bookings"] == 1
    assert kpis["total_booked_value_usd"] == 900.0


def test_a_transaction_event_with_no_identity_at_all_is_never_silently_dropped():
    """Deduplication must not become a filter for events that predate both fields.

    An event carrying neither an itinerary id nor a reference cannot be matched against
    anything, and the two available answers are "count it" and "drop it". Dropping is
    the one that loses money it cannot get back, so the identity-less event is always
    folded — the risk is a double count in a case nothing in this codebase produces,
    against a guaranteed undercount in one it used to.

    Two of them, so the assertion distinguishes "folded because unmatchable" from
    "folded once and the second thrown away": both are counted.
    """
    events = [
        *planned("c", itinerary="it-c"),
        ev("business", "booking_requested", session="c", itinerary_id="it-c", total_usd=900.0),
        ev("business", "booking_completed", session="c",
           total_usd=900.0, travellers=2, destination="LIS", item_count=3),
        ev("business", "booking_completed", session="c",
           total_usd=900.0, travellers=2, destination="LIS", item_count=3),
    ]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))

    assert kpis["bookings"] == 2
    assert kpis["total_booked_value_usd"] == 1800.0


def test_cost_per_outcome_uses_model_events_not_guesses():
    events = [
        *booked("c", total=500.0),
        ev("model", "agent", session="c", prompt_tokens=1000,
           completion_tokens=200, cost_usd_estimated=0.0325, duration_ms=800),
        ev("model", "agent", session="c", prompt_tokens=1500,
           completion_tokens=300, cost_usd_estimated=0.0488, duration_ms=900),
    ]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))

    assert kpis["total_estimated_model_cost_usd"] == pytest.approx(0.0813)
    assert kpis["cost_per_booking_usd"] == pytest.approx(0.0813)
    assert kpis["cost_per_session_usd"] == pytest.approx(0.0813)


def test_unknown_business_events_are_ignored_not_guessed_at():
    """A new event name must be added to the closed list deliberately.

    Silently folding it in would change published numbers as a side effect of
    someone adding telemetry.
    """
    events = [
        *booked("c"),
        ev("business", "some_future_event", session="c", total_usd=99_999.0),
    ]
    kpis = kpi.business_kpis(list(kpi.sessionise(events).values()))
    assert kpis["total_booked_value_usd"] == 1000.0


# --------------------------------------------------------------------------------
# Technical series
# --------------------------------------------------------------------------------

def test_latency_is_split_by_execution_mode():
    """Offline turns must never be averaged with live ones.

    A 10 ms scripted turn beside a 6 s model turn produces a p50 that describes
    neither, and makes a change of execution mode look like a performance win.
    """
    events = [
        *turn("a", mode="offline", duration_ms=10.0),
        *turn("b", mode="live", duration_ms=6000.0),
    ]
    rolls = kpi.sessionise(events)
    tech = kpi.technical(events, list(rolls.values()))

    assert set(tech["latency_ms_by_mode"]) == {"offline", "live"}
    assert tech["latency_ms_by_mode"]["offline"]["p50"] == 10.0
    assert tech["latency_ms_by_mode"]["live"]["p50"] == 6000.0


def test_tool_success_rate_and_error_breakdown():
    events = [
        *turn("a"),
        ev("tool", "search_flights", session="a", status="ok",
           capability="flights", duration_ms=12.0),
        ev("tool", "search_flights", session="a", status="error",
           capability="flights", duration_ms=8.0, error_code="route_not_served"),
        ev("tool", "search_hotels", session="a", status="ok",
           capability="hotels", duration_ms=20.0),
    ]
    tech = kpi.technical(events, list(kpi.sessionise(events).values()))

    assert tech["tool_calls"] == 3
    assert tech["tool_success_rate_pct"] == 66.7
    assert tech["per_tool"]["search_flights"]["success_rate_pct"] == 50.0
    assert tech["per_tool"]["search_flights"]["errors"] == {"route_not_served": 1}


def test_percentiles_return_observed_values_not_interpolations():
    """A p95 that nobody experienced is a p95 nobody can act on."""
    values = [1.0, 2.0, 3.0, 100.0]
    assert kpi._percentile(values, 50) in values
    assert kpi._percentile(values, 95) in values
    assert kpi._percentile(values, 100) == 100.0
    assert kpi._percentile([], 95) == 0.0


# --------------------------------------------------------------------------------
# ROI
# --------------------------------------------------------------------------------

def test_roi_is_labelled_simulated_and_echoes_its_assumptions():
    kpis = kpi.business_kpis(list(kpi.sessionise(booked("c", total=5000.0)).values()))
    ledger = kpi.roi(kpis)

    assert ledger["simulated"] is True
    assert ledger["assumptions"]["take_rate_pct"] > 0
    assert ledger["commission_usd"] == pytest.approx(5000.0 * ledger["assumptions"]["take_rate_pct"] / 100)


def test_roi_refuses_a_return_multiple_when_there_was_no_model_spend():
    """An offline run has zero cost. A ratio there is a divide-by-zero dressed up as
    an infinite return, and it would be the most quotable number in the report."""
    kpis = kpi.business_kpis(list(kpi.sessionise(booked("c")).values()))
    assert kpis["total_estimated_model_cost_usd"] == 0.0

    ledger = kpi.roi(kpis)
    assert ledger["return_multiple"] is None
    assert "offline" in ledger["return_multiple_note"]


# --------------------------------------------------------------------------------
# Comparison — the optimization loop's arithmetic
# --------------------------------------------------------------------------------

def _report(events):
    return kpi.report(events=events)


def test_compare_calls_direction_from_the_metric_not_the_sign():
    """Half these metrics improve by going down. A table that renders every increase
    green would one day celebrate a rise in abandonment."""
    before = _report([*booked("a"), *booked("b"), *planned("c"), *planned("d")])
    after = _report([*booked("a"), *booked("b"), *booked("c"), *planned("d")])

    rows = {r["metric"]: r for r in kpi.compare(before, after)["rows"]}
    assert rows["Conversion"]["improved"] is True        # 50% -> 75%, up is good
    assert rows["Conversion"]["delta"] > 0


def test_compare_refuses_to_judge_a_rate_whose_denominator_moved():
    """The trap this project actually walked into.

    Breaking hotel search made *abandonment* fall, because fewer sessions reached a
    complete itinerary and the base shrank faster than the numerator. Reported as an
    improvement, it recommends breaking hotel search.
    """
    before = _report([*booked("a"), *planned("b"), *planned("c"), *planned("d")])
    # Half the sessions no longer complete an itinerary at all.
    after = _report([
        *booked("a"),
        *planned("b", kinds=("flight", "hotel")),
        *planned("c", kinds=("flight", "hotel")),
        *planned("d"),
    ])

    result = kpi.compare(before, after)
    row = next(r for r in result["rows"] if r["metric"] == "Abandonment")

    assert row["denominator"] == "completed_itineraries"
    assert row["denominator_before"] == 4
    assert row["denominator_after"] == 2
    assert row["denominator_shifted"] is True
    assert row["improved"] is None, "a rate whose base moved must not be called"
    assert result["not_comparable"] >= 1


def test_compare_flags_a_mode_mismatch():
    before = _report([*turn("a", mode="offline"), *browsed("a")])
    after = _report([*turn("b", mode="live"), *browsed("b")])
    assert kpi.compare(before, after)["same_mode"] is False


# --------------------------------------------------------------------------------
# Report and rendering
# --------------------------------------------------------------------------------

def test_report_records_its_own_provenance():
    events = [*browsed("a"), *booked("b")]
    data = _report(events)

    prov = data["provenance"]
    assert prov["events"] == len(events)
    assert prov["sessions"] == 2
    assert prov["source"] == "in-memory"
    assert prov["execution_modes"] == ["offline"]
    assert prov["window_start"] and prov["window_end"]
    assert data["simulated"] is True
    # Which process counted. `source` does not answer this on the deployment that
    # matters: every replica reports the same path, because the path is identical
    # inside each container and none of them share it.
    assert prov["instance"] == telemetry.instance_id()
    assert "`" + prov["instance"] + "`" in kpi.render_markdown(data)


def test_rendered_report_says_simulated_before_it_says_a_number():
    """The label has to be above the fold. A caveat under the chart is a caveat
    nobody reads."""
    markdown = kpi.render_markdown(_report(booked("c", total=1234.0)))
    headline = markdown.split("## Funnel")[0]

    assert "**Simulated.**" in headline
    # …and again on the heading of every table that carries a currency figure, so a
    # screenshot of one section still says it.
    assert "## Business KPIs (simulated)" in markdown
    assert "## ROI (simulated)" in markdown
    assert "$1,234.00" in markdown


def test_rendered_report_warns_when_a_window_mixes_modes():
    events = [*turn("a", mode="offline"), *turn("b", mode="live")]
    markdown = kpi.render_markdown(_report(events))
    assert "mixes live and offline turns" in markdown


def test_rates_smaller_than_a_cent_are_not_rendered_as_zero():
    """Two-decimal formatting turns the whole cost side of the ledger into $0.00."""
    assert kpi._rate(0.00125) == "$0.00125"
    assert kpi._rate(0.0) == "$0.00"
    assert kpi._rate(12.5) == "$12.50"


def test_empty_log_reports_zero_sessions_rather_than_exploding():
    data = _report([])
    assert data["provenance"]["sessions"] == 0
    assert kpi.render_markdown(data)      # must still render


def test_rates_with_no_base_are_undefined_rather_than_zero():
    """0/0 is not 0%, and rendering it as 0% flatters the report.

    "Abandonment 0.0% of completed itineraries" reads as *nobody walked away* when
    in truth no itinerary was completed. The absence of data has to look like an
    absence, in the payload and in the rendered table, or the good-looking number
    is the one nobody questions.
    """
    kpis = _report([])["business_kpis"]
    assert kpis["conversion_rate_pct"] is None
    assert kpis["abandonment_rate_pct"] is None
    assert kpis["booking_completion_rate_pct"] is None

    assert kpi._pct(0, 0) is None
    assert kpi._pct(0, 4) == 0.0          # a real zero still reports as one
    assert kpi._pct_str(None) == "—"
    assert kpi._pct_str(0.0) == "0.0%"

    # The em dash has to reach the table: an unguarded f-string renders "None%".
    assert "None%" not in kpi.render_markdown(_report([]))


def test_load_events_filters_by_solution_and_time(tmp_path):
    """A log that somehow held two solutions must not blend them into one report."""
    import json

    path = tmp_path / "travel-events.jsonl"
    rows = [
        ev("business", "turn_completed", session="a", offset=0, mode="offline"),
        {**ev("business", "turn_completed", session="b", offset=10), "solution": "shopping"},
        ev("business", "turn_completed", session="c", offset=3600, mode="offline"),
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    assert len(kpi.load_events(path)) == 2
    assert len(kpi.load_events(path, since=T0 + timedelta(minutes=30))) == 1
