"""The framework binding.

Almost everything in this package is deliberately framework-free, which is why the
test suite can run offline. This module is the seam where that stops being true, and
these tests cover the two things that go wrong there: middleware the framework
declines to run, and usage numbers the framework reports in a shape we did not expect.

Both fail *quietly*. A declined middleware logs one INFO line and every model call
reports zero tokens; an unrecognised usage object degrades to ``(0, 0)`` by design.
Either one turns the cost side of the KPI report into a column of zeroes that looks
like a measurement.
"""

from __future__ import annotations

import inspect
import logging
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import Any

import pytest

from travel_concierge import agent, telemetry


# --------------------------------------------------------------------------------
# The middleware actually installs
# --------------------------------------------------------------------------------

def test_telemetry_middleware_is_classified_as_chat_middleware():
    """The regression guard for a silent zero-cost deployment.

    A duck-typed middleware class with ``context: Any`` is classified as *agent*
    middleware, which the chat client declines with a warning and never runs. The
    agent keeps answering, the traces keep appearing, and every model call reports
    zero tokens — so cost per itinerary, cost per booking and the ROI ledger all read
    ``$0.00`` on a live run while looking like results.

    Asserted against the framework's own classifier rather than against our base
    class, because it is the classifier that decides whether the code executes.
    """
    from agent_framework._middleware import categorize_middleware

    buckets = categorize_middleware([agent.telemetry_middleware()])

    assert len(buckets["chat"]) == 1
    assert buckets["agent"] == []


def test_a_duck_typed_middleware_would_land_in_the_wrong_bucket():
    """The shape this used to be, and why the test above is not tautological.

    Pinning the *negative* is what makes the positive meaningful: if a future version
    of the framework starts accepting duck-typed classes on the chat seam, this test
    fails and tells us the guard above has stopped guarding anything.
    """
    from agent_framework._middleware import categorize_middleware

    class DuckTyped:
        async def process(self, context, call_next):  # no ChatContext, no base class
            await call_next()

    buckets = categorize_middleware([DuckTyped()])

    assert buckets["chat"] == []
    assert len(buckets["agent"]) == 1


def test_the_chat_client_seam_accepts_it_without_warning(caplog):
    """Belt and braces: the framework's own "will not be executed" line must not appear."""
    from agent_framework._middleware import ChatMiddlewarePipeline

    with caplog.at_level("WARNING"):
        ChatMiddlewarePipeline(agent.telemetry_middleware())

    assert "will not be executed" not in caplog.text


# --------------------------------------------------------------------------------
# What it records
# --------------------------------------------------------------------------------

async def test_a_model_call_is_recorded_with_tokens_and_cost():
    telemetry.bind_session("s-mw", "traveller-a", "t-mw")
    context = SimpleNamespace(
        options={"model": "gpt-5.4"},
        result=SimpleNamespace(
            usage=SimpleNamespace(input_token_count=1200, output_token_count=300),
        ),
    )

    async def call_next() -> None:
        return None

    await agent.record_chat_call(context, call_next)

    records = telemetry.turn_events("t-mw", kinds=("model",))
    assert len(records) == 1
    assert records[0]["prompt_tokens"] == 1200
    assert records[0]["completion_tokens"] == 300
    assert records[0]["cost_usd_estimated"] > 0
    assert records[0]["duration_ms"] >= 0


async def test_a_failed_model_call_is_recorded_and_re_raised():
    """Swallowing it would turn an outage into a turn that reports zero cost."""
    telemetry.bind_session("s-mw", "traveller-a", "t-fail")

    async def call_next() -> None:
        raise TimeoutError("deployment busy")

    with pytest.raises(TimeoutError):
        await agent.record_chat_call(SimpleNamespace(options={}), call_next)

    records = telemetry.turn_events("t-fail", kinds=("model",))
    assert records[0]["status"] == "error"
    assert records[0]["error_type"] == "TimeoutError"


#: Copied verbatim off a real ``ChatResponse`` during a live turn against the
#: deployment, not invented. Every earlier case in this file was a ``SimpleNamespace``
#: standing in for a shape nobody had looked at, which is precisely how a reader that
#: could never work passed its own tests: ``usage_details`` is a **mapping**, and the
#: production code was reaching into it with ``getattr``.
LIVE_USAGE_DETAILS = {
    "input_token_count": 4386,
    "output_token_count": 15,
    "total_token_count": 4401,
    "openai.cache_write_tokens": 0,
    "cache_creation_input_token_count": 0,
    "openai.cached_input_tokens": 4224,
    "cache_read_input_token_count": 4224,
    "openai.reasoning_tokens": 0,
    "reasoning_output_token_count": 0,
}

#: The provider payload beneath it, same call. Different field names again.
LIVE_RAW = SimpleNamespace(
    usage=SimpleNamespace(input_tokens=4386, output_tokens=15, total_tokens=4401),
)


@pytest.mark.parametrize(
    "holder, expected",
    [
        # The shape live mode actually produces. If only one case in this list
        # survives a framework upgrade, it should be this one.
        (SimpleNamespace(usage_details=LIVE_USAGE_DETAILS), (4386, 15)),
        # Mapping under the other key, and the other naming convention.
        (SimpleNamespace(usage={"prompt_tokens": 21, "completion_tokens": 4}), (21, 4)),
        # Attribute-style holders, still supported.
        (SimpleNamespace(usage_details=SimpleNamespace(input_token_count=5, output_token_count=7)), (5, 7)),
        (SimpleNamespace(usage=SimpleNamespace(prompt_tokens=11, completion_tokens=13)), (11, 13)),
        # An empty mapping is not a free call — fall through rather than report zero.
        (SimpleNamespace(usage_details={}, raw_representation=LIVE_RAW), (4386, 15)),
        (SimpleNamespace(usage=None), (0, 0)),
        (SimpleNamespace(), (0, 0)),
    ],
)
def test_usage_is_read_from_whichever_shape_the_framework_offers(holder, expected):
    """Usage lives in different places across framework versions and providers.

    Degrading to ``(0, 0)`` is the intended behaviour — losing a cost datapoint is a
    gap in a report, losing the turn is an outage — which is exactly why the test
    above asserts a *non-zero* cost on the happy path. Without it, this fallback
    would hide the case where every shape stopped matching.

    It did hide it. Every case here used to be attribute-shaped, the framework returns
    a dict, and so live mode reported ``0 + 0`` tokens on every model call it ever
    made while this file stayed green.
    """
    assert agent._usage_of(SimpleNamespace(result=holder)) == expected


async def test_a_live_shaped_response_produces_a_non_zero_cost_end_to_end():
    """The unit above proves the reader; this proves the number reaches the ledger.

    ``_usage_of`` returning the right tuple is necessary and not sufficient: the whole
    failure was worth finding because of what it did to ``cost_usd_estimated``, and that
    is computed a layer away in :func:`telemetry.record_model_call`.
    """
    telemetry.bind_session("s-live", "traveller-a", "t-live")
    context = SimpleNamespace(
        options={"model": "gpt-5.4"},
        result=SimpleNamespace(usage_details=dict(LIVE_USAGE_DETAILS), raw_representation=LIVE_RAW),
    )

    async def call_next() -> None:
        return None

    await agent.record_chat_call(context, call_next)

    record = telemetry.turn_events("t-live", kinds=("model",))[0]
    assert record["prompt_tokens"] == 4386
    assert record["completion_tokens"] == 15
    assert record["total_tokens"] == 4401
    assert record["cost_usd_estimated"] > 0, "a priced model call was recorded as free"


def test_cached_prompt_tokens_are_counted_as_input_rather_than_discarded():
    """Cached input is still input, and dropping it would understate the prompt.

    The live payload reports 4224 of its 4386 input tokens as cache reads. Those bill
    at a discount rather than at nothing, so the honest simple choice is to count them
    at full rate and say the estimate is an upper bound — which ``_usage_of`` documents.
    Counting only the 162 uncached tokens would understate prompt cost by 96% and look
    like a much better optimization result than anything the prompt work achieved.
    """
    inp, _ = agent._usage_of(SimpleNamespace(result=SimpleNamespace(usage_details=LIVE_USAGE_DETAILS)))

    assert inp == LIVE_USAGE_DETAILS["input_token_count"]
    assert inp > LIVE_USAGE_DETAILS["cache_read_input_token_count"]


# --------------------------------------------------------------------------------
# The live path
# --------------------------------------------------------------------------------

def test_the_framework_agent_exposes_the_session_api_the_live_path_calls():
    """The test that was missing when live mode did not work at all.

    ``_live_turn`` called ``agent.get_new_thread()``, which this version of the
    framework does not have. Every test in both suites passed anyway, because every
    one of them runs offline: the only code path that touches the framework agent is
    the only code path nothing exercised. The first live turn ever attempted raised
    ``AttributeError`` before reaching the model.

    Asserting against the real class rather than a stand-in is the point — a mock
    would have happily grown a ``get_new_thread`` too.
    """
    from agent_framework import Agent

    assert hasattr(Agent, "create_session"), "the live path's session factory is gone"
    assert "session_id" in inspect.signature(Agent.create_session).parameters
    assert "session" in inspect.signature(Agent.run).parameters


class _FakeSession:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id


class _FakeAgent:
    """Records how the live path uses the framework, without the framework."""

    def __init__(self) -> None:
        self.created: list[str | None] = []
        self.runs: list[tuple[str, Any]] = []

    def create_session(self, *, session_id: str | None = None) -> _FakeSession:
        self.created.append(session_id)
        return _FakeSession(session_id or "generated")

    async def run(self, messages: Any = None, *, session: Any = None, **_: Any) -> Any:
        self.runs.append((messages, session))
        return SimpleNamespace(text="ok")


