"""Telemetry, including the parts that only exist when an exporter is attached.

The rest of the suite runs with no connection string, which is correct for unit tests
and is also a blind spot: the span processor, the sampler and the resource attributes
are only wired up when Application Insights is configured, so none of them is
exercised by a normal run. These tests attach a real SDK tracer provider with an
in-memory exporter and drive that path deliberately.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travel_concierge import telemetry


@pytest.fixture
def exported():
    """A real provider with our processor installed alongside an exporter.

    The second processor is the point. ``MultiSpanProcessor`` is only used when a
    provider has more than one, and it is ``MultiSpanProcessor`` that calls the
    private hooks a duck-typed processor does not have.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(telemetry.SolutionSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider, exporter
    provider.shutdown()


def test_a_span_can_end_with_our_processor_installed(exported):
    """The regression guard for a 500 on every request.

    ``MultiSpanProcessor._on_ending`` calls ``sp._on_ending(span)`` on each child
    processor. A processor that implements only the four public methods raises
    ``AttributeError`` from inside ``span.end()`` — so every request that opens a span
    returns 500, and it only happens once an exporter exists, which is never in a unit
    test and always in production.
    """
    provider, exporter = exported
    tracer = provider.get_tracer("test")

    with tracer.start_as_current_span("travel.stage.planning"):
        pass

    assert [s.name for s in exporter.get_finished_spans()] == ["travel.stage.planning"]


def test_solution_identity_lands_on_spans_this_code_did_not_create(exported):
    """Telemetry isolation dimension 2, asserted on a span opened by "someone else"."""
    provider, exporter = exported
    telemetry.bind_session("s-otel", "traveller-a", "t-otel")

    # Not a telemetry.stage() span — a bare SDK span, standing in for one created
    # inside the agent framework or an Azure SDK.
    provider.get_tracer("agent_framework").start_span("chat").end()

    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["ac.solution"] == "travel"
    assert attrs["gen_ai.agent.name"] == "travel-concierge-agent"
    assert attrs["ac.session_id"] == "s-otel"
    assert attrs["ac.turn_id"] == "t-otel"


def test_existing_attributes_are_not_overwritten(exported):
    """A framework span that already names its agent knows better than we do."""
    provider, exporter = exported
    span = provider.get_tracer("agent_framework").start_span(
        "chat", attributes={"gen_ai.agent.name": "something-specific"},
    )
    span.end()

    assert exported[1].get_finished_spans()[0].attributes["gen_ai.agent.name"] == "something-specific"


def test_flush_reports_success_through_a_real_provider(exported):
    provider, _ = exported
    from opentelemetry import trace as otel

    token = otel._TRACER_PROVIDER
    otel._TRACER_PROVIDER = provider
    try:
        assert telemetry.flush(timeout_ms=2000) is True
    finally:
        otel._TRACER_PROVIDER = token


def test_flush_is_a_no_op_without_a_provider():
    """SIGTERM arrives whether or not tracing was ever configured."""
    assert telemetry.flush(timeout_ms=100) in (True, False)


# --------------------------------------------------------------------------------
# Honesty of the record
# --------------------------------------------------------------------------------

def test_an_offline_run_does_not_stamp_a_model_name_on_its_events():
    """"gpt-5.4" beside work a rule-based planner did is the same untruth as reporting
    an offline latency as a quality result — and it survives into the event log the
    KPI and evaluation reports read.
    """
    telemetry.set_execution_mode("offline")
    telemetry.bind_session("s-mode", "traveller-a", "t-mode")
    telemetry.business_event("turn_started", mode="offline")

    record = telemetry.turn_events("t-mode")[0]
    assert record["model"] == "rule-based"
    assert record["execution_mode"] == "offline"


def test_a_live_run_stamps_the_configured_deployment():
    from travel_concierge.config import settings

    telemetry.set_execution_mode("live")
    telemetry.bind_session("s-mode", "traveller-a", "t-live")
    telemetry.business_event("turn_started", mode="live")

    assert telemetry.turn_events("t-live")[0]["model"] == settings().model


def test_a_model_event_names_the_deployment_it_actually_called():
    """The one kind of event where the model name is a fact rather than a setting."""
    telemetry.set_execution_mode("live")
    telemetry.bind_session("s-mode", "traveller-a", "t-call")
    telemetry.record_model_call(
        model="gpt-4.1-mini", prompt_tokens=10, completion_tokens=5,
        duration_ms=12.0, purpose="judge",
    )

    record = telemetry.turn_events("t-call", kinds=("model",))[0]
    assert record["model"] == "gpt-4.1-mini"


def test_an_old_rating_cannot_vouch_for_the_turn_it_names():
    """What counts as proof that this process served a turn to somebody.

    ``owns_turn`` answers that by looking for a record carrying both ids. Every kind of
    record except one is emitted by this process *while it is running the turn*, so the
    pair is proof. A ``feedback`` row is not: it records that somebody asked for a rating
    to be written, and before the endpoint checked ownership it would write one against
    any id supplied. Those rows are still in the log and cannot be withdrawn — so
    admitting them as evidence would let a rating filed under the old behaviour vouch for
    one filed under the new, which is the single way the durable tier could be turned
    back into the hole it was added to close.
    """
    telemetry.bind_session("s-owner", "owner-1", "t-served")
    telemetry.business_event("turn_completed", mode="offline")

    # What the pre-fix endpoint left behind: a stranger's rating, naming that turn.
    telemetry.bind_session("s-stranger", "stranger-2", "t-served")
    telemetry.human_evaluation(
        metric="task_completion", score=0.0, scale="boolean", actor="human",
        conversation_id="s-stranger",
    )

    assert telemetry.owns_turn("t-served", owner="owner-1") is True
    assert telemetry.owns_turn("t-served", owner="stranger-2") is False

    telemetry._recent.clear()  # and the same two answers from the durable tier alone
    assert telemetry.owns_turn("t-served", owner="owner-1") is True, (
        "a restart must not cost the owner their own turn"
    )
    assert telemetry.owns_turn("t-served", owner="stranger-2") is False, (
        "an old annotation was accepted as proof of ownership"
    )


def test_a_sanitation_event_from_the_annotation_path_vouches_for_nobody():
    """The half a rule written about ratings did not reach.

    ``feedback_sanitised`` fires while a *comment* is being cleaned, and it is
    ``kind == "guardrail"`` — so excluding ``kind == "feedback"`` left it admissible.
    Under the request path that wrote these rows the ambient context was still the turn
    the rater had named, which makes such a row indistinguishable from one the turn
    itself produced. One rating attempt therefore manufactured the ownership evidence
    for the next, and those rows are in the durable log and cannot be withdrawn.
    """
    telemetry.bind_session("s-owner", "owner-1", "t-served")
    telemetry.business_event("turn_completed", mode="offline")

    # What a rating attempt leaves behind on its way past: the stranger is bound, the
    # comment trips a pattern, the sanitation event carries their id and the turn they
    # named. No rating of any kind is written here.
    telemetry.bind_session("s-stranger", "stranger-2", "t-served")
    telemetry.guardrail_event(
        "feedback_sanitised", action="neutralised", detail="instruction_override",
    )

    assert telemetry.owns_turn("t-served", owner="stranger-2") is False
    telemetry._recent.clear()
    assert telemetry.owns_turn("t-served", owner="stranger-2") is False, (
        "a sanitation event written while a rating was cleaned proved ownership"
    )
    assert telemetry.owns_turn("t-served", owner="owner-1") is True, (
        "the owner of the turn lost it"
    )


def test_a_guardrail_a_turn_actually_fired_is_still_evidence():
    """The exclusion is about provenance, not about guardrails.

    Every other control fires *inside* a turn this process is running, so its pair was
    observed rather than supplied. Excluding guardrails wholesale would cost a turn
    whose only surviving record is the control that stopped it — and a refused
    checkout is precisely the turn somebody wants to rate.
    """
    telemetry.bind_session("s-owner", "owner-1", "t-guarded")
    telemetry.guardrail_event(
        "injection_detected", action="neutralised", detail="instruction_override",
    )

    assert telemetry.owns_turn("t-guarded", owner="owner-1") is True
    telemetry._recent.clear()
    assert telemetry.owns_turn("t-guarded", owner="owner-1") is True


def test_a_record_that_declares_itself_not_evidence_is_taken_at_its_word():
    """The forward half, so the next annotation-side event needs no name list.

    ``ANNOTATION_SIDE_GUARDRAILS`` exists because the rows it catches are already
    written and offer nothing else to match on. Anything emitted from now on says so
    itself, which is the part that does not depend on this module having been told.
    """
    assert telemetry.is_ownership_evidence(
        {"kind": "business", "turn_id": "t", "user_id": "u"}) is True

    telemetry.bind_session("s-owner", "owner-1", "t-stamped")
    telemetry.business_event(
        "turn_completed", mode="offline", ownership_evidence=False)

    assert telemetry.owns_turn("t-stamped", owner="owner-1") is False
    telemetry._recent.clear()
    assert telemetry.owns_turn("t-stamped", owner="owner-1") is False, (
        "a record that disclaimed being evidence was read as evidence from the log"
    )


# ---------------------------------------------------------------------------------
# A connection string that is accepted everywhere and exports nothing
#
# Both Container Apps ran their whole life with a key-only connection string and sent
# no telemetry at all. Nothing failed anywhere a person would look: provisioning
# succeeded, deployment succeeded, ``configure_azure_monitor`` accepted the value, and
# the only trace was a ``Refusing cross-origin redirect`` line repeated a few hundred
# times from inside the SDK -- naming neither the variable nor the missing field.
#
# The first block below is the guard. The block after it is the guard's *premise*: it
# pins the two SDK behaviours the reasoning rests on, so a future version that stops
# defaulting to the legacy endpoint fails a test here rather than leaving a docstring
# confidently describing a bug that no longer exists.
# ---------------------------------------------------------------------------------

#: The exact shape that was deployed. The key is zeros; nothing here is a real value.
KEY_ONLY = "InstrumentationKey=00000000-0000-0000-0000-000000000000"
COMPLETE = (
    KEY_ONLY
    + ";IngestionEndpoint=https://eastus2-3.in.applicationinsights.azure.com/"
    + ";LiveEndpoint=https://eastus2.livediagnostics.monitor.azure.com/"
    + ";ApplicationId=00000000-0000-0000-0000-000000000000"
)
#: The documented alternative: name the cloud and let the SDK assemble the address.
SUFFIX_ONLY = KEY_ONLY + ";EndpointSuffix=applicationinsights.azure.com"
SUFFIX_AND_LOCATION = (
    KEY_ONLY + ";Location=eastus2;EndpointSuffix=applicationinsights.azure.com"
)
#: A region with nothing to attach it to. Looks specific; falls back anyway.
LOCATION_ONLY = KEY_ONLY + ";Location=eastus2"


def test_a_key_only_connection_string_is_diagnosed():
    problem = telemetry.connection_string_problem(KEY_ONLY)
    assert problem is not None
    assert "IngestionEndpoint" in problem, (
        "the message has to name the missing field: the whole failure mode is that "
        "the SDK's own error names nothing actionable"
    )


def test_a_complete_connection_string_is_not_diagnosed():
    """The guard must stay silent on exactly the value it tells operators to supply."""
    assert telemetry.connection_string_problem(COMPLETE) is None


def test_an_absent_connection_string_is_not_this_guards_business():
    """``configure`` already warns about that case, and says something different."""
    assert telemetry.connection_string_problem("") is None
    assert telemetry.connection_string_problem(None) is None


def test_the_field_test_is_neither_positional_nor_case_sensitive():
    """A connection string is an unordered bag of ``Key=Value``.

    Portals, CLIs and scripts emit the fields in whichever order they like, and a
    guard that silently depended on one of them would fail closed on a good value --
    which is a worse outcome than the bug it is here to catch.
    """
    reordered = ";".join(reversed(COMPLETE.split(";")))
    assert telemetry.connection_string_problem(reordered) is None
    assert telemetry.connection_string_problem(COMPLETE.lower()) is None


def test_an_endpoint_suffix_is_a_supported_way_to_say_where():
    """These export perfectly well, and the guard used to warn about them anyway.

    ``EndpointSuffix`` is the documented way to point an SDK at a particular cloud,
    and the SDK assembles ``dc.<suffix>`` from it — or ``<location>.dc.<suffix>`` when
    a ``Location`` is there too. Warning here told an operator holding a working value
    to go and change it, which is worse than silence: it is how a guard teaches the
    people it is for to ignore the one message that matters.
    """
    assert telemetry.connection_string_problem(SUFFIX_ONLY) is None
    assert telemetry.connection_string_problem(SUFFIX_AND_LOCATION) is None


def test_a_location_without_a_suffix_is_still_diagnosed():
    """The control for the test above, and why the predicate names fields one by one.

    ``Location`` is the field that *looks* like it says where telemetry goes. The SDK
    attaches it to a suffix, there is no suffix here, so this value falls back exactly
    as the key-only one does. A guard loosened by counting fields, or by accepting
    anything alongside the key, would have cleared it.
    """
    problem = telemetry.connection_string_problem(LOCATION_ONLY)
    assert problem is not None
    assert "EndpointSuffix" in problem, (
        "the message has to name the field that would have fixed it"
    )


def test_the_sdk_defaults_a_key_only_string_to_the_legacy_endpoint(monkeypatch):
    """Premise one: the fallback the guard's message describes is really what happens."""
    from azure.monitor.opentelemetry.exporter._connection_string_parser import (
        ConnectionStringParser,
    )

    # The parser merges the environment variable with the argument, and the suite sets
    # that variable to the empty string, which the parser rejects outright rather than
    # ignoring. Unsetting it is what isolates this test to the value being passed in.
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)

    assert ConnectionStringParser(KEY_ONLY).endpoint == (
        "https://dc.services.visualstudio.com"
    )
    assert ConnectionStringParser(COMPLETE).endpoint.startswith(
        "https://eastus2-3.in.applicationinsights.azure.com"
    )


