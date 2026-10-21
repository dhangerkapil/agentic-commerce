"""Telemetry raised at the edge, where there is not yet a turn to own it.

A control that runs in middleware fires before any handler, and so before the turn whose
span everything else in a request attaches to. This file is about where those records
end up, because for a while the answer was "nowhere anybody outside the container could
look": :func:`telemetry._emit` writes the local event log unconditionally and reaches
Application Insights only by adding an event to a *recording* span, and this process had
no request span at all.

The shape of the defect is worth keeping in mind while reading the assertions. The
guardrail fired. It was written. Every in-process test of it passed, and does still. What
did not happen was export, and the only way to tell the two apart is to look at what
crossed the span boundary — so the control below takes the instrumentation away and
asserts that the same request produces the same local record and nothing exported.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace as otel
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from travel_concierge import api, config, identity, telemetry
from travel_concierge.identity import CLIENT_USER_HEADER, PRINCIPAL_ID_HEADER

#: The control under test: a caller asked to be somebody and was served as themselves.
GUARDRAIL = "client_identity_ignored"
EVENT = f"guardrail.{GUARDRAIL}"

VERIFIED = "verified-oid-edge"
IMPERSONATED = "someone-elses-traveller-id"

DISCOVER = "Somewhere warm in March with good food, around $3,000 for two"


# --------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------

@pytest.fixture
def platform(monkeypatch):
    """``platform`` mode on a laptop: the injected principal is trusted, nothing else."""
    for key, value in {
        "AC_AUTH_MODE": "platform",
        "AC_ENV": "local",
        "AC_AUTH_TRUSTED_INGRESS": "1",
    }.items():
        monkeypatch.setenv(key, value)
    config.reset_settings()
    identity.reset_key_cache()


@pytest.fixture
def collected():
    """A real SDK provider, installed globally and taken out again afterwards.

    Global rather than passed in, because that is the path the server takes: the
    instrumentation resolves its tracer through the API's proxy provider, and the proxy
    asks for whatever is global the first time a span is opened. A provider handed
    straight to ``instrument_asgi`` would test a seam no deployment uses.

    The module attribute is swapped rather than ``set_tracer_provider`` called, which is
    once per process and would leave this exporter attached to every later test in the
    run — the hazard ``test_identity.py``'s trace fixture documents from the end that
    noticed it. ``test_telemetry.py`` uses the same seam.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous = otel._TRACER_PROVIDER
    otel._TRACER_PROVIDER = provider
    try:
        yield exporter
    finally:
        otel._TRACER_PROVIDER = previous
        provider.shutdown()


def _spoofed() -> dict[str, str]:
    """What the platform injected, and what the caller asked for on top of it."""
    return {PRINCIPAL_ID_HEADER: VERIFIED, CLIENT_USER_HEADER: IMPERSONATED}


def _recorded() -> list[dict]:
    return [r for r in telemetry._recent if r.get("name") == GUARDRAIL]


def _exported(exporter) -> list:
    return [
        (span, event)
        for span in exporter.get_finished_spans()
        for event in span.events
        if event.name == EVENT
    ]


# --------------------------------------------------------------------------------
# The request span, and what now reaches it
# --------------------------------------------------------------------------------

def test_an_ignored_identity_assertion_leaves_the_process(platform, collected):
    """The record is exported, on the request's own span, carrying its trace id.

    Three separate claims, because three separate things were wrong. The event has to be
    *on a span* or the exporter never sees it; the span has to be the **server** span or
    the control is being recorded against something narrower than the request it guarded;
    and the local record has to carry the same trace id or nothing downstream can join
    the two — a portal query that finds the event and an event log that names no trace
    are two halves of an investigation that cannot be finished.
    """
    with TestClient(api.create_app()) as client:
        answer = client.get("/api/config", headers=_spoofed())

    assert answer.status_code == 200, "the request is served; the assertion is ignored"

    records = _recorded()
    assert records, "the control did not fire at all — this is not the defect under test"
    record = records[-1]
    assert record["trace_id"], (
        "the guardrail was written with an empty trace id, so the request that caused it "
        "is unidentifiable from the event log"
    )

    exported = _exported(collected)
    assert len(exported) == 1, (
        f"{len(exported)} exported span events for one ignored assertion — the record "
        "reaches Application Insights as a span event and by no other route"
    )
    span, event = exported[0]
    assert span.kind is SpanKind.SERVER, (
        f"the control landed on a {span.kind} span; it guards the request, and the "
        "request span is what an operator searches by"
    )
    assert format(span.get_span_context().trace_id, "032x") == record["trace_id"]

    # The discretion the guardrail is written with has to survive the new route out. It
    # says an attempt happened; naming the account somebody tried to use would publish a
    # traveller id to the one reader who must not have it.
    assert IMPERSONATED not in str(dict(event.attributes or {}))
    assert IMPERSONATED not in str(dict(span.attributes or {}))