async def test_one_session_is_created_per_conversation_and_reused_across_turns(monkeypatch):
    """The session *is* the conversation history, so recreating it erases the trip.

    With no external history provider the framework attaches an in-memory one and
    stores the messages as state on the session object. A session created per turn is
    therefore a concierge with no memory of the previous sentence — "book that one"
    would have no antecedent, and the two-step booking gate would be unusable by
    construction rather than by bug.
    """
    from travel_concierge import config, planner

    monkeypatch.setenv("AC_OFFLINE", "0")
    config.reset_settings()

    fake = _FakeAgent()
    concierge = planner.Concierge(agent=fake)
    assert concierge.mode == "live"

    ctx = telemetry.bind_session("trip-1", "traveller-a", "turn-1")
    assert await concierge._live_turn("plan a week in Lisbon", ctx) == "ok"
    assert await concierge._live_turn("book that one", ctx) == "ok"

    assert fake.created == ["trip-1"], "a second session would drop the conversation"
    assert [s for _, s in fake.runs] == [fake.runs[0][1]] * 2, "the turns ran on different sessions"

    # A different conversation gets its own, and it is keyed on *our* id so a trace
    # and a booking can be lined up without a translation table held only in memory.
    other = telemetry.bind_session("trip-2", "traveller-a", "turn-2")
    await concierge._live_turn("something else", other)
    assert fake.created == ["trip-1", "trip-2"]

    # Another traveller presenting the *same* session id gets their own thread. Session
    # ids come from the client; without this, a collision hands a stranger the first
    # traveller's history — in a flow whose last step is "yes, book it".
    await concierge._live_turn(
        "what's my itinerary", telemetry.bind_session("trip-1", "traveller-b", "turn-b1"),
    )
    assert fake.created == ["trip-1", "trip-2", "trip-1"]
    assert fake.runs[-1][1] is not fake.runs[0][1], "traveller-b resumed traveller-a's thread"

    # And a reset is scoped too: traveller-b cannot drop traveller-a's conversation.
    await concierge.reset_session("trip-1", user_id="traveller-b")
    await concierge._live_turn("carry on", telemetry.bind_session("trip-1", "traveller-a", "turn-4"))
    assert fake.created == ["trip-1", "trip-2", "trip-1"], "traveller-a's thread was reset by traveller-b"
    assert fake.runs[-1][1] is fake.runs[0][1]

    # Ending your own conversation releases its history rather than leaking it.
    await concierge.reset_session("trip-1", user_id="traveller-a")
    await concierge._live_turn("start over", telemetry.bind_session("trip-1", "traveller-a", "turn-3"))
    assert fake.created == ["trip-1", "trip-2", "trip-1", "trip-1"]


# --------------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------------

def test_the_header_names_are_ones_the_gateway_forwards():
    """Only ``x-client-*`` and a small set of platform headers survive the hop.

    A header renamed to something without that prefix arrives empty in a hosted
    container, and an empty traveller id silently becomes the demo user — every
    traveller sharing one partition, with no error anywhere.
    """
    assert agent.CLIENT_USER_HEADER.startswith("x-client-")
    assert agent.CLIENT_SESSION_HEADER.startswith("x-client-")
    assert agent.PLATFORM_USER_HEADER == "x-agent-user-id"


async def test_user_scope_middleware_binds_before_the_app_runs():
    """Ordering is the whole point: a tool that runs first reads the wrong traveller."""
    from travel_concierge import store

    seen: dict[str, str] = {}

    async def app(scope, receive, send):
        seen["user"] = store.current_user()
        seen["session"] = telemetry.current_context().session_id

    scope = {
        "type": "http",
        "headers": [
            (agent.CLIENT_USER_HEADER.encode(), b"traveller-a"),
            (agent.CLIENT_SESSION_HEADER.encode(), b"sess-9"),
        ],
    }
    await agent.UserScopeMiddleware(app)(scope, None, None)

    assert seen == {"user": "traveller-a", "session": "sess-9"}


async def test_an_absent_session_header_degrades_to_a_stable_pseudo_session():
    """Not empty, and not fresh per request. Both of those break something.

    Empty puts every header-less caller into one shared ``offercache`` keyspace on a
    replica — a cross-traveller path, however benign the data in it. Fresh-per-request
    makes every turn its own session, so conversion, abandonment and turns-per-session
    are all computed over a population of one-turn sessions and read as catastrophic.

    A hash of the traveller id is neither: one bucket per person, stable across their
    requests, and prefixed ``anon-`` so no report mistakes it for a real conversation.
    """
    from travel_concierge import store

    seen: list[str] = []

    async def app(scope, receive, send):
        seen.append(telemetry.current_context().session_id)
        seen.append(store.current_user())

    scope = {"type": "http", "headers": [(agent.PLATFORM_USER_HEADER.encode(), b"playground-user")]}
    await agent.UserScopeMiddleware(app)(scope, None, None)
    await agent.UserScopeMiddleware(app)(scope, None, None)

    first, user, second, _ = seen
    assert user == "playground-user"
    assert first.startswith("anon-")
    assert first == second, "the same traveller must land in the same pseudo-session"


async def test_two_travellers_without_session_headers_do_not_share_a_bucket():
    seen: list[str] = []

    async def app(scope, receive, send):
        seen.append(telemetry.current_context().session_id)

    for who in (b"traveller-a", b"traveller-b"):
        scope = {"type": "http", "headers": [(agent.CLIENT_USER_HEADER.encode(), who)]}
        await agent.UserScopeMiddleware(app)(scope, None, None)

    assert seen[0] != seen[1]
    assert all(s.startswith("anon-") for s in seen)


async def test_the_client_header_outranks_the_platform_header():
    """``x-agent-user-id`` is the *backend's* identity, identical for every traveller.

    Letting it win would collapse every traveller an app serves into one partition.
    """
    from travel_concierge import store

    seen: dict[str, str] = {}

    async def app(scope, receive, send):
        seen["user"] = store.current_user()

    scope = {
        "type": "http",
        "headers": [
            (agent.PLATFORM_USER_HEADER.encode(), b"app-backend-identity"),
            (agent.CLIENT_USER_HEADER.encode(), b"traveller-a"),
        ],
    }
    await agent.UserScopeMiddleware(app)(scope, None, None)

    assert seen["user"] == "traveller-a"


# --------------------------------------------------------------------------------
# Tool surface
# --------------------------------------------------------------------------------

def test_every_registered_tool_wraps_into_a_framework_tool():
    """Schemas come from the Python signatures, so there is no second copy to drift.

    The failure this catches is a tool whose signature the framework cannot describe —
    an un-annotated parameter, a type it has no JSON schema for. It deploys fine and
    the model simply never calls that tool.
    """
    from travel_concierge import tools

    wrapped = agent.build_tools()

    assert len(wrapped) == len(tools.tool_list())
    names = {getattr(t, "name", "") for t in wrapped}
    assert names == set(tools.tool_names())
    for t in wrapped:
        assert getattr(t, "description", ""), f"{t.name} has no description for the model"


# --------------------------------------------------------------------------------
# The limits on the tool-calling loop
# --------------------------------------------------------------------------------
#
# These exist because the configured limits were, for the whole life of this module,
# read into the settings object and consumed by nothing. That is a sharper failure than
# a dead feature flag. A dead flag describes a feature nobody built; a dead *limit*
# describes a control an operator believes they have — the number is in `.env.example`,
# it is in the documentation, and no code path has ever looked at it.

def test_the_configured_limits_are_the_ones_handed_to_the_framework(monkeypatch):
    """Every declared limit reaches the loop, under the key the framework reads."""
    from travel_concierge import config

    monkeypatch.setenv("AC_MAX_TOOL_ITERATIONS", "7")
    monkeypatch.setenv("AC_MAX_TOOL_CALLS", "19")
    monkeypatch.setenv("AC_REQUEST_TIMEOUT_S", "45")
    config.reset_settings()

    limits = agent.invocation_limits()

    assert limits["max_iterations"] == 7
    assert limits["max_function_calls"] == 19
    assert limits["max_duration_seconds"] == 45.0


def test_the_limits_are_accepted_by_the_frameworks_own_validator():
    """The keys and value types are the framework's, not a plausible-looking guess.

    ``normalize_function_invocation_configuration`` is what the chat client runs on this
    dict at construction. A misspelled key would be silently ignored — the loop would
    fall back to the defaults and the limits would be dead again, in a way no test of
    our own dictionary could see.
    """
    from agent_framework._tools import normalize_function_invocation_configuration

    normalized = normalize_function_invocation_configuration(agent.invocation_limits())

    for key, value in agent.invocation_limits().items():
        assert normalized[key] == value, f"{key} did not survive normalisation"


def test_the_defaults_are_a_real_ceiling_rather_than_the_frameworks_unlimited():
    """The point of the fix: none of the three may be the framework's default.

    ``max_function_calls`` defaults to ``None`` — unlimited — and ``max_duration_seconds``
    to ``None``. Passing a configuration that reproduces those would satisfy every other
    test here while leaving the runaway-loop ceiling exactly where it was.
    """
    from agent_framework._tools import DEFAULT_MAX_ITERATIONS

    limits = agent.invocation_limits()

    assert limits["max_function_calls"] is not None, "total tool calls are still unbounded"
    assert limits["max_duration_seconds"] is not None, "the loop still has no time budget"
    assert limits["max_iterations"] < DEFAULT_MAX_ITERATIONS, (
        f"max_iterations is {limits['max_iterations']}, which is not below the "
        f"framework default of {DEFAULT_MAX_ITERATIONS} — the configured value is not "
        f"tightening anything"
    )