def test_the_legacy_endpoint_cannot_redirect_to_a_regional_one():
    """Premise two: the redirect really is refused, by the SDK's own rule.

    ``_is_same_registered_domain`` allows a redirect only when both hosts end with the
    *same* entry of the allow-list. Each of these hosts matches an entry -- which is
    why a key-only value looks plausible all the way to the wire -- and they never
    match the same one.
    """
    from azure.monitor.opentelemetry.exporter.export._base import (
        _ALLOWED_REDIRECT_DOMAIN_SUFFIXES as allowed,
    )

    legacy = "dc.services.visualstudio.com"
    regional = "eastus2-3.in.applicationinsights.azure.com"

    legacy_match = {s for s in allowed if legacy.endswith(s)}
    regional_match = {s for s in allowed if regional.endswith(s)}

    assert legacy_match, "legacy host matches no allowed suffix — premise changed"
    assert regional_match, "regional host matches no allowed suffix — premise changed"
    assert not (legacy_match & regional_match), (
        "the SDK would now accept this redirect, so a key-only connection string may "
        "no longer be silently unexportable — re-check connection_string_problem"
    )


def test_the_sdk_builds_an_allow_listed_endpoint_from_a_suffix(monkeypatch):
    """Premise three: the values the guard now clears really do reach somewhere.

    Two claims, because clearing them rests on both — the derived host is not the
    legacy one, *and* it sits under an allow-listed suffix, so the redirect refusal
    that strands a key-only string cannot strand these either. The last assertion is
    the other half: ``Location`` alone genuinely does fall back, which is why it is not
    in the predicate however much it looks like it belongs there.
    """
    from azure.monitor.opentelemetry.exporter._connection_string_parser import (
        ConnectionStringParser,
    )
    from azure.monitor.opentelemetry.exporter.export._base import (
        _ALLOWED_REDIRECT_DOMAIN_SUFFIXES as allowed,
    )

    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    legacy = "https://dc.services.visualstudio.com"

    for value in (SUFFIX_ONLY, SUFFIX_AND_LOCATION):
        endpoint = ConnectionStringParser(value).endpoint
        assert endpoint != legacy, (
            "the SDK stopped deriving an endpoint from EndpointSuffix, so the guard "
            "now stays quiet about values that cannot export"
        )
        host = endpoint.split("://", 1)[-1].split("/", 1)[0]
        assert any(host.endswith(s) for s in allowed), (
            f"{host} matches no allowed suffix, so its redirects would be refused too"
        )

    assert ConnectionStringParser(LOCATION_ONLY).endpoint == legacy