def test_without_a_request_span_the_same_guardrail_never_leaves_the_process(
    platform, collected, monkeypatch,
):
    """The control. Take the instrumentation away and the defect returns, unchanged.

    This is the assertion that makes the test above evidence rather than decoration. The
    guardrail still fires and is still written to the local log — so every in-process
    test of it still passes — and the exporter sees nothing at all. "Fired" and
    "observable" were the two things being run together, and this separates them.
    """
    monkeypatch.setattr(
        telemetry, "instrument_asgi", lambda app, tracer_provider=None: False,
    )

    with TestClient(api.create_app()) as client:
        answer = client.get("/api/config", headers=_spoofed())

    assert answer.status_code == 200
    records = _recorded()
    assert records, (
        "the control must still fire without instrumentation — this test is about where "
        "the record goes, not about whether the check happens"
    )
    assert records[-1]["trace_id"] == "", "there is no trace to name without a span"
    assert not _exported(collected), (
        "a span event escaped with no instrumentation installed, so the test above is "
        "passing for some reason other than the fix"
    )


def test_the_edge_guardrail_and_the_turn_it_preceded_share_one_trace(platform, collected):
    """Correlation, end to end: one request, one trace, both halves of it joinable.

    The guardrail is raised before the turn exists and therefore carries no turn id —
    that is a property of where it runs, not a defect. What must hold is that the turn's
    own records name the same trace, because that is the join an operator actually makes:
    find the ignored assertion, then read the conversation it happened on.
    """
    with TestClient(api.create_app()) as client:
        answer = client.post(
            "/api/chat",
            json={"message": DISCOVER, "session_id": "s-edge-trace"},
            headers=_spoofed(),
        )

    assert answer.status_code == 200
    turn_id = answer.json()["turn_id"]

    guardrail = _recorded()[-1]
    assert guardrail["trace_id"]

    turn_traces = {
        r["trace_id"] for r in telemetry.turn_events(turn_id) if r.get("trace_id")
    }
    assert turn_traces, "the turn recorded nothing with a trace id"
    assert turn_traces == {guardrail["trace_id"]}, (
        f"the turn ran under {sorted(turn_traces)} and the guardrail under "
        f"{guardrail['trace_id']}; the two cannot be joined"
    )

    # Both halves belong to the verified principal, and neither to the id the caller
    # asked for. The guardrail half is the one that was wrong: it is raised before any
    # session is bound, and ``telemetry.current_context`` invents a context for an
    # unbound caller using the configured demo traveller — so the record that reports an
    # impersonation attempt named somebody with no connection to the request. Asserted
    # against the configuration rather than the literal, because the fallback is what is
    # being excluded and the literal only happens to be its current value.
    assert guardrail["user_id"] == VERIFIED
    assert guardrail["user_id"] != config.settings().demo_user_id
    assert all(r["user_id"] == VERIFIED for r in telemetry.turn_events(turn_id))


def test_the_liveness_probe_does_not_buy_a_span(platform, collected):
    """``/api/health`` is polled continuously and answers identically every time.

    Instrumenting it would bill a span per probe for no information, and with
    ``sampling_ratio=1.0`` nothing further downstream would thin them out. Counted as a
    delta rather than asserted empty, because startup is entitled to its own spans.
    """
    with TestClient(api.create_app()) as client:
        before = len(collected.get_finished_spans())
        assert client.get("/api/health").status_code == 200
        after = len(collected.get_finished_spans())

    assert after == before, f"the probe produced {after - before} span(s)"


def test_a_streamed_answer_is_one_request_span_and_not_one_per_chunk(platform, collected):
    """The reason ``exclude_spans`` is set, measured on the endpoint it was set for.

    This instrumentation opens a child span per ASGI message by default. ``/api/chat/
    stream`` sends one message per progress update, so the default would turn a single
    streamed answer into a burst of spans that carry no information the request span does
    not — and, with sampling off, export every one of them. A trace nobody can read
    because it is thirty rows of ``http send`` is a regression in observability even
    though it contains strictly more data.

    The turn's own spans are unaffected and are deliberately not counted here: they are
    ``INTERNAL`` and they are the actual work.
    """
    with TestClient(api.create_app()) as client:
        streamed = client.post(
            "/api/chat/stream",
            json={"message": DISCOVER, "session_id": "s-edge-stream"},
            headers={PRINCIPAL_ID_HEADER: VERIFIED},
        )

    assert streamed.status_code == 200
    assert streamed.text.count("data:") > 1, (
        "one chunk is not a stream, and this test would then be measuring nothing"
    )

    spans = collected.get_finished_spans()
    server = [s for s in spans if s.kind is SpanKind.SERVER]
    assert len(server) == 1, f"{len(server)} request spans for one request"
    transport = [s for s in spans if "http send" in s.name or "http receive" in s.name]
    assert not transport, (
        f"{len(transport)} per-message spans were exported for one streamed answer"
    )