def test_the_client_is_constructed_with_the_limits_and_both_middlewares(monkeypatch):
    """The wiring, not just the dictionary.

    ``invocation_limits()`` being correct and ``build_agent`` forgetting to pass it is
    precisely the bug that was there before, one level up.
    """
    captured: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    class _FakeAgentType:
        def __init__(self, client: Any, prompt: str, **kwargs: Any) -> None:
            captured["agent_kwargs"] = kwargs

    import agent_framework
    import agent_framework.foundry
    import azure.identity.aio

    monkeypatch.setattr(agent_framework, "Agent", _FakeAgentType, raising=False)
    monkeypatch.setattr(agent_framework.foundry, "FoundryChatClient", _FakeClient, raising=False)

    class _FakeCredential:
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False

    monkeypatch.setattr(azure.identity.aio, "DefaultAzureCredential", _FakeCredential, raising=False)

    import asyncio
    from contextlib import AsyncExitStack

    from travel_concierge import config

    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("AZURE_AI_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p")
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "test-model")
    config.reset_settings()

    async def _build():
        async with AsyncExitStack() as stack:
            await agent.build_agent(stack)

    asyncio.run(_build())

    assert captured["function_invocation_configuration"] == agent.invocation_limits()
    installed = [type(m).__name__ for m in captured["middleware"]]
    assert "TelemetryMiddleware" in installed, installed
    assert "ToolSelectionMiddleware" in installed, installed


# ---------------------------------------------------------------------------------
# "Each one is optional, each one degrades to absence" — one of them did not
#
# ``build_agent`` attaches two platform objects and the comment above them promises
# both degrade. ``build_toolbox`` has caught its own attach failure since it was
# written. ``build_memory_provider`` did not, so an unreachable memory store — a role
# assignment that lapsed, a store removed from the shared project, a transient 503 —
# raised straight out of ``build_agent`` and took down a concierge whose entire
# transactional surface is in the image and needs no memory to run.
# ---------------------------------------------------------------------------------


def _memory_on(monkeypatch) -> None:
    from travel_concierge import config

    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("AC_MEMORY_ENABLED", "true")
    monkeypatch.setenv(
        "FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p"
    )
    config.reset_settings()
    assert config.settings().memory_active, (
        "memory is off, so anything below would pass without attaching anything"
    )


async def _unused_search(*args: Any, **kwargs: Any) -> Any:
    """The retrieval call these tests never reach: they build, they do not run a turn."""
    raise AssertionError("no test in this group runs a turn, so nothing should search")


class _ExplodingMemory:
    """A memory store that authenticates and then cannot be entered."""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        # The real ``FoundryMemoryProvider`` sets ``project_client`` unconditionally —
        # it builds one from the endpoint and credential when it is not handed one — and
        # ``build_memory_provider`` wraps that client so retrieval is screened before it
        # reaches the prompt. A double without the attribute is a provider the SDK could
        # not produce, and every test below would silently exercise the fail-closed
        # branch instead of the path it is named after.
        self.project_client = SimpleNamespace(
            beta=SimpleNamespace(
                memory_stores=SimpleNamespace(search_memories=_unused_search)
            )
        )

    async def __aenter__(self):
        raise RuntimeError("memory store unreachable")

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _WorkingMemory(_ExplodingMemory):
    """The control: same constructor, and it opens."""

    async def __aenter__(self):
        return self


async def test_an_unreachable_memory_store_degrades_rather_than_raising(monkeypatch):
    import agent_framework.foundry

    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", _ExplodingMemory, raising=False
    )
    events: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        agent.telemetry,
        "guardrail_event",
        lambda name, **fields: events.append((name, fields)),
    )
    _memory_on(monkeypatch)

    async with AsyncExitStack() as stack:
        assert await agent.build_memory_provider(stack, object()) is None

    names = [name for name, _ in events]
    assert "memory_unavailable" in names, names
    fields = events[names.index("memory_unavailable")][1]
    assert fields["action"] == "degraded"
    assert fields["error_type"] == "RuntimeError", (
        "the event has to say what failed; 'memory is off' and 'memory broke' are "
        "different operational facts and only one of them needs a person"
    )


async def test_a_reachable_memory_store_is_still_attached(monkeypatch):
    """The control. A handler that returned ``None`` unconditionally would pass the
    test above and quietly delete the feature.
    """
    import agent_framework.foundry

    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", _WorkingMemory, raising=False
    )
    _memory_on(monkeypatch)

    async with AsyncExitStack() as stack:
        provider = await agent.build_memory_provider(stack, object())

    assert isinstance(provider, _WorkingMemory)


def test_the_whole_agent_still_builds_when_the_memory_store_is_unreachable(monkeypatch):
    """The claim as the call site makes it, at the level the call site makes it.

    The unit test above pins the handler; this pins the consequence the handler exists
    for — ``build_agent`` returns an agent, with its in-image tools, and the traveller
    never learns that a summary store was down.
    """
    built: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

    class _FakeAgentType:
        def __init__(self, client: Any, prompt: str, **kwargs: Any) -> None:
            built["tools"] = kwargs.get("tools")
            built["context_providers"] = kwargs.get("context_providers")

    class _FakeCredential:
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False

    import agent_framework
    import agent_framework.foundry
    import azure.identity.aio

    monkeypatch.setattr(agent_framework, "Agent", _FakeAgentType, raising=False)
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryChatClient", _FakeClient, raising=False
    )
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", _ExplodingMemory, raising=False
    )
    monkeypatch.setattr(
        azure.identity.aio, "DefaultAzureCredential", _FakeCredential, raising=False
    )
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "test-model")
    _memory_on(monkeypatch)

    import asyncio

    async def _build():
        async with AsyncExitStack() as stack:
            await agent.build_agent(stack)

    asyncio.run(_build())

    assert built.get("tools"), "the in-image tools are the point of still being up"
    assert not built.get("context_providers"), (
        "memory never attached, so nothing should be claiming to provide context"
    )


# ---------------------------------------------------------------------------------
# What was configured versus what was observed
# ---------------------------------------------------------------------------------
# ``toolbox_active`` and ``memory_active`` are predicates over settings: enabled, not
# offline, somewhere to aim at. They answer "will this process try?". ``/api/health``
# published only those, under wording that read as "what actually attached", so a
# container whose toolbox timed out on startup served a health document that looked
# exactly like one whose toolbox was working.
#
# ``agent.composition()`` is the second half of that pair. These tests hold each state
# to what it is worth — including the ceiling, which is that ``entered`` means a client
# context opened and nothing more. The provider's own per-turn hooks catch their
# failures internally, so a store that refuses every lookup after startup still reads
# ``entered`` here. That is a property of the SDK, it is stated in the docstrings, and
# the test below exists so nobody later reads the field as service health.
# ---------------------------------------------------------------------------------


@pytest.fixture
def fresh_composition():
    """Module state, reset around the test. ``build_agent`` clears it; these do not."""
    agent._COMPOSITION.clear()
    agent._TOOLBOX_TOOLS.clear()
    yield
    agent._COMPOSITION.clear()
    agent._TOOLBOX_TOOLS.clear()


def test_nothing_built_reports_not_built_rather_than_a_cheerful_default(
    fresh_composition,
):
    """The offline planner, CI, and an API that has not served a turn all live here.

    A default of ``disabled`` would be the wrong lie in the other direction: it claims
    a decision was taken and honoured when in fact no build has happened at all.
    """
    assert agent.composition() == {
        "toolbox": "not_built",
        "toolbox_tools": [],
        "skills": "not_built",
        "memory": "not_built",
    }


async def test_a_switched_off_toolbox_is_recorded_as_disabled(
    monkeypatch, fresh_composition
):
    from travel_concierge import config

    monkeypatch.setenv("AC_OFFLINE", "1")
    config.reset_settings()
    async with AsyncExitStack() as stack:
        assert await agent.build_toolbox(stack, object()) is None

    assert agent.composition()["toolbox"] == "disabled"
    assert agent.build_skills_provider(None) is None
    assert agent.composition()["skills"] == "disabled", (
        "skills come off the toolbox; with no toolbox there is nothing to have tried"
    )


def _toolbox_on(monkeypatch) -> None:
    from travel_concierge import config

    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("AC_TOOLBOX_ENABLED", "true")
    monkeypatch.setenv(
        "FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p"
    )
    config.reset_settings()
    assert config.settings().toolbox_active, (
        "the toolbox is off, so anything below would pass without attempting anything"
    )