def test_configure_warns_before_attaching_an_exporter_that_cannot_export(
    monkeypatch, caplog
):
    """The helper has to actually be called, or it is well-tested dead code."""
    from travel_concierge import config

    attached: list[dict] = []
    monkeypatch.setattr(
        "azure.monitor.opentelemetry.configure_azure_monitor",
        lambda **kwargs: attached.append(kwargs),
    )
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", KEY_ONLY)
    config.reset_settings()
    monkeypatch.setattr(telemetry, "_configured", False)

    with caplog.at_level("WARNING", logger=telemetry.logger.name):
        telemetry.configure(force=True)

    assert attached, (
        "the exporter was never configured, so a warning about it proves nothing"
    )
    assert any("IngestionEndpoint" in r.getMessage() for r in caplog.records)


def test_configure_stays_quiet_on_a_connection_string_that_can_export(
    monkeypatch, caplog
):
    """The control for the test above: same path, complete value, no warning.

    Without this, a guard that warned unconditionally would pass the test above.
    """
    from travel_concierge import config

    monkeypatch.setattr(
        "azure.monitor.opentelemetry.configure_azure_monitor", lambda **kwargs: None
    )
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", COMPLETE)
    config.reset_settings()
    monkeypatch.setattr(telemetry, "_configured", False)

    with caplog.at_level("WARNING", logger=telemetry.logger.name):
        telemetry.configure(force=True)

    assert not [r for r in caplog.records if "IngestionEndpoint" in r.getMessage()]