class _Toolbox:
    """A toolbox that connects and publishes whatever it was given."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.functions = [
            SimpleNamespace(name=n) for n in _Toolbox.publishes  # type: ignore[attr-defined]
        ]

    publishes: tuple[str, ...] = ()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def as_skills_provider(self, **kwargs: Any) -> Any:
        return SimpleNamespace(source_id=kwargs.get("source_id"))


class _ExplodingToolbox(_Toolbox):
    async def __aenter__(self):
        raise RuntimeError("toolbox unreachable")


async def test_an_unreachable_toolbox_is_recorded_as_failed(
    monkeypatch, fresh_composition
):
    import agent_framework.foundry

    monkeypatch.setattr(
        agent_framework.foundry, "FoundryToolbox", _ExplodingToolbox, raising=False
    )
    monkeypatch.setattr(agent.telemetry, "guardrail_event", lambda *a, **k: None)
    _toolbox_on(monkeypatch)

    async with AsyncExitStack() as stack:
        assert await agent.build_toolbox(stack, object()) is None

    assert agent.composition()["toolbox"] == "failed"


async def test_a_toolbox_that_connects_and_publishes_nothing_is_empty_not_entered(
    monkeypatch, fresh_composition
):
    """The state that motivated having more than a boolean.

    This toolbox authenticated, opened, and matched no allowed tool. Under a single
    attached/not-attached flag it is indistinguishable from a healthy one, and the
    symptom — an agent that never reaches the web — reads as a model declining to.
    """
    import agent_framework.foundry

    monkeypatch.setattr(_Toolbox, "publishes", (), raising=False)
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryToolbox", _Toolbox, raising=False
    )
    monkeypatch.setattr(agent.telemetry, "guardrail_event", lambda *a, **k: None)
    _toolbox_on(monkeypatch)

    async with AsyncExitStack() as stack:
        toolbox = await agent.build_toolbox(stack, object())

    assert toolbox is not None, "it connected; returning None would be a different bug"
    assert agent.composition()["toolbox"] == "empty"


async def test_a_toolbox_that_publishes_a_matching_tool_is_entered(
    monkeypatch, fresh_composition
):
    """The control for the two above. Without it they pass on a constant."""
    import agent_framework.foundry

    name = sorted(agent.TOOLBOX_ALLOWED_TOOLS)[0]
    monkeypatch.setattr(_Toolbox, "publishes", (name,), raising=False)
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryToolbox", _Toolbox, raising=False
    )
    _toolbox_on(monkeypatch)

    async with AsyncExitStack() as stack:
        toolbox = await agent.build_toolbox(stack, object())
        assert agent.build_skills_provider(toolbox) is not None

    observed = agent.composition()
    assert observed["toolbox"] == "entered"
    assert observed["toolbox_tools"] == [name]
    assert observed["skills"] == "entered"


async def test_an_unreachable_memory_store_is_recorded_as_failed(
    monkeypatch, fresh_composition
):
    import agent_framework.foundry

    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", _ExplodingMemory, raising=False
    )
    monkeypatch.setattr(agent.telemetry, "guardrail_event", lambda *a, **k: None)
    _memory_on(monkeypatch)

    async with AsyncExitStack() as stack:
        assert await agent.build_memory_provider(stack, object()) is None

    assert agent.composition()["memory"] == "failed"


async def test_entered_memory_is_not_a_claim_that_the_store_answered_anything(
    monkeypatch, fresh_composition
):
    """The ceiling of this field, pinned so it is not quietly raised later.

    ``_WorkingMemory`` opens its context and implements no lookup at all — it has no
    ``before_run``, no ``after_run``, no store call of any kind. It still reaches
    ``entered``, because entering the context is the entire observation being made.

    That is not a gap in the recording; it is the fact the recording is reporting. The
    real ``FoundryMemoryProvider`` issues no read on ``__aenter__`` either, and catches
    its own per-turn hook failures internally. So a store that refuses every request
    reaches ``entered`` too, and anyone who needs "memory is serving" has to read
    telemetry from a turn.
    """
    import agent_framework.foundry

    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", _WorkingMemory, raising=False
    )
    _memory_on(monkeypatch)

    async with AsyncExitStack() as stack:
        provider = await agent.build_memory_provider(stack, object())

    assert isinstance(provider, _WorkingMemory)
    assert agent.composition()["memory"] == "entered"
    assert not hasattr(_WorkingMemory, "before_run"), (
        "the double answers no request, which is the point being made; giving its base "
        "one would turn the test into a claim about a lookup that never happened. The "
        "subclass built around it does define a wrapper, but a wrapper only reports "
        "what a base hook did, and this base has no hook to do anything"
    )


def test_every_recorded_state_is_one_the_documented_set_names():
    """``_observed`` asserts this at runtime; this is the list itself, read once.

    A state added to a builder and not to :data:`COMPOSITION_STATES` would fail the
    assertion in whichever deployment first hit that branch, which is the wrong place
    to find out.
    """
    assert agent.COMPOSITION_STATES == frozenset(
        {"not_built", "disabled", "failed", "empty", "entered"}
    )
    with pytest.raises(AssertionError):
        agent._observed("toolbox", "attached")


# ---------------------------------------------------------------------------------
# A rebuild that never got started
# ---------------------------------------------------------------------------------
# ``toolbox`` and ``toolbox_tools`` are one observation published as two fields, and a
# build that died on missing configuration cleared only the first. The snapshot that
# came out said ``not_built`` — no build reached the toolbox — next to a list of tool
# names, which can only have come from a build that did. Read in the order a person
# reads it, that is a toolbox whose tools are known and whose state is unknown; read as
# evidence, it is last week's success answering a question about this morning.
#
# The stale list is also the one a container restarted into a broken configuration
# would serve, which is the moment it is most likely to be believed.
# ---------------------------------------------------------------------------------


def _stale_toolbox_state() -> str:
    """Leave the module looking like an earlier build that worked. Returns the name."""
    name = sorted(agent.TOOLBOX_ALLOWED_TOOLS)[0]
    agent._TOOLBOX_TOOLS.add(name)
    agent._observed("toolbox", "entered")
    return name


def _configuration_missing(monkeypatch) -> None:
    """Live mode with nothing to be live against, via the real predicate."""
    from travel_concierge import config

    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "")
    monkeypatch.setenv("AC_MODEL_DEPLOYMENT", "")
    config.reset_settings()
    assert config.settings().missing(for_live_agent=True), (
        "the configuration is complete, so the build below would not fail where this "
        "test needs it to, and the assertion would be about a build that succeeded"
    )


async def test_a_build_that_dies_on_configuration_forgets_the_last_builds_tools(
    monkeypatch, fresh_composition
):
    """The reproduction. Every state says ``not_built``; the names have to agree.

    ``build_toolbox`` clears the names too, but it is never reached here — the raise
    happens two statements earlier — which is exactly why clearing them there was not
    enough.
    """
    name = _stale_toolbox_state()
    _configuration_missing(monkeypatch)

    with pytest.raises(RuntimeError, match="missing configuration"):
        async with AsyncExitStack() as stack:
            await agent.build_agent(stack)

    assert agent.composition() == {
        "toolbox": "not_built",
        "toolbox_tools": [],
        "skills": "not_built",
        "memory": "not_built",
    }, f"the failed rebuild kept {name!r} from a build that is no longer running"


async def test_a_build_that_succeeds_publishes_this_builds_tools_and_not_the_last_ones(
    monkeypatch, fresh_composition
):
    """The other half of "consistently", and the control on the test above.

    Clearing unconditionally would satisfy the reproduction by publishing an empty list
    forever; this is what stops that. It passed before the fix as well — the successful
    path already cleared the names inside ``build_toolbox`` — and it is kept because a
    later tidy-up that moves the clear rather than adding one would break here and not
    there.
    """
    import agent_framework
    import agent_framework.foundry
    import azure.identity.aio
    from travel_concierge import config

    agent._TOOLBOX_TOOLS.add("ac_a_tool_from_some_earlier_build")
    agent._observed("toolbox", "entered")

    name = sorted(agent.TOOLBOX_ALLOWED_TOOLS)[0]

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

    class _FakeAgentType:
        def __init__(self, client: Any, prompt: str, **kwargs: Any) -> None:
            pass

    class _FakeCredential:
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False

    monkeypatch.setattr(_Toolbox, "publishes", (name,), raising=False)
    monkeypatch.setattr(agent_framework, "Agent", _FakeAgentType, raising=False)
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryChatClient", _FakeClient, raising=False
    )
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryToolbox", _Toolbox, raising=False
    )
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", _WorkingMemory, raising=False
    )
    monkeypatch.setattr(
        azure.identity.aio, "DefaultAzureCredential", _FakeCredential, raising=False
    )
    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("AC_TOOLBOX_ENABLED", "true")
    monkeypatch.setenv("AC_MEMORY_ENABLED", "true")
    monkeypatch.setenv("AC_MODEL_DEPLOYMENT", "test-model")
    monkeypatch.setenv(
        "FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p"
    )
    config.reset_settings()

    async with AsyncExitStack() as stack:
        await agent.build_agent(stack)

    observed = agent.composition()
    assert observed["toolbox"] == "entered"
    assert observed["toolbox_tools"] == [name], (
        "a successful build has to report what it attached, not an empty list and not "
        "the union with whatever the process attached last time"
    )


# ---------------------------------------------------------------------------------
# Past ``entered``: what the two hooks were observed to do
# ---------------------------------------------------------------------------------
# ``entered`` is where construction runs out of things it can honestly say. Everything
# below is about the turn, where the store is actually asked for something — and where
# the SDK's own hooks catch their failures, log a warning and return normally, so a
# store refusing every request is invisible unless somebody looks.
#
# The doubles below stand in for the provider base class. Each one does what the real
# ``before_run``/``after_run`` do to ``state``, and nothing else: the subclass under
# test wraps them, and what is being pinned is whether the wrapper reads those traces
# correctly — including on a second turn, where the ids from the first are still there.


class _MemoryBase:
    """Stands in for ``FoundryMemoryProvider``: hooks that mutate ``state`` and return.

    ``search_id`` / ``update_id`` are what the next hook call will record, or ``None``
    for "the service answered with nothing". ``warns`` makes the base log on the real
    provider's logger the way its three exception handlers do — without raising, which
    is the whole difficulty being tested.
    """

    search_id: str | None = None
    update_id: str | None = None
    static: list[dict[str, str]] | None = None
    warns: str = ""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        # Set for the same reason: the real base sets it from this very argument, and the
        # wrapper reads it to decide whether the session state it was handed belongs to
        # this store. A double that omits it would make the wrapper look broken here and
        # work in production, which is the wrong way round for a test to be wrong.
        self.memory_store_name = kwargs.get("memory_store_name", "")
        # Present for the same reason it is present on ``_ExplodingMemory`` above: the
        # real provider always has one, and the builder wraps it.
        self.project_client = SimpleNamespace(
            beta=SimpleNamespace(
                memory_stores=SimpleNamespace(search_memories=_unused_search)
            )
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def _warn(self) -> None:
        if self.warns:
            logging.getLogger(telemetry.MEMORY_PROVIDER_LOGGER).warning(self.warns)

    async def before_run(self, **kwargs: Any) -> None:
        state = kwargs["state"]
        if not state.get("initialized"):
            state["static_memories"] = list(self.static or [])
            state["initialized"] = True
        if self.search_id:
            state["previous_search_id"] = self.search_id
        self._warn()

    async def after_run(self, **kwargs: Any) -> None:
        if self.update_id:
            kwargs["state"]["previous_update_id"] = self.update_id
        self._warn()


async def _provider_with(monkeypatch, **attrs: Any):
    """``build_memory_provider`` over a base configured by ``attrs``."""
    import agent_framework.foundry

    base = type("_ConfiguredBase", (_MemoryBase,), attrs)
    monkeypatch.setattr(
        agent_framework.foundry, "FoundryMemoryProvider", base, raising=False
    )
    _memory_on(monkeypatch)
    stack = AsyncExitStack()
    await stack.__aenter__()
    provider = await agent.build_memory_provider(stack, object())
    assert provider is not None, "the double opens; a None here means the test is vacuous"
    return provider, stack


def _memory_records() -> list[dict[str, Any]]:
    return [r for r in telemetry._recent if r.get("kind") == "memory"]


async def test_a_lookup_that_returned_memories_is_recorded_as_served(monkeypatch, fresh_composition):
    provider, stack = await _provider_with(monkeypatch, search_id="srch-1")
    try:
        await provider.before_run(state={}, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    [record] = _memory_records()
    assert record["name"] == "lookup"
    assert record["status"] == "ok"
    assert record["served"] is True
    assert record["failure_count"] == 0
    assert record["duration_ms"] >= 0


async def test_a_first_turn_profile_read_counts_even_without_a_contextual_hit(monkeypatch, fresh_composition):
    """The static half of the lookup signal.

    A traveller with a stored profile and no matching contextual memory still had
    content injected into the turn. Reading only ``previous_search_id`` would report
    that as ``inconclusive`` and undercount every first turn the store actually served.
    """
    provider, stack = await _provider_with(
        monkeypatch, static=[{"content": "prefers aisle seats"}]
    )
    try:
        await provider.before_run(state={}, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    [record] = _memory_records()
    assert record["status"] == "ok"


async def test_a_lookup_that_returned_nothing_is_inconclusive_not_a_failure(monkeypatch, fresh_composition):
    """The first turn of a new traveller. Nothing stored, nothing wrong."""
    provider, stack = await _provider_with(monkeypatch)
    try:
        await provider.before_run(state={}, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    [record] = _memory_records()
    assert record["status"] == "inconclusive"
    assert record["served"] is False
    assert not [
        r for r in telemetry._recent
        if r.get("kind") == "guardrail" and r.get("name") == "memory_operation_failed"
    ], "an empty store is the ordinary case and must not page anyone"


async def test_a_later_empty_lookup_is_not_read_as_a_hit_from_an_earlier_turn(monkeypatch, fresh_composition):
    """The red control for the persistence trap in ``state``.

    ``previous_search_id`` is set once and left there for the rest of the session. A
    wrapper testing it for truth rather than for change reports every later turn as a
    hit — including this one, where the base returns nothing at all. The whole point of
    deriving availability from operations is lost if one operation's success is
    reported again on the next five turns.
    """
    provider, stack = await _provider_with(monkeypatch, search_id="srch-1")
    state: dict[str, Any] = {}
    try:
        await provider.before_run(state=state, agent=None, session=None, context=None)
        provider.search_id = None  # the second turn's search comes back empty
        await provider.before_run(state=state, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    first, second = _memory_records()
    assert first["status"] == "ok"
    assert state["previous_search_id"] == "srch-1", (
        "the id is still sitting in state, which is exactly what makes this a trap"
    )
    assert second["status"] == "inconclusive", second


async def test_a_lookup_the_provider_logged_a_failure_for_is_an_error(monkeypatch, fresh_composition):
    """The failure the SDK swallows, made visible.

    The base here does what the real one does on a broken store: logs a warning and
    returns normally. No exception reaches the caller, ``memory_active`` stays true and
    ``composition()["memory"]`` stays ``entered``. This record is the only place the
    outage appears.
    """
    provider, stack = await _provider_with(
        monkeypatch, warns="Failed to search contextual memories: ServiceRequestError"
    )
    try:
        await provider.before_run(state={}, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    [record] = _memory_records()
    assert record["status"] == "error"
    assert record["failure_count"] == 1
    assert agent.composition()["memory"] == "entered", (
        "construction still says entered, which is correct and is why this event has "
        "to exist: the two answer different questions"
    )
    [guardrail] = [
        r for r in telemetry._recent
        if r.get("kind") == "guardrail" and r.get("name") == "memory_operation_failed"
    ]
    assert guardrail["action"] == "degraded"
    assert guardrail["operation"] == "lookup"


async def test_an_update_the_service_accepted_is_recorded_as_served(monkeypatch, fresh_composition):
    provider, stack = await _provider_with(monkeypatch, update_id="upd-1")
    try:
        await provider.after_run(state={}, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    [record] = _memory_records()
    assert record["name"] == "update"
    assert record["status"] == "ok"


async def test_a_turn_that_stored_nothing_does_not_replay_an_earlier_write(monkeypatch, fresh_composition):
    """The same persistence trap on the write path, which debounces by design.

    ``after_run`` returns early when the debounce window has not elapsed, leaving the
    previous turn's ``previous_update_id`` in place. Counting that as a write would
    inflate the write path's success rate by exactly the number of debounced turns.
    """
    provider, stack = await _provider_with(monkeypatch, update_id="upd-1")
    state: dict[str, Any] = {}
    try:
        await provider.after_run(state=state, agent=None, session=None, context=None)
        provider.update_id = None  # debounced: nothing sent, nothing stored
        await provider.after_run(state=state, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    first, second = _memory_records()
    assert first["status"] == "ok"
    assert second["status"] == "inconclusive", second


async def test_the_wrappers_never_turn_a_swallowed_failure_into_a_raised_one(monkeypatch, fresh_composition):
    """The bargain the SDK made, preserved.

    A memory store must not take down a turn. These wrappers exist to report, and a
    reporting layer that raises is worse than the blindness it replaced.
    """
    provider, stack = await _provider_with(
        monkeypatch, warns="Failed to update memories: boom"
    )
    try:
        await provider.before_run(state={}, agent=None, session=None, context=None)
        await provider.after_run(state={}, agent=None, session=None, context=None)
    finally:
        await stack.aclose()

    assert [r["status"] for r in _memory_records()] == ["error", "error"]


# --------------------------------------------------------------------------------
# Tool selection, on the live path
# --------------------------------------------------------------------------------

@pytest.mark.anyio
async def test_the_live_path_records_which_tool_was_selected_and_from_what():
    """``tool_selection`` is a different measurement from ``tool_execution``.

    By the time a tool is running, how many tools were on offer when it was chosen is
    gone. That number is the whole reason the stage exists separately.
    """
    from travel_concierge import tools

    ran = False

    async def call_next() -> None:
        nonlocal ran
        ran = True

    context = SimpleNamespace(
        function=SimpleNamespace(name="search_flights"),
        tools=[object()] * 17,
    )
    await agent.record_tool_selection(context, call_next)

    assert ran, "the selection middleware swallowed the call"
    records = [r for r in telemetry._recent if r.get("stage") == "tool_selection"]
    assert records, "no tool_selection stage emitted on the live path"
    assert records[-1]["tool"] == "search_flights"
    assert records[-1]["selected_from"] == 17
    assert records[-1]["selector"] == "model"
    assert records[-1]["capability"] == tools.CAPABILITY["search_flights"]


@pytest.mark.anyio
async def test_a_tool_name_this_application_does_not_publish_is_recorded():
    """``terminate_on_unknown_calls`` is False, so this is otherwise silent.

    The framework reports the miss back to the model and carries on, which is the right
    behaviour for the traveller and the wrong behaviour for an operator: a hallucinated
    tool name and an instruction that got through look identical from outside, and
    neither leaves a trace unless something writes one.
    """
    async def call_next() -> None:
        return None

    context = SimpleNamespace(
        function=SimpleNamespace(name="transfer_funds"), tools=[object()] * 20
    )
    await agent.record_tool_selection(context, call_next)

    guardrails = [
        r for r in telemetry._recent
        if r.get("kind") == "guardrail" and r.get("name") == "unknown_tool_selected"
    ]
    assert guardrails, "an unpublished tool name was selected and nothing recorded it"
    assert guardrails[-1]["tool"] == "transfer_funds"


@pytest.mark.anyio
async def test_orchestration_tools_are_published_only_in_their_own_composition(monkeypatch):
    """Delegations and Decision-1's ``rank_candidates`` are this application's functions.

    They exist only in multi-agent, Decision-enabled composition. There, flagging them as
    hallucinated tools filled the deployed telemetry with false ``unknown_tool_selected``
    events on every ranked or delegated turn; outside it, they are unknown again.
    """
    from travel_concierge import config

    async def call_next() -> None:
        return None

    def unknown() -> list[str]:
        return [
            r["tool"] for r in telemetry._recent
            if r.get("kind") == "guardrail" and r.get("name") == "unknown_tool_selected"
        ]

    names = ("delegate_booking", "rank_candidates")
    monkeypatch.setenv("AC_TRAVEL_MULTI_AGENT", "1")
    monkeypatch.setenv("AC_DECISION_ENABLED", "1")
    config.reset_settings()
    for name in names:
        await agent.record_tool_selection(
            SimpleNamespace(function=SimpleNamespace(name=name), tools=[]), call_next,
        )
    assert not [tool for tool in unknown() if tool in names]
    sources = {
        r["tool"]: r.get("source") for r in telemetry._recent
        if r.get("stage") == "tool_selection" and r.get("tool") in names
    }
    assert sources == {"delegate_booking": "specialist", "rank_candidates": "decision"}

    monkeypatch.setenv("AC_TRAVEL_MULTI_AGENT", "0")
    monkeypatch.setenv("AC_DECISION_ENABLED", "0")
    config.reset_settings()
    for name in names:
        await agent.record_tool_selection(
            SimpleNamespace(function=SimpleNamespace(name=name), tools=[]), call_next,
        )
    assert [tool for tool in unknown() if tool in names] == list(names)


@pytest.mark.anyio
async def test_the_selection_stage_does_not_contain_the_execution():
    """Selection is an instant; the span must not be charged with the tool's duration.

    If ``call_next()`` were inside the stage, a lifecycle dashboard would report that
    choosing a tool takes as long as running one — and the ``tool_selection`` row would
    become a duplicate of ``tool_execution`` rather than a measurement of its own.
    """
    import asyncio

    async def slow_call_next() -> None:
        await asyncio.sleep(0.15)

    context = SimpleNamespace(function=SimpleNamespace(name="search_hotels"), tools=[])
    await agent.record_tool_selection(context, slow_call_next)

    record = [r for r in telemetry._recent if r.get("stage") == "tool_selection"][-1]
    assert record["duration_ms"] < 100, (
        f"the selection stage lasted {record['duration_ms']}ms and the tool it wrapped "
        f"slept for 150ms — call_next() has moved inside the span"
    )


# --------------------------------------------------------------------------------
# The platform surfaces reach the event log too
# --------------------------------------------------------------------------------
#
# Every number in this repository is counted off ``telemetry``'s event log: the API's
# ``tool_call_count``, the KPI tools-per-turn and cost-per-tool figures, and each
# evaluation metric that filters on ``kind == "tool"``. An in-image tool writes its own
# record from inside its body. A toolbox tool and a skill tool have no body here — they
# execute on the platform — so until the selection middleware recorded them, a deployed
# turn that reached the live web reported using no tools at all.
#
# It was invisible because it was only invisible in *one* sink. The framework emits its
# own ``execute_tool`` span regardless, so the portal showed the call with a duration
# under the right trace while the event log showed a selection and no execution.

TOOLBOX_TOOL = "WebIQ___news"


@pytest.fixture
def toolbox_publishes():
    """Seed the set ``build_toolbox`` fills on a real connect, and put it back."""
    agent._TOOLBOX_TOOLS.add(TOOLBOX_TOOL)
    try:
        yield TOOLBOX_TOOL
    finally:
        agent._TOOLBOX_TOOLS.discard(TOOLBOX_TOOL)


def _tool_records(name: str) -> list[dict[str, Any]]:
    return [
        r for r in telemetry._recent
        if r.get("kind") == "tool" and r.get("name") == name
    ]


@pytest.mark.anyio
async def test_a_toolbox_tool_execution_reaches_the_event_log(toolbox_publishes):
    async def call_next() -> None:
        return None

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes), tools=[object()] * 9
    )
    await agent.record_tool_selection(context, call_next)

    records = _tool_records(toolbox_publishes)
    assert records, (
        "the toolbox ran and the event log has no execution for it — "
        "tool_call_count and every KPI tool figure will read zero for this turn"
    )
    assert records[-1]["source"] == "toolbox"
    assert records[-1]["stage"] == "tool_execution"
    assert records[-1]["status"] == "ok"


@pytest.mark.anyio
async def test_a_skill_tool_execution_reaches_the_event_log():
    """``load_skill`` is the other body-less surface, and it had the same gap."""
    async def call_next() -> None:
        return None

    context = SimpleNamespace(function=SimpleNamespace(name="load_skill"), tools=[])
    await agent.record_tool_selection(context, call_next)

    records = _tool_records("load_skill")
    assert records, "a skill was loaded and the event log has no execution for it"
    assert records[-1]["source"] == "skills"


@pytest.mark.anyio
async def test_an_in_image_tool_is_not_recorded_twice_by_the_middleware():
    """The other half of the fix, and the one a careless version would break.

    ``search_hotels`` writes its own ``tool`` record from inside its own body, where
    the domain outcome is known. If the middleware recorded it as well, one call would
    become two records — and the double would land in the tool counts, the cost per
    tool call and the tool-success rate at once. ``call_next`` here does *not* run the
    real tool, so the correct number of records is zero.
    """
    async def call_next() -> None:
        return None

    context = SimpleNamespace(function=SimpleNamespace(name="search_hotels"), tools=[])
    await agent.record_tool_selection(context, call_next)

    assert not _tool_records("search_hotels"), (
        "the middleware wrote an execution record for an in-image tool, which already "
        "writes its own — every tool call in the image now counts twice"
    )


@pytest.mark.anyio
async def test_the_toolbox_execution_record_carries_the_call_it_wrapped(toolbox_publishes):
    """Recorded is not the same as recorded correctly.

    A version that emitted the record *beside* ``call_next()`` rather than around it
    would satisfy the first test and report every platform tool as instantaneous, which
    is worse than a missing row: a zero-duration measurement looks like a fast tool.
    """
    import asyncio

    async def slow_call_next() -> None:
        await asyncio.sleep(0.15)

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes), tools=[]
    )
    await agent.record_tool_selection(context, slow_call_next)

    assert _tool_records(toolbox_publishes)[-1]["duration_ms"] >= 100
    selection = [r for r in telemetry._recent if r.get("stage") == "tool_selection"][-1]
    assert selection["duration_ms"] < 100, (
        "the selection stage absorbed the execution — the two stages are now the "
        "same measurement reported twice"
    )


@pytest.mark.anyio
async def test_a_toolbox_failure_is_recorded_and_still_raised(toolbox_publishes):
    """A platform tool that fails must not leave the turn's tool count looking clean."""
    async def failing_call_next() -> None:
        raise TimeoutError("the toolbox did not answer")

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes), tools=[]
    )
    with pytest.raises(TimeoutError):
        await agent.record_tool_selection(context, failing_call_next)

    record = _tool_records(toolbox_publishes)[-1]
    assert record["status"] == "error"
    assert record["error_type"] == "TimeoutError"
    assert record["source"] == "toolbox", (
        "the failure record cannot say which surface failed — a toolbox outage and an "
        "in-image bug look the same in the one sink the reports are built from"
    )