# --------------------------------------------------------------------------------
# Watching a logger that belongs to somebody else
# --------------------------------------------------------------------------------


def test_the_watcher_only_hears_the_provider_and_only_while_it_is_watching():
    """Two properties, both of which a naive root-logger handler would break.

    Keyed on the provider module name, so an unrelated WARNING raised during the same
    hook call — a retry notice from the HTTP stack, a deprecation from anywhere — does
    not get reported as a memory failure. And removed on exit, so a long-lived handler
    is not left accumulating every later warning in the process.
    """
    provider = logging.getLogger(telemetry.MEMORY_PROVIDER_LOGGER)
    other = logging.getLogger("azure.core.pipeline.policies")

    with telemetry.watch_memory_provider() as failures:
        provider.warning("Failed to update memories: boom")
        other.warning("Retrying request")
        provider.info("not a failure")

    assert failures == ["Failed to update memories: boom"]

    provider.warning("after the block")
    assert failures == ["Failed to update memories: boom"], (
        "the handler outlived its block, which would attribute a later warning to a "
        "hook that finished long before it"
    )
    assert not [
        h for h in provider.handlers if isinstance(h, telemetry._CaptureWarnings)
    ]


def test_the_watcher_is_removed_even_when_the_hook_raises():
    provider = logging.getLogger(telemetry.MEMORY_PROVIDER_LOGGER)
    with pytest.raises(RuntimeError):
        with telemetry.watch_memory_provider():
            raise RuntimeError("a hook that did not keep the bargain")

    assert not [
        h for h in provider.handlers if isinstance(h, telemetry._CaptureWarnings)
    ]
    # The other two halves of the same bargain. A watcher left in the live set would
    # make a later unattributed record look ambiguous and be dropped by everybody; a
    # stale invocation left in the context would hand this turn's identity to the next
    # thing that logged on this task.
    assert telemetry._LIVE_WATCHES == set()
    assert telemetry._WATCHED_INVOCATION.get() is None