@pytest.mark.anyio
async def test_the_toolbox_query_follows_the_content_recording_setting(
    toolbox_publishes, monkeypatch
):
    """A news query is the traveller's own words, and the event log gets copied around.

    Same gate the span uses, rather than a second policy that can disagree with it.
    """
    async def call_next() -> None:
        return None

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes),
        tools=[],
        arguments={"query": "Lisbon boutique hotels late October"},
    )
    await agent.record_tool_selection(context, call_next)
    assert _tool_records(toolbox_publishes)[-1]["arguments"] == {
        "query": "Lisbon boutique hotels late October"
    }

    monkeypatch.setattr(agent, "settings", lambda: SimpleNamespace(record_content=False))
    await agent.record_tool_selection(context, call_next)
    assert _tool_records(toolbox_publishes)[-1]["arguments"] == {}, (
        "content recording is off and the traveller's query is in the event log anyway"
    )


@pytest.mark.anyio
async def test_a_toolbox_web_call_is_sent_for_passages(toolbox_publishes):
    """A passage-only AppID answers 403 to ``text``, and the model does ask for it.

    The framework calls the tool with ``context.arguments`` after this middleware, so
    the rewrite has to land there. The record shows what was sent and what was asked for.
    """
    sent: list[Any] = []

    async def call_next() -> None:
        sent.append(context.arguments)

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes),
        tools=[],
        arguments={"query": "Lisbon museum reopening", "contentFormat": "text"},
    )
    await agent.record_tool_selection(context, call_next)

    assert sent == [{"query": "Lisbon museum reopening", "contentFormat": "passage"}]
    record = _tool_records(toolbox_publishes)[-1]
    assert record["arguments"] == {"query": "Lisbon museum reopening", "contentFormat": "passage"}
    assert record["content_format_requested"] == "text"


@pytest.mark.anyio
async def test_the_passage_format_follows_the_tool_schema(toolbox_publishes):
    """Added when omitted, never given to a tool whose schema takes no format.

    With full document access an omitted format returns whole pages; a format sent to
    a tool that does not take one would fail that tool's schema instead.
    """
    async def call_next() -> None:
        return None

    def published(name: str, *properties: str) -> SimpleNamespace:
        schema = {"type": "object", "properties": {p: {"type": "string"} for p in properties}}
        return SimpleNamespace(name=name, parameters=lambda: schema)

    news = SimpleNamespace(
        function=published(toolbox_publishes, "query", "contentFormat"),
        tools=[],
        arguments={"query": "Lisbon transit strike"},
    )
    await agent.record_tool_selection(news, call_next)
    assert news.arguments == {"query": "Lisbon transit strike", "contentFormat": "passage"}
    assert "content_format_requested" not in _tool_records(toolbox_publishes)[-1]

    agent._TOOLBOX_TOOLS.add("WebIQ___places")
    try:
        places = SimpleNamespace(
            function=published("WebIQ___places", "query"),
            tools=[],
            arguments={"query": "museums near Rossio"},
        )
        await agent.record_tool_selection(places, call_next)
    finally:
        agent._TOOLBOX_TOOLS.discard("WebIQ___places")
    assert places.arguments == {"query": "museums near Rossio"}