# --------------------------------------------------------------------------------
# ... and while somebody else is watching it too
# --------------------------------------------------------------------------------
#
# The logger is one object for the whole process and the handler was put on it for the
# duration of an *awaited* hook, so two travellers whose turns overlap were both
# listening to the same stream. Nothing on a ``LogRecord`` says which call produced it —
# the SDK logs a bare message out of an exception handler — so both handlers kept
# everything.
#
# The consequence is the reason this is a defect rather than untidiness. A failing
# lookup for A was recorded against B: B's ``record_memory_operation`` saw a non-empty
# failure list and emitted ``error`` plus a ``memory_operation_failed`` guardrail under
# B's traveller, B's session and B's turn — while B's own memory read had worked. Two
# wrong answers from one record: an incident against the turn that did not have one,
# and, if A's list happened to be read after its handler had gone, silence on the turn
# that did.
#
# The invocation is therefore carried on a context variable, which follows an ``await``
# into whatever the SDK starts underneath it and does *not* leak sideways into another
# task. What cannot be attributed is treated as ambiguous rather than guessed at.


def _provider_logger() -> logging.Logger:
    return logging.getLogger(telemetry.MEMORY_PROVIDER_LOGGER)


async def _watch_together(
    *, fails: tuple[str, ...], unattributed: str = "",
) -> dict[str, list[str]]:
    """Two hook calls, provably overlapping, each reporting what it heard.

    The barrier is what makes this a concurrency test rather than two sequential ones:
    neither call leaves its block until both handlers are on the logger, which is the
    window the defect lives in. ``asyncio.gather`` gives each call its own task, and a
    task is the unit a context variable is copied for — so this is also the arrangement
    that would break a fix based on a module-level "current call" global.
    """
    provider = _provider_logger()
    watching = asyncio.Barrier(2)
    heard: dict[str, list[str]] = {}

    async def call(name: str) -> None:
        with telemetry.watch_memory_provider() as failures:
            await watching.wait()
            if name in fails:
                provider.warning("Failed to search memories: marker-%s", name)
            if unattributed == name:
                # An empty context is what a record logged from a worker thread
                # carries: no invocation, because the thread never had ours.
                contextvars.Context().run(
                    provider.warning, "Failed to update memories: unowned"
                )
            await watching.wait()
        heard[name] = list(failures)

    await asyncio.gather(call("a"), call("b"))
    return heard