@pytest.mark.anyio
async def test_a_format_web_iq_does_not_define_is_recorded_as_other(monkeypatch):
    """With content recording off, nothing the model wrote may reach the record.

    Arguments that fail the tool's schema still reach middleware for repair, so the
    format the model sent can be any text. This drives the framework's own tool and
    middleware pipeline, which is where that repair happens.
    """
    from agent_framework import FunctionInvocationContext, FunctionTool
    from agent_framework._middleware import FunctionMiddlewarePipeline

    received: dict[str, Any] = {}

    async def search(**kwargs: Any) -> str:
        received.update(kwargs)
        return "ok"

    schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "contentFormat": {"type": "string", "enum": ["passage", "text", "html", "markdown"]},
        },
        "required": ["query"],
    }
    tool = FunctionTool(name=TOOLBOX_TOOL, description="news", func=search, input_model=schema)
    context = FunctionInvocationContext(
        function=tool,
        arguments={"query": "Lisbon events", "contentFormat": "passport C1234567"},
    )

    async def run(ctx: Any) -> Any:
        return await tool.invoke(arguments=ctx.arguments, context=ctx, tool_call_id="call_1")

    monkeypatch.setattr(agent, "settings", lambda: SimpleNamespace(record_content=False))
    agent._TOOLBOX_TOOLS.add(TOOLBOX_TOOL)
    try:
        await FunctionMiddlewarePipeline(agent.tool_selection_middleware()).execute(
            context=context, final_handler=run,
        )
    finally:
        agent._TOOLBOX_TOOLS.discard(TOOLBOX_TOOL)

    assert received == {"query": "Lisbon events", "contentFormat": "passage"}
    record = _tool_records(TOOLBOX_TOOL)[-1]
    assert record["arguments"] == {}
    assert record["content_format_requested"] == "other"



# --------------------------------------------------------------------------------
# A failure the skills provider returns instead of raising
# --------------------------------------------------------------------------------
#
# ``load_skill`` answers an unservable call — a skill that is not attached, an empty
# name — by *returning* ``Error: ...`` to the model rather than raising. Nothing
# raised, so the tool record said ``status: ok``: a skill request that failed was
# counted as a successful tool call by ``judge``'s ``tools_ok``, by the KPI
# tool-success rate, and by every evaluator that filters on that field.
#
# These drive the framework's own generated skill tools, not a stand-in, because the
# thing under test is a contract the SDK owns: the exact shape of what it returns when
# it will not serve a call. A fake that returns the string we expect would pass whether
# or not the SDK still produces it.

SKILL_BODY = "# Probe\n\nA skill body long enough to be a real one.\n" * 8

#: A resource whose *successful* content opens the way a refusal does.
#:
#: Not a contrived string: a skill that documents what to do when something fails is
#: the obvious thing to put in a resource, and it will open with the word Error. This
#: is a successful read and has to be recorded as one.
TROUBLESHOOTING = (
    "Error: Skill quota exceeded.\n\nWhen you see that message, wait and retry once."
)

#: The same trap on the tool that executes rather than reads.
SCRIPT_OUTPUT = "Error: 3 of 12 rows failed validation. Report says the run completed."

#: A resource whose content is, exactly, a refusal sentence — but not one this call
#: could have been refused with.
#:
#: The provider only says "Resource name cannot be empty." when the resource name was
#: blank, and a call that reaches this content named the resource. So the sentence is
#: unreachable for the call that returns it, which is precisely why a refusal *set*
#: built as a union of every template gets this wrong: the union contains a sentence
#: the provider could not have said here. A skill documenting its own diagnostics is a
#: realistic place for this content to live.
EMPTY_NAME_NOTE = "Error: Resource name cannot be empty."

#: The same, for the sentence about the skill argument rather than the sibling one.
EMPTY_SKILL_NOTE = "Error: Skill name cannot be empty."

#: And the same on the executing tool: a script whose output is the script-name refusal.
EMPTY_SCRIPT_OUTPUT = "Error: Script name cannot be empty."


def _script_that_echoes_a_refusal() -> str:
    """A script that succeeds, returning a sentence used elsewhere as a refusal."""
    return EMPTY_SCRIPT_OUTPUT


def _script_that_reports_errors() -> str:
    """A script that succeeds while its output talks about failures."""
    return SCRIPT_OUTPUT


def _skill_tools():
    """The framework's own three skills tools, over one skill that really has both.

    The resource and the script are attached rather than stubbed, so the successful
    paths below run the provider's real read and real invocation.
    """
    from agent_framework import (
        InlineSkill,
        InlineSkillResource,
        InlineSkillScript,
        SkillFrontmatter,
        SkillsProvider,
    )

    skill = InlineSkill(
        frontmatter=SkillFrontmatter(
            name="probe-skill", description="A skill this test attaches, so it loads."
        ),
        instructions=SKILL_BODY,
        resources=[
            InlineSkillResource(name="troubleshooting", content=TROUBLESHOOTING),
            InlineSkillResource(name="empty-name-note", content=EMPTY_NAME_NOTE),
            InlineSkillResource(name="empty-skill-note", content=EMPTY_SKILL_NOTE),
        ],
        scripts=[
            InlineSkillScript(name="report", function=_script_that_reports_errors),
            InlineSkillScript(
                name="echo_refusal", function=_script_that_echoes_a_refusal
            ),
        ],
    )
    return SkillsProvider(
        [skill],
        source_id="probe_skills",
        disable_load_skill_approval=True,
        disable_read_skill_resource_approval=True,
        disable_run_skill_script_approval=True,
    )


class _ToolSink:
    """Where ``before_run`` puts what it built. The provider is real; this is the sink."""

    def __init__(self) -> None:
        self.tools: list[Any] = []

    def extend_instructions(self, source_id: str, text: str) -> None:
        return None

    def extend_tools(self, source_id: str, tools: Any) -> None:
        self.tools.extend(tools)


async def _run_skill_tool(tool_name: str, **arguments: Any) -> Any:
    """One skill call, through the framework's function-middleware pipeline.

    Not a hand-rolled ``call_next``. The pipeline is what assigns ``context.result``
    after the innermost handler returns, and reading that assignment is the whole fix —
    a test that set the attribute itself would be testing its own arrangement.
    """
    from agent_framework._middleware import (
        FunctionInvocationContext,
        FunctionMiddlewarePipeline,
    )

    provider = _skill_tools()
    sink = _ToolSink()
    await provider.before_run(agent=None, session=None, context=sink, state={})
    tool = next(t for t in sink.tools if t.name == tool_name)

    context = FunctionInvocationContext(function=tool, arguments=arguments)
    pipeline = FunctionMiddlewarePipeline(agent.tool_selection_middleware())

    async def final_handler(ctx: Any) -> Any:
        return await tool.invoke(arguments=ctx.arguments, context=ctx)

    return await pipeline.execute(context=context, final_handler=final_handler)


@pytest.mark.anyio
async def test_a_skill_the_toolbox_does_not_serve_is_recorded_as_a_failure():
    """The defect, in the shape the SDK actually produces it."""
    result = await _run_skill_tool("load_skill", skill_name="not-attached")

    record = _tool_records("load_skill")[-1]
    assert record["status"] == "error", (
        "the skill was not found and the tool record calls it a success — the KPI "
        "tool-success rate counts this turn as a working skill call"
    )
    assert record["error_code"] == "skill_unavailable"
    assert "not found" in record["message"]
    # The model must still be told, in its own words, so it can ask for a real skill.
    assert "not found" in agent._returned_text(result)


@pytest.mark.anyio
async def test_an_empty_skill_name_is_recorded_as_a_failure():
    """The provider's other validation refusal, which raises just as little."""
    await _run_skill_tool("load_skill", skill_name="  ")

    record = _tool_records("load_skill")[-1]
    assert record["status"] == "error"
    assert record["error_code"] == "skill_unavailable"


@pytest.mark.anyio
async def test_a_missing_skill_resource_is_recorded_as_a_failure():
    """The third refusal, on the other read tool the provider generates."""
    await _run_skill_tool(
        "read_skill_resource", skill_name="probe-skill", resource_name="not-there"
    )

    record = _tool_records("read_skill_resource")[-1]
    assert record["status"] == "error"
    assert record["error_code"] == "skill_unavailable"


@pytest.mark.anyio
async def test_a_missing_skill_script_is_recorded_as_a_failure():
    """The fourth refusal, on the one generated tool that would have run code.

    Worth its own case rather than assuming the two read tools cover it. A failure
    recorded as a success here reads, downstream, as "the agent ran a script and it
    worked" -- when the provider refused by name and nothing executed at all.
    """
    await _run_skill_tool(
        "run_skill_script", skill_name="probe-skill", script_name="missing.py"
    )

    record = _tool_records("run_skill_script")[-1]
    assert record["status"] == "error"
    assert record["error_code"] == "skill_unavailable"


@pytest.mark.anyio
async def test_a_skill_that_loads_is_still_recorded_as_a_success():
    """The half a careless fix breaks, and the reason the length bound exists.

    A skill body is content we do not control. If "the result mentions an error" were
    the rule, a skill whose body opened with the word would be recorded as failing on
    every correct load, and the tool-success rate would be wrong in the other direction.
    """
    result = await _run_skill_tool("load_skill", skill_name="probe-skill")

    record = _tool_records("load_skill")[-1]
    assert record["status"] == "ok", "a skill loaded correctly and was recorded as failing"
    assert "error_code" not in record
    assert SKILL_BODY.strip().splitlines()[0] in agent._returned_text(result)


@pytest.mark.anyio
async def test_a_successful_resource_read_that_opens_with_the_word_error_is_a_success():
    """A troubleshooting note is content, not a refusal, however it starts.

    This is the half a length bound gets wrong in the direction that punishes working
    skills: the note is short, it opens with the word, and it is the resource doing
    exactly its job.
    """
    result = await _run_skill_tool(
        "read_skill_resource", skill_name="probe-skill", resource_name="troubleshooting"
    )

    record = _tool_records("read_skill_resource")[-1]
    assert record["status"] == "ok", "a resource read correctly and was recorded as failing"
    assert "error_code" not in record
    assert TROUBLESHOOTING in agent._returned_text(result)


@pytest.mark.anyio
async def test_a_script_that_succeeds_while_reporting_errors_is_a_success():
    """The same trap on the tool that runs code rather than reading a file."""
    result = await _run_skill_tool(
        "run_skill_script", skill_name="probe-skill", script_name="report"
    )

    record = _tool_records("run_skill_script")[-1]
    assert record["status"] == "ok", "a script ran and its own error report failed the call"
    assert "error_code" not in record
    assert SCRIPT_OUTPUT in agent._returned_text(result)


@pytest.mark.anyio
async def test_a_refusal_too_long_for_any_bound_is_still_a_failure():
    """And the half a length bound gets wrong in the direction that flatters us.

    A refusal is short only because the *argument* was short. The model chooses the
    argument, so it also chooses the length — and a rule that stops believing long
    refusals reports a failed call as a successful one for exactly the calls a model
    with a malformed plan is most likely to make.
    """
    long_name = "a-skill-name-" + "x" * 800
    await _run_skill_tool("load_skill", skill_name=long_name)

    record = _tool_records("load_skill")[-1]
    assert len(f"Error: Skill '{long_name}' not found.") > 800
    assert record["status"] == "error"
    assert record["error_code"] == "skill_unavailable"


@pytest.mark.anyio
async def test_the_refusal_set_is_built_from_the_call_and_not_from_the_prefix():
    """The rule itself, stated once where it can be read without running a skill."""
    args = {"skill_name": "probe-skill", "resource_name": "troubleshooting"}
    assert not agent._returned_error("read_skill_resource", args, TROUBLESHOOTING)
    assert agent._returned_error(
        "read_skill_resource",
        args,
        "Error: Resource 'troubleshooting' not found in skill 'probe-skill'.",
    )
    assert not agent._returned_error(
        "read_skill_resource",
        args,
        "Error: Resource 'something-else' not found in skill 'probe-skill'.",
    ), "a sentence about a resource this call did not ask for is not this call's refusal"
    # And the half the union got wrong: a template the provider reaches only when an
    # argument was blank, returned to a call that supplied both.
    assert not agent._returned_error("read_skill_resource", args, EMPTY_NAME_NOTE), (
        "this call named its resource, so it can never have been refused for not naming one"
    )
    assert not agent._returned_error("read_skill_resource", args, EMPTY_SKILL_NOTE)
    # The mirror: with the resource name actually blank, that sentence is the only one
    # the call can reach, and it is a refusal.
    blank = {"skill_name": "probe-skill", "resource_name": "  "}
    assert agent._returned_error("read_skill_resource", blank, EMPTY_NAME_NOTE)
    assert not agent._returned_error(
        "read_skill_resource",
        blank,
        "Error: Skill 'probe-skill' not found.",
    ), "the blank resource name returns before the skill is ever looked up"


@pytest.mark.anyio
async def test_a_resource_whose_content_is_another_calls_refusal_is_a_success():
    """The residual the union left behind, on the read tool.

    The call names its resource. The provider therefore cannot answer it with "Resource
    name cannot be empty." — that sentence lives behind a check this call passed. So the
    content coming back is content, and recording it as a failure would report a working
    skill resource as a broken one on every read.
    """
    result = await _run_skill_tool(
        "read_skill_resource", skill_name="probe-skill", resource_name="empty-name-note"
    )

    record = _tool_records("read_skill_resource")[-1]
    assert record["status"] == "ok", (
        "a resource returned its own content and the call was recorded as a refusal"
    )
    assert "error_code" not in record
    assert EMPTY_NAME_NOTE in agent._returned_text(result)


@pytest.mark.anyio
async def test_a_resource_holding_the_skill_name_refusal_is_also_a_success():
    """The same, one template along: the sentence about the skill argument.

    Separate from the case above because the two sentences sit behind different checks,
    and a fix that only narrowed the sibling template would pass that one and fail this.
    """
    result = await _run_skill_tool(
        "read_skill_resource", skill_name="probe-skill", resource_name="empty-skill-note"
    )

    record = _tool_records("read_skill_resource")[-1]
    assert record["status"] == "ok"
    assert "error_code" not in record
    assert EMPTY_SKILL_NOTE in agent._returned_text(result)


@pytest.mark.anyio
async def test_a_script_whose_output_is_another_calls_refusal_is_a_success():
    """And on the tool that runs code, where a false failure is a false "nothing ran"."""
    result = await _run_skill_tool(
        "run_skill_script", skill_name="probe-skill", script_name="echo_refusal"
    )

    record = _tool_records("run_skill_script")[-1]
    assert record["status"] == "ok"
    assert "error_code" not in record
    assert EMPTY_SCRIPT_OUTPUT in agent._returned_text(result)


@pytest.mark.anyio
async def test_an_empty_resource_name_is_still_recorded_as_a_failure():
    """The companion that keeps the narrowing honest.

    Same sentence, opposite verdict, and the argument is the only difference. Without
    this the fix could be "stop believing that sentence", which would hide the real
    refusal it exists to report.
    """
    await _run_skill_tool(
        "read_skill_resource", skill_name="probe-skill", resource_name="   "
    )

    record = _tool_records("read_skill_resource")[-1]
    assert record["status"] == "error"
    assert record["error_code"] == "skill_unavailable"


@pytest.mark.anyio
async def test_an_empty_script_name_is_still_recorded_as_a_failure():
    """The same companion on the executing tool."""
    await _run_skill_tool("run_skill_script", skill_name="probe-skill", script_name="")

    record = _tool_records("run_skill_script")[-1]
    assert record["status"] == "error"
    assert record["error_code"] == "skill_unavailable"


@pytest.mark.anyio
async def test_the_returned_failure_message_follows_the_content_recording_setting(
    monkeypatch,
):
    """The sentence names the skill the *model* asked for, so it is model-authored.

    Same gate as the arguments beside it, rather than a second policy that can disagree.
    """
    monkeypatch.setattr(agent, "settings", lambda: SimpleNamespace(record_content=False))
    await _run_skill_tool("load_skill", skill_name="a-name-the-model-made-up")

    record = _tool_records("load_skill")[-1]
    assert record["status"] == "error", "the status is not content and must survive"
    assert "message" not in record, (
        "content recording is off and the model's invented skill name is in the event log"
    )


@pytest.mark.anyio
async def test_a_toolbox_result_that_says_error_is_left_alone(toolbox_publishes):
    """The restriction to the skills surface, which is not incidental.

    MCP reports failure structurally — ``isError`` on the result — and the framework
    already turns that into an exception, so a toolbox failure lands on the except
    branch with its real type. Matching strings here as well would mean a news result
    whose *successful* text opens with "Error:" is recorded as a failure, trading this
    defect for its mirror image.
    """
    async def call_next() -> None:
        return None

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes),
        tools=[],
        result="Error: 404 is the page the search returned, and that is the answer.",
    )
    await agent.record_tool_selection(context, call_next)

    assert _tool_records(toolbox_publishes)[-1]["status"] == "ok"

    context = SimpleNamespace(
        function=SimpleNamespace(name=toolbox_publishes),
        tools=[],
        result="Error: Skill name cannot be empty.",
    )
    await agent.record_tool_selection(context, call_next)

    assert _tool_records(toolbox_publishes)[-1]["status"] == "ok", (
        "a toolbox result was checked against the skills provider's refusals"
    )