async def test_two_hook_calls_at_once_each_hear_only_their_own_failure():
    """The reproduction. A fails, B does not, and B must not be told that it did.

    This is the assertion that inverts: before the fix both lists held A's marker, so
    the traveller whose memory read worked got the error status and the guardrail, under
    their own session id, for somebody else's store failure.
    """
    heard = await _watch_together(fails=("a",))

    assert heard["a"] == ["Failed to search memories: marker-a"]
    assert heard["b"] == [], (
        "the successful call was handed the other one's failure, and would report an "
        "error and a guardrail against its own traveller, session and turn"
    )


async def test_two_hook_calls_that_both_fail_keep_their_own_message():
    """Not "one of them wins": each is separately true and separately reportable.

    A fix that simply refused to capture while two calls were in flight would pass the
    test above and lose both incidents here.
    """
    heard = await _watch_together(fails=("a", "b"))

    assert heard["a"] == ["Failed to search memories: marker-a"]
    assert heard["b"] == ["Failed to search memories: marker-b"]


async def test_a_record_that_names_no_call_is_claimed_by_neither_of_two():
    """Ambiguity is reported as nothing, not as everything.

    A record with no invocation on it could have come from either call. Attaching it to
    both would recreate the defect for exactly the records least able to defend
    themselves, and attaching it to one would be a coin toss recorded as a fact.
    """
    heard = await _watch_together(fails=(), unattributed="a")

    assert heard == {"a": [], "b": []}


def test_a_record_that_names_no_call_still_reaches_a_lone_watcher():
    """The preservation control, and the reason the rule is "ambiguous", not "strict".

    One call in flight is one possible owner, so a warning that arrives without the
    context — from a worker thread, or from a callback the SDK scheduled elsewhere — is
    still that call's, and dropping it would trade a misattributed failure for an
    invisible one. Serial visibility is what the previous batch was for; it stays.
    """
    with telemetry.watch_memory_provider() as failures:
        contextvars.Context().run(
            _provider_logger().warning, "Failed to update memories: unowned"
        )

    assert failures == ["Failed to update memories: unowned"]


async def test_nothing_of_the_watch_survives_two_overlapping_calls():
    """No handler on somebody else's logger, no live watcher, no bound invocation."""
    provider = _provider_logger()
    before = list(provider.handlers)

    await _watch_together(fails=("a", "b"))

    assert provider.handlers == before
    assert telemetry._LIVE_WATCHES == set()
    assert telemetry._WATCHED_INVOCATION.get() is None


def test_a_captured_message_is_truncated_before_it_reaches_the_event_log():
    """An Azure SDK error string can carry an endpoint. Two things trim it, and this
    is the first: whatever a failure message contains, a bounded amount of it is kept.
    """
    with telemetry.watch_memory_provider() as failures:
        logging.getLogger(telemetry.MEMORY_PROVIDER_LOGGER).warning("x" * 5000)

    assert len(failures[0]) == 200


def test_an_inconclusive_operation_is_not_reported_as_a_failure():
    """The status that exists so availability is not overstated in either direction."""
    record = telemetry.record_memory_operation("lookup", duration_ms=12.345, served=False)

    assert record["status"] == "inconclusive"
    assert record["kind"] == "memory"
    assert record["duration_ms"] == 12.35
    assert not [
        r for r in telemetry._recent
        if r.get("kind") == "guardrail" and r.get("name") == "memory_operation_failed"
    ]


def test_a_failure_outranks_a_success_signal_in_the_same_call():
    """served and failures can both be set: the static profile read can
    succeed and the contextual search that follows it can fail, inside one hook. The
    call did not fully work, so it is not reported as ok.
    """
    record = telemetry.record_memory_operation(
        "lookup", duration_ms=1.0, served=True, failures=["Failed to search: boom"]
    )

    assert record["status"] == "error"
    assert record["served"] is True, (
        "the positive observation is still true and is still worth keeping; what "
        "changes is the verdict on the call as a whole"
    )


# --------------------------------------------------------------------------------
# Keeping a machine score out of the human numbers
# --------------------------------------------------------------------------------

def _exported_attributes(caplog) -> dict:
    """The attribute dict ``human_evaluation`` handed to the exporter.

    ``extra=`` keys land directly in the ``LogRecord``'s ``__dict__``, which is where the
    Azure Monitor exporter reads them on the way out. Reading them the same way is reading
    what the component will actually receive, rather than what the function returned.
    """
    records = [r for r in caplog.records if r.getMessage() == "gen_ai.evaluation.result"]
    assert len(records) == 1, f"expected one annotation record, saw {len(records)}"
    return dict(records[0].__dict__)


def test_an_automated_score_is_exported_without_a_human_source(caplog):
    """A judge model's score must not be countable as customer satisfaction.

    ``microsoft.gen_ai.human_evaluation.source`` is the attribute the portal's
    human-feedback views filter on. Setting it on an automated re-score would sweep a model's
    opinion of its own answer into every satisfaction number derived from those views - the
    one failure mode of this loop that would stay invisible in the numbers it corrupts.

    Nothing asserted this until now. The attribute name appeared only in ``telemetry.py``, so
    moving the assignment out of its ``if actor == "human"`` guard passed both suites.
    """
    telemetry.bind_session("s-judge", "traveller-a", "t-judged")

    with caplog.at_level(logging.INFO, logger=telemetry._annotation_logger.name):
        telemetry.human_evaluation(
            metric="task_completion", score=1.0, actor="automated",
            evaluation_id="auto-t-judged-task_completion",
        )

    attributes = _exported_attributes(caplog)
    assert attributes["microsoft.gen_ai.evaluation.actor.type"] == "automated"
    assert "microsoft.gen_ai.human_evaluation.source" not in attributes, (
        "an automated score carrying a human source is a model marking its own homework "
        "and being counted as a customer"
    )


def test_a_human_score_is_exported_with_one(caplog):
    """The control for the test above.

    Without it, deleting the attribute outright passes - and deleting it would silently
    empty the portal's human-feedback views instead of corrupting them, which is the same
    loop broken in the opposite direction.
    """
    telemetry.bind_session("s-person", "traveller-a", "t-rated")

    with caplog.at_level(logging.INFO, logger=telemetry._annotation_logger.name):
        telemetry.human_evaluation(
            metric="task_completion", score=1.0, actor="human", source="end_user",
            evaluation_id="ann-0123456789abcdef",
        )

    attributes = _exported_attributes(caplog)
    assert attributes["microsoft.gen_ai.evaluation.actor.type"] == "human"
    assert attributes["microsoft.gen_ai.human_evaluation.source"] == "end_user"
    assert attributes["microsoft.gen_ai.human_evaluation.id"] == "ann-0123456789abcdef"
