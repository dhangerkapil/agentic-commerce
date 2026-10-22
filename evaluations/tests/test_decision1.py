"""The same offline Decision-1 contracts must hold in both independently packaged apps."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from azure.core.credentials import AccessToken

QUESTIONS = {
    "route": {"type": "choice", "instructions": "Choose a route.", "criteria": {"offers": "Search", "coordinator": "Clarify"}},
    "fit": {"type": "score", "instructions": "Rate fit.", "criteria": ["Poor", "Fair", "Good", "Very good", "Excellent"]},
    "safe": {"type": "noul", "instructions": "Is it read-only?"},
}


def response():
    return {
        "model": "microsoft-decision-1",
        "answers": {
            "route": {"type": "choice", "choice": "offers", "confidence": 0.42,
                      "probabilities": {"offers": 0.9, "coordinator": 0.1}},
            "fit": {"type": "score", "score": 2.8,
                    "probabilities": {"0": 0.0, "1": 0.1, "2": 0.2, "3": 0.5, "4": 0.2}},
            "safe": {"type": "noul", "noul": 0.99},
        },
        "usage": {"input_tokens": 200, "output_tokens": 3},
    }


@pytest.fixture(params=["shopping", "travel"])
def app(request, monkeypatch, tmp_path):
    prefix = request.param
    monkeypatch.setenv("AC_OFFLINE", "1")
    monkeypatch.setenv("AC_FORCE_MEMORY_STORE", "1")
    monkeypatch.setenv("AC_ENV", "test")
    monkeypatch.setenv("AC_AUTH_MODE", "demo")
    monkeypatch.setenv("AC_AUTH_ALLOW_DEMO", "1")
    monkeypatch.setenv("AC_TELEMETRY_DIR", str(tmp_path / prefix))
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    monkeypatch.setenv("COSMOS_ENDPOINT", "")
    modules = SimpleNamespace(prefix=prefix)
    for name in ("config", "decision", "activity", "telemetry", "offercache", "store", "policy", "orchestration", "agent", "planner", "outcome"):
        setattr(modules, name, importlib.import_module(f"{prefix}_concierge.{name}"))
    modules.config.reset_settings()
    modules.planner.reset_concierge()
    modules.telemetry._event_log = None
    modules.telemetry._recent.clear()
    modules.telemetry.bind_session("decision-test-session", "synthetic-user", "decision-test-turn")
    modules.store.set_current_user("synthetic-user")
    modules.store.reset_backend()
    modules.offercache.reset()
    modules.policy.note_turn_message("Compare two options; do not purchase or book anything.")
    yield modules
    modules.store.reset_backend()
    modules.offercache.reset()
    modules.config.reset_settings()
    modules.planner.reset_concierge()
    modules.telemetry._event_log = None
    modules.telemetry._recent.clear()


def configuration(app, **changes):
    return replace(
        app.config.settings(), decision_enabled=True, multi_agent=True,
        decision_endpoint="https://fixture.services.ai.azure.com",
        decision_deployment=f"fixture-{app.prefix}-decision",
        **changes,
    )


class Credential:
    def __init__(self):
        self.calls = 0

    async def get_token(self, *scopes, **kwargs):
        assert scopes == ("https://cognitiveservices.azure.com/.default",)
        self.calls += 1
        return AccessToken("synthetic-not-a-real-token", 4_000_000_000)

    async def close(self):
        pass


def test_exact_typed_contract_and_probability_not_confidence(app):
    answers = app.decision.read_answers(response(), QUESTIONS)
    assert answers["route"]["probability"] == 0.9
    assert answers["route"]["margin"] == pytest.approx(0.8)
    assert answers["fit"]["score"] == 2.8
    assert answers["safe"]["noul"] == 0.99
    assert "confidence" not in answers["route"]


@pytest.mark.parametrize("case", [
    "model", "answers", "extra_answer", "wrong_type", "unknown_choice", "missing_probability",
    "unnormalized", "nonmax_choice", "boolean", "nan", "infinite", "negative", "over_one", "score",
])
def test_malformed_decisions_refuse(app, case):
    payload = response()
    if case == "model": payload["model"] = "unrelated-model"
    elif case == "answers": payload["answers"] = []
    elif case == "extra_answer": payload["answers"]["extra"] = {}
    elif case == "wrong_type": payload["answers"]["route"]["type"] = "score"
    elif case == "unknown_choice": payload["answers"]["route"]["choice"] = "orders"
    elif case == "missing_probability": del payload["answers"]["route"]["probabilities"]["coordinator"]
    elif case == "unnormalized": payload["answers"]["route"]["probabilities"]["offers"] = 0.8
    elif case == "nonmax_choice": payload["answers"]["route"]["choice"] = "coordinator"
    elif case == "score": payload["answers"]["fit"]["score"] = 4
    else:
        payload["answers"]["safe"]["noul"] = {
            "boolean": True, "nan": float("nan"), "infinite": float("inf"), "negative": -0.1, "over_one": 1.1,
        }[case]
    with pytest.raises(app.decision.DecisionError):
        app.decision.read_answers(payload, QUESTIONS)


def test_oversized_integer_probability_refuses(app):
    payload = response()
    payload["answers"]["safe"]["noul"] = 10 ** 400
    with pytest.raises(app.decision.DecisionError):
        app.decision.read_answers(payload, QUESTIONS)


@pytest.mark.parametrize("endpoint", [
    "http://fixture.services.ai.azure.com", "https://untrusted.example",
    "https://fixture.services.ai.azure.com/api/projects/p",
    "https://fixture.services.ai.azure.com/providers/microsoft/v1/systemone/other",
    "https://fixture.services.ai.azure.com/providers/microsoft/v1/systemone?key=invalid",
    "https://fixture.services.ai.azure.com/providers/microsoft/v1/systemone#fragment",
    "https://fixture.services.ai.azure.com:444/providers/microsoft/v1/systemone",
    "https://user:secret@fixture.services.ai.azure.com", "https://fixture.services.ai.azure.com?x=y",
])
def test_endpoint_refuses_unapproved_origins_or_project_paths(app, endpoint):
    with pytest.raises(app.decision.DecisionError):
        app.decision.endpoint_url(endpoint)


@pytest.mark.parametrize("endpoint_suffix", [
    "", "/", "/providers/microsoft/v1/systemone", "/providers/microsoft/v1/systemone/",
])
async def test_http_contract_usage_and_public_activity(app, endpoint_suffix):
    requests = []
    def transport(request):
        requests.append(request)
        return httpx.Response(200, json=response())
    credential = Credential()
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        cfg = replace(
            configuration(app),
            decision_endpoint="https://fixture.services.ai.azure.com" + endpoint_suffix,
        )
        client = app.decision.DecisionClient(cfg, credential, http)
        await client.ask({"request": "synthetic"}, QUESTIONS, purpose="contract")
    assert len(requests) == credential.calls == 1
    assert requests[0].headers["Authorization"] == "Bearer synthetic-not-a-real-token"
    assert requests[0].url.path == "/providers/microsoft/v1/systemone"
    assert json.loads(requests[0].content)["model"] == f"fixture-{app.prefix}-decision"
    records = app.telemetry.turn_events("decision-test-turn", owner="synthetic-user")
    model = next(item for item in records if item["kind"] == "model")
    assert model["completion_tokens"] == 3
    assert model["cost_usd_estimated"] == pytest.approx(0.000008, abs=1e-9)
    public = [app.activity.public_event(item) for item in records if item["name"] == "decision_made"]
    assert len(public) == 3
    assert public[0]["probability"] == 0.9
    assert public[1]["score"] == 2.8 and public[2]["noul"] == 0.99
    # The browser learns which model decided, never the deployment it ran on.
    assert all(item["model"] == "Microsoft Decision-1" for item in public)
    assert f"fixture-{app.prefix}-decision" not in json.dumps(public)
    assert "synthetic-not-a-real-token" not in json.dumps(records)


@pytest.mark.parametrize("status", [400, 401, 403, 422, 429, 503])
async def test_http_errors_never_retry(app, status):
    calls = []
    def transport(request):
        calls.append(request)
        return httpx.Response(status, json={"error": "synthetic"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        client = app.decision.DecisionClient(configuration(app), Credential(), http)
        with pytest.raises(app.decision.DecisionError, match=f"decision_http_{status}"):
            await client.ask("synthetic", QUESTIONS, purpose="contract")
    assert len(calls) == 1


async def test_size_limits_refuse_before_inference_and_after_bounded_read(app):
    credential = Credential()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"x" * (app.decision.MAX_RESPONSE_BYTES + 1)),
    )) as http:
        client = app.decision.DecisionClient(configuration(app), credential, http)
        with pytest.raises(app.decision.DecisionError, match="request_too_large"):
            await client.ask("x" * app.decision.MAX_REQUEST_BYTES, QUESTIONS, purpose="contract")
        assert credential.calls == 0
        with pytest.raises(app.decision.DecisionError, match="response_too_large"):
            await client.ask("synthetic", QUESTIONS, purpose="contract")
    assert credential.calls == 1


async def test_timeout_and_caller_cancellation(app):
    entered, ended = asyncio.Event(), asyncio.Event()
    class WaitingCredential(Credential):
        async def get_token(self, *scopes, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(10)
            finally:
                ended.set()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: pytest.fail("No HTTP expected"))) as http:
        client = app.decision.DecisionClient(configuration(app, decision_timeout_s=0.05), WaitingCredential(), http)
        started = time.perf_counter()
        with pytest.raises(app.decision.DecisionError, match="decision_timeout"):
            await client.ask("synthetic", QUESTIONS, purpose="contract")
        assert 0.04 <= time.perf_counter() - started < 1.0
        assert ended.is_set()
        entered.clear()
        ended.clear()
        task = asyncio.create_task(client.ask("synthetic", QUESTIONS, purpose="contract"))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ended.is_set() and task.cancelled()


async def test_missing_usage_is_unknown_not_a_zero_token_measurement(app):
    payload = response()
    del payload["usage"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))) as http:
        await app.decision.DecisionClient(configuration(app), Credential(), http).ask(
            "synthetic", QUESTIONS, purpose="contract",
        )
    records = app.telemetry.turn_events("decision-test-turn", owner="synthetic-user")
    assert not any(item["kind"] == "model" for item in records)
    assert all(item["usage_measured"] is False for item in records if item["name"] == "decision_made")


async def test_ranking_uses_only_current_owner_candidates_and_preserves_facts(app, monkeypatch):
    key = "product_id" if app.prefix == "shopping" else "offer_id"
    original = [{key: "a", "title": "A", "price_usd": 20}, {key: "b", "title": "B", "price_usd": 30}]
    await app.offercache.remember(original, kind="synthetic")
    async with httpx.AsyncClient() as http:
        client = app.decision.DecisionClient(configuration(app), Credential(), http)
        ask = AsyncMock(return_value={
            "candidate_0": {"type": "score", "score": 2.0, "probabilities": {"2": 1.0}},
            "candidate_1": {"type": "score", "score": 4.0, "probabilities": {"4": 1.0}},
        })
        monkeypatch.setattr(client, "ask", ask)
        ranked = await client.rank_candidates(["a", "b"])
        assert [item["candidate_id"] for item in ranked["ranked"]] == ["b", "a"]
        assert (await app.offercache.resolve("a"))["price_usd"] == 20
        assert original[0]["price_usd"] == 20
        app.telemetry.bind_session("foreign-session", "foreign-user", "foreign-turn")
        with pytest.raises(app.decision.DecisionError, match="candidate_not_shown"):
            await client.rank_candidates(["a", "b"])
        assert ask.await_count == 1


async def test_low_confidence_leaves_the_first_handoff_to_the_coordinator(app):
    """An uncertain route is advisory: the coordinator chooses, and nothing else loosens.

    Forbidding every delegation on low confidence left turns able only to ask for
    clarification, and a context-free follow-up could then never act. Mutations still pass
    their own Decision-1 action check and the deterministic consent controls.
    """
    from agent_framework import AgentContext, FunctionInvocationContext
    fake = SimpleNamespace(
        cfg=configuration(app),
        route=AsyncMock(return_value={"choice": "offers", "probability": 0.51, "margin": 0.02}),
    )
    allowed = app.orchestration.COORDINATOR_TOOLS | app.orchestration.DELEGATIONS
    scope, boundary = app.orchestration.middleware("coordinator", allowed, max_calls=10, seconds=5, decisions=fake)
    context = AgentContext(agent=SimpleNamespace(), messages=[], function_invocation_kwargs={})
    await scope.process(context, AsyncMock())
    budget = context.function_invocation_kwargs[app.orchestration.BUDGET_KEY]
    assert budget.route == app.orchestration.UNCERTAIN_ROUTE
    specialist = sorted(app.orchestration.DELEGATIONS)[-1]
    invocation = FunctionInvocationContext(
        SimpleNamespace(name=specialist), {}, kwargs={app.orchestration.BUDGET_KEY: budget},
    )
    execute = AsyncMock()
    await boundary.process(invocation, execute)
    execute.assert_awaited_once()
    assert budget.first_delegation == specialist.removeprefix("delegate_")


async def test_a_confident_coordinator_route_still_cannot_delegate(app):
    from agent_framework import AgentContext, FunctionInvocationContext
    fake = SimpleNamespace(
        cfg=configuration(app),
        route=AsyncMock(return_value={"choice": "coordinator", "probability": 0.97, "margin": 0.9}),
    )
    allowed = app.orchestration.COORDINATOR_TOOLS | app.orchestration.DELEGATIONS
    scope, boundary = app.orchestration.middleware("coordinator", allowed, max_calls=10, seconds=5, decisions=fake)
    context = AgentContext(agent=SimpleNamespace(), messages=[], function_invocation_kwargs={})
    await scope.process(context, AsyncMock())
    budget = context.function_invocation_kwargs[app.orchestration.BUDGET_KEY]
    assert budget.route == "coordinator"
    invocation = FunctionInvocationContext(
        SimpleNamespace(name="delegate_offers"), {}, kwargs={app.orchestration.BUDGET_KEY: budget},
    )
    execute = AsyncMock()
    with pytest.raises(app.orchestration.OrchestrationRefused):
        await boundary.process(invocation, execute)
    execute.assert_not_awaited()


async def test_rejected_action_never_calls_the_domain_tool(app):
    from agent_framework import FunctionInvocationContext
    role = "orders" if app.prefix == "shopping" else "booking"
    name = "confirm_checkout" if app.prefix == "shopping" else "confirm_booking"
    budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, ("synthetic-user", "decision-test-session", "decision-test-turn"))
    fake = SimpleNamespace(cfg=configuration(app), verify=AsyncMock(side_effect=app.decision.DecisionError("rejected")))
    boundary = app.orchestration.middleware(role, frozenset({name}), max_calls=10, seconds=5, decisions=fake)[1]
    invocation = FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={app.orchestration.BUDGET_KEY: budget})
    execute = AsyncMock()
    with pytest.raises(app.decision.DecisionError):
        await boundary.process(invocation, execute)
    execute.assert_not_awaited()
    fake.verify.assert_awaited_once()


async def test_decision_startup_does_not_fall_back_to_offline(app, monkeypatch):
    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("AC_DECISION_ENABLED", "1")
    app.config.reset_settings()
    monkeypatch.setattr(app.agent, "build_agent", AsyncMock(side_effect=RuntimeError("synthetic build failure")))
    with pytest.raises(RuntimeError, match="synthetic build failure"):
        await app.planner.concierge()
    assert app.planner._concierge is None


def test_all_domain_tools_have_one_specialist(app):
    parts = app.orchestration.partition(app.agent.build_tools())
    names = [tool.name for tools in parts.values() for tool in tools]
    assert len(names) == len(set(names)) == (24 if app.prefix == "shopping" else 20)
    assert len(app.orchestration.SPECIALISTS) == 4


@pytest.mark.parametrize("endpoint", [None, [], "https://fixture.services.ai.azure.com:bad", "https://["])
def test_invalid_endpoint_syntax_has_a_safe_refusal(app, endpoint):
    with pytest.raises(app.decision.DecisionError, match="invalid_decision_endpoint"):
        app.decision.endpoint_url(endpoint)


@pytest.mark.parametrize("change", [
    {"decision_max_calls": 0}, {"decision_max_calls": 17}, {"decision_max_calls": True},
    {"decision_max_calls": 1.5}, {"decision_timeout_s": True}, {"decision_timeout_s": float("inf")},
    {"decision_min_probability": True}, {"decision_min_margin": False},
])
async def test_invalid_decision_configuration_refuses(app, change):
    async with httpx.AsyncClient() as http:
        with pytest.raises(app.decision.DecisionError):
            app.decision.DecisionClient(configuration(app, **change), Credential(), http)


@pytest.mark.parametrize("name,value", [
    ("AC_DECISION_MAX_CALLS", "1.5"), ("AC_DECISION_MAX_CALLS", "0"),
    ("AC_DECISION_TIMEOUT_S", "bad"), ("AC_DECISION_MIN_PROBABILITY", "nan"),
    ("AC_DECISION_MIN_MARGIN", "inf"),
    ("AC_DECISION_ENABLED", "maybe"),
])
def test_invalid_decision_environment_never_silently_defaults(app, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    app.config.reset_settings()
    with pytest.raises(ValueError, match=name):
        app.config.settings()


@pytest.mark.parametrize("values", [None, "ab", [], ["a", "a"], {"a": 1, "b": 2}])
async def test_invalid_candidate_containers_refuse_without_authentication(app, values):
    credential = Credential()
    async with httpx.AsyncClient() as http:
        client = app.decision.DecisionClient(configuration(app), credential, http)
        with pytest.raises(app.decision.DecisionError, match="rank_requires"):
            await client.rank_candidates(values)
    assert credential.calls == 0


async def test_credential_failure_is_explicit_and_never_retried(app):
    from azure.core.exceptions import ClientAuthenticationError
    credential = Credential()
    credential.get_token = AsyncMock(side_effect=ClientAuthenticationError("synthetic credential refusal"))
    requests = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: requests.append(request))) as http:
        client = app.decision.DecisionClient(configuration(app), credential, http)
        with pytest.raises(app.decision.DecisionError, match="decision_credential_error"):
            await client.ask("synthetic", QUESTIONS, purpose="contract")
    credential.get_token.assert_awaited_once()
    assert not requests


async def test_decision_state_redacts_user_text_and_pydantic_arguments(app):
    from pydantic import BaseModel
    class Arguments(BaseModel):
        note: str
        password: str
    requests = []
    def transport(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "model": "microsoft-decision-1",
            "answers": {"appropriate": {"type": "noul", "noul": 0.99}},
        })
    app.policy.note_turn_message("My email is synthetic@example.invalid and card 4111 1111 1111 1111.")
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        client = app.decision.DecisionClient(configuration(app), Credential(), http)
        await client.verify("synthetic", "synthetic_action", Arguments(
            note="Contact synthetic@example.invalid", password="synthetic-secret",
        ), [])
    state = requests[0]["state"]
    assert "4111" not in state["request"] and "synthetic@example" not in state["request"]
    assert state["arguments"] == {"note": "Contact [email]", "password": "[redacted]"}


async def test_invalid_state_refuses_before_authentication(app):
    credential = Credential()
    async with httpx.AsyncClient() as http:
        client = app.decision.DecisionClient(configuration(app), credential, http)
        with pytest.raises(app.decision.DecisionError, match="invalid_decision_state"):
            await client.ask({"value": object()}, QUESTIONS, purpose="contract")
    assert credential.calls == 0


async def test_failed_action_halts_later_tools_and_model_calls(app):
    from agent_framework import AgentContext, ChatContext, FunctionInvocationContext
    role = "orders" if app.prefix == "shopping" else "booking"
    name = "confirm_checkout" if app.prefix == "shopping" else "confirm_booking"
    budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, (
        "synthetic-user", "decision-test-session", "decision-test-turn",
    ))
    fake = SimpleNamespace(cfg=configuration(app), verify=AsyncMock(side_effect=app.decision.DecisionError("rejected")))
    scope, boundary = app.orchestration.middleware(role, frozenset({name}), max_calls=10, seconds=5, decisions=fake)
    scoped = AgentContext(agent=SimpleNamespace(), messages=[], function_invocation_kwargs={
        app.orchestration.BUDGET_KEY: budget,
    })
    await scope.process(scoped, AsyncMock())
    chat = scoped.client_kwargs["middleware"][0]
    invocation = FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={app.orchestration.BUDGET_KEY: budget})
    execute = AsyncMock()
    with pytest.raises(app.decision.DecisionError):
        await boundary.process(invocation, execute)
    assert budget.halted
    with pytest.raises(app.orchestration.OrchestrationRefused, match="stopped"):
        await boundary.process(invocation, execute)
    context = ChatContext(client=SimpleNamespace(), messages=[], options={}, function_invocation_kwargs={
        app.orchestration.BUDGET_KEY: budget,
    })
    with pytest.raises(app.orchestration.OrchestrationRefused, match="stopped"):
        await chat.process(context, execute)
    execute.assert_not_awaited()
    fake.verify.assert_awaited_once()


async def test_shared_decision_budget_stops_before_extra_request(app):
    from agent_framework import FunctionInvocationContext
    name = "remember_preference"
    budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, (
        "synthetic-user", "decision-test-session", "decision-test-turn",
    ), decision_calls=1)
    fake = SimpleNamespace(cfg=configuration(app, decision_max_calls=1), verify=AsyncMock())
    boundary = app.orchestration.middleware("coordinator", frozenset({name}), max_calls=10, seconds=5, decisions=fake)[1]
    invocation = FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={app.orchestration.BUDGET_KEY: budget})
    execute = AsyncMock()
    with pytest.raises(app.orchestration.OrchestrationRefused, match="decision budget"):
        await boundary.process(invocation, execute)
    execute.assert_not_awaited()
    fake.verify.assert_not_awaited()
    assert budget.halted and budget.decision_calls == 1


def draft_tools(app):
    return (
        ("cart_pricing", "add_to_cart", "carts", "cartId") if app.prefix == "shopping"
        else ("itinerary", "add_to_itinerary", "itineraries", "itineraryId")
    )


async def test_a_write_refreshes_the_facts_for_the_next_action_check(app):
    from agent_framework import FunctionInvocationContext
    role, name, container, key = draft_tools(app)
    stale = {"commerce_status": None, "pending_confirmation": False}
    budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, (
        "synthetic-user", "decision-test-session", "decision-test-turn",
    ), facts=dict(stale))
    fake = SimpleNamespace(cfg=configuration(app), verify=AsyncMock())
    boundary = app.orchestration.middleware(role, frozenset({name}), max_calls=10, seconds=5, decisions=fake)[1]

    async def write():
        await app.store.upsert(container, {
            "id": "synthetic-commerce", "userId": "synthetic-user", "sessionId": "decision-test-session",
            "status": "draft", "updatedAt": "2026-10-01",
        })
        # A hold prepared in this same turn is never consent for a later step of it.
        await app.store.upsert("confirmations", {
            "id": "synthetic-same-turn-hold", key: "synthetic-commerce", "userId": "synthetic-user",
            "sessionId": "decision-test-session", "turnId": "decision-test-turn", "status": "pending",
            "expiresAt": time.time() + 60, "createdAt": time.time(),
        })

    for _ in range(2):
        invocation = FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={app.orchestration.BUDGET_KEY: budget})
        await boundary.process(invocation, AsyncMock(side_effect=write))
    first, second = (call.args[4] for call in fake.verify.await_args_list)
    assert first == stale
    assert second == {"commerce_status": "draft", "pending_confirmation": False}
    assert budget.completed == [name, name] and budget.facts_stale and not budget.halted


async def test_a_failed_facts_refresh_stops_the_next_write(app, monkeypatch):
    from agent_framework import FunctionInvocationContext
    role, name, _, _ = draft_tools(app)
    budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, (
        "synthetic-user", "decision-test-session", "decision-test-turn",
    ))
    fake = SimpleNamespace(cfg=configuration(app), verify=AsyncMock())
    boundary = app.orchestration.middleware(role, frozenset({name}), max_calls=10, seconds=5, decisions=fake)[1]

    def invocation():
        return FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={app.orchestration.BUDGET_KEY: budget})

    await boundary.process(invocation(), AsyncMock())
    monkeypatch.setattr(app.orchestration, "routing_facts", AsyncMock(side_effect=RuntimeError("store unavailable")))
    execute = AsyncMock()
    with pytest.raises(RuntimeError, match="store unavailable"):
        await boundary.process(invocation(), execute)
    execute.assert_not_awaited()
    fake.verify.assert_awaited_once()
    assert budget.halted and budget.reconciliation_required


def commerce(app):
    """Each app's draft, its committed record and how a reply names them."""
    if app.prefix == "shopping":
        from shopping_concierge.tools.checkout import order_document_id
        return SimpleNamespace(
            draft="carts", draft_key="cartId", draft_id="synthetic-cart", ledger="orders",
            ledger_id=order_document_id("synthetic-cart"), reference_key="orderReference",
            total_key="orderTotalUsd", reference="ORD-SYNTH1", commit="confirm_checkout",
            write="add_to_cart", failed="remove_from_cart", nothing="No order was placed.",
            result_field="order", noun="order",
        )
    from travel_concierge.tools.booking import booking_document_id
    return SimpleNamespace(
        draft="itineraries", draft_key="itineraryId", draft_id="synthetic-itinerary", ledger="bookings",
        ledger_id=booking_document_id("synthetic-itinerary"), reference_key="bookingReference",
        total_key="totalUsd", reference="AC-SYNTH1", commit="confirm_booking",
        write="create_itinerary", failed="remove_from_itinerary", nothing="No booking was made.",
        result_field="booking", noun="booking",
    )


async def put_draft(app, c):
    await app.store.upsert(c.draft, {
        "id": c.draft_id, "userId": "synthetic-user", "sessionId": "decision-test-session",
        "status": "draft", "updatedAt": "2026-10-22T00:00:00+00:00",
    })


async def put_committed(app, c, consent=None):
    """The document a commit writes before the steps that can still fail after it."""
    row = {
        "id": c.ledger_id, "userId": "synthetic-user", "sessionId": "decision-test-session",
        c.draft_key: c.draft_id, c.reference_key: c.reference, c.total_key: 412.8,
        "lines": [{"product_id": "synthetic"}], "placedAt": "2026-10-22T00:00:01+00:00",
        "createdAt": "2026-10-22T00:00:01+00:00", "status": "confirmed",
    }
    if consent is not None:
        row["consentRecord"] = consent
    await app.store.upsert(c.ledger, row)


OUTCOMES = {
    "not_committed": {"state": "not_committed", "attempted": False},
    "committed_now": {"state": "committed", "attempted": True, "reference": "REF-1", "total_usd": 412.8},
    "committed_earlier": {"state": "committed", "attempted": False, "reference": "REF-0"},
    "unknown": {"state": "unknown", "attempted": True},
}


@pytest.mark.parametrize("state", list(OUTCOMES))
@pytest.mark.parametrize("case", ["not_approved", "other_refusal", "no_refusal", "other_turn"])
async def test_a_decision_stop_reply_states_the_store_outcome(app, case, state):
    c = commerce(app)
    with app.telemetry.tool_call(c.write, {}):
        pass
    with app.telemetry.tool_call("search_catalog" if app.prefix == "shopping" else "search_flights", {}):
        pass
    with contextlib.suppress(RuntimeError), app.telemetry.tool_call(c.failed, {}):
        raise RuntimeError("synthetic failure")
    code = "candidate_not_shown_or_expired" if case == "other_refusal" else "decision_action_not_approved"
    if case == "other_turn":
        app.telemetry.bind_session("decision-test-session", "synthetic-user", "another-turn")
    if case != "no_refusal":
        app.telemetry.guardrail_event("decision_refused", action="blocked", detail=code)
    app.telemetry.bind_session("decision-test-session", "synthetic-user", "decision-test-turn")
    reply = app.orchestration.stopped_turn_reply(OUTCOMES[state])
    if case in ("no_refusal", "other_turn"):
        assert reply is None
        return
    assert reply.startswith(
        "A Decision-1 check stopped this turn." if case == "other_refusal"
        else "Decision-1 did not approve the next step, so I stopped."
    )
    assert f"Completed before it stopped: {c.write.replace('_', ' ')}." in reply
    assert f"Did not complete: {c.failed.replace('_', ' ')};" in reply
    assert "search" not in reply
    # Only the store's answer may deny a commitment; a missing success record never does.
    assert (c.nothing in reply) is (state == "not_committed")
    hold = state in ("committed_now", "unknown")
    assert ("don't confirm again" in reply) is hold
    assert reply.endswith(
        f"ask me to check the {c.noun} status first." if hold
        else "Tell me the next step you want and I will check it again."
    )
    if state == "committed_now":
        assert "REF-1 ($412.80)" in reply and "stands" in reply
    if state == "unknown":
        assert f"could not confirm whether a{'n' if c.noun == 'order' else ''} {c.noun}" in reply


@pytest.mark.parametrize("case", [
    "decision_stop", "unrelated_after_refusal", "partial_commit", "interrupted_commit", "ambiguous_commit",
    "plain_failure",
])
async def test_a_failed_turn_reply_comes_from_the_store(app, monkeypatch, case):
    concierge = app.planner.Concierge()
    c = commerce(app)
    await put_draft(app, c)
    if case == "partial_commit":
        await put_committed(app, c)

    async def failing(text):
        with app.telemetry.tool_call(c.write, {}):
            pass
        if case != "plain_failure":
            app.telemetry.guardrail_event("decision_refused", action="blocked", detail="decision_action_not_approved")
        if case == "interrupted_commit":
            app.telemetry.business_event(
                "decision_made", decision_purpose="action_check", step=c.commit,
                verdict="approved", noul=0.99, threshold=0.5,
            )
        if case == "partial_commit":
            # The commit wrote its document, then a later write in the same call failed.
            with contextlib.suppress(RuntimeError), app.telemetry.tool_call(c.commit, {}):
                raise RuntimeError("a write after the commit failed")
        if case == "ambiguous_commit":
            # The commit's own call failed unexpectedly and no document is visible yet.
            with app.telemetry.tool_call(c.commit, {}) as result:
                result.update(status="error", error_code="internal_error")
        if case in ("unrelated_after_refusal", "plain_failure"):
            raise RuntimeError("synthetic unrelated failure")
        raise app.orchestration.OrchestrationRefused("This turn has stopped", cause="decision_refused")

    monkeypatch.setattr(concierge, "_offline_turn", failing)
    result = await concierge.turn("Go ahead", session_id="decision-test-session", user_id="synthetic-user", turn_id="failed-turn")
    (exception,) = [r for r in app.telemetry.turn_events("failed-turn") if r.get("name") == "turn_exception"]
    correlated = case in ("decision_stop", "partial_commit", "interrupted_commit", "ambiguous_commit")
    assert (exception.get("cause") == "decision_refused") is correlated
    assert result.stop == ({"cause": "decision_refused"} if correlated else None)
    assert result.reply.startswith(
        "Decision-1 did not approve the next step" if correlated else "Something went wrong"
    )
    state = {"partial_commit": "committed", "interrupted_commit": "unknown", "ambiguous_commit": "unknown"}.get(
        case, "not_committed",
    )
    assert result.outcome["state"] == state
    assert result.outcome["attempted"] is (case in ("partial_commit", "interrupted_commit", "ambiguous_commit"))
    assert (c.nothing in result.reply) is (case == "decision_stop")
    if case == "partial_commit":
        stored = getattr(result, c.result_field)
        assert stored["reconciled"] is True and stored[f"{c.noun}_reference"] == c.reference
        assert c.reference in result.reply and "don't confirm again" in result.reply
    if case in ("interrupted_commit", "ambiguous_commit"):
        assert "could not confirm whether" in result.reply and "don't confirm again" in result.reply
        assert getattr(result, c.result_field) is None
    if case in ("unrelated_after_refusal", "plain_failure"):
        assert "confirm again" not in result.reply


#: How each kind of confirmation result settles, with no order or booking visible.
SETTLING = {
    "nothing_started": ([], False, True, "not_committed"),
    "succeeded": ([("tool", "ok", None)], True, True, "not_committed"),
    "refused_hold_intact": ([("tool", "error", "same_turn_confirmation")], True, True, "not_committed"),
    "refused_ineligible": ([("tool", "error", "over_limit")], True, True, "not_committed"),
    "fault_before_running": ([("tool", "error", "tool_unavailable")], True, True, "not_committed"),
    "unexpected_error": ([("tool", "error", "internal_error")], True, False, "unknown"),
    "exception_without_code": ([("raise", None, None)], True, False, "unknown"),
    "hold_already_gone": ([("tool", "error", "unknown_confirmation")], True, False, "unknown"),
    "hold_already_used": ([("tool", "error", "already_used")], True, False, "unknown"),
    "approved_without_result": ([("approved", None, None)], True, False, "unknown"),
    "two_approved_one_result": ([("approved", None, None), ("approved", None, None), ("tool", "ok", None)],
                                True, False, "unknown"),
}


@pytest.mark.parametrize("case", list(SETTLING))
async def test_only_a_result_that_says_what_it_wrote_settles_a_confirmation(app, case):
    c = commerce(app)
    await put_draft(app, c)
    steps, started, settled, state = SETTLING[case]
    for kind, status, code in steps:
        if kind == "approved":
            app.telemetry.business_event(
                "decision_made", decision_purpose="action_check", step=c.commit,
                verdict="approved", noul=0.99, threshold=0.5,
            )
        elif kind == "raise":
            with contextlib.suppress(TimeoutError), app.telemetry.tool_call(c.commit, {}):
                raise TimeoutError("the write was submitted and no answer came back")
        else:
            with app.telemetry.tool_call(c.commit, {}) as result:
                result["status"] = status
                if code:
                    result["error_code"] = code
    assert app.outcome.commitment_steps(owner="synthetic-user") == (started, settled)
    outcome, row = await app.outcome.reconcile(session_id="decision-test-session", user_id="synthetic-user")
    assert (outcome["state"], outcome["attempted"], row) == (state, started, None)
    # A turn still running can always write, whatever its records say so far.
    running, _ = await app.outcome.reconcile(
        session_id="decision-test-session", user_id="synthetic-user", in_flight=True,
    )
    assert running["state"] == "unknown"
    # Whatever the records say, a visible order or booking is committed, and nothing is retried.
    await put_committed(app, c)
    seen, row = await app.outcome.reconcile(session_id="decision-test-session", user_id="synthetic-user")
    assert seen["state"] == "committed" and seen["reference"] == c.reference and row is not None


async def test_reconciliation_answers_unknown_in_time_when_the_store_hangs(app, monkeypatch):
    c = commerce(app)
    await put_draft(app, c)

    async def hang(*args, **kwargs):
        await asyncio.sleep(3600)

    monkeypatch.setattr(app.store, "read", hang)
    started = time.monotonic()
    late, row = await app.outcome.reconcile_within(
        0.2, session_id="decision-test-session", user_id="synthetic-user", turn_id="decision-test-turn",
    )
    assert time.monotonic() - started < 2
    assert (late["state"], row) == ("unknown", None) and "did not answer in time" in late["note"]
    spent, _ = await app.outcome.reconcile_within(0, session_id="decision-test-session", user_id="synthetic-user")
    assert spent["state"] == "unknown" and "No time was left" in spent["note"]


@pytest.mark.parametrize("case", ["turn_hangs", "turn_fails"])
def test_a_stopped_stream_answers_unknown_before_the_ingress_limit_when_the_store_hangs(app, monkeypatch, case):
    from fastapi.testclient import TestClient
    api = importlib.import_module(f"{app.prefix}_concierge.api")
    agent = importlib.import_module(f"{app.prefix}_concierge.agent")
    # Every bound scaled down a hundredfold: a 2 s "ingress limit" and a 0.3 s turn backstop.
    monkeypatch.setattr(api, "stream_timeout_s", lambda: 0.3)
    monkeypatch.setattr(api, "STREAM_CANCEL_WAIT_S", 0.1)
    monkeypatch.setattr(api, "STREAM_INGRESS_S", 2.0)
    monkeypatch.setattr(api, "STREAM_FRAME_MARGIN_S", 0.1)
    monkeypatch.setattr(api, "STREAM_RECONCILE_S", 0.5)

    async def hang(*args, **kwargs):
        await asyncio.sleep(3600)

    async def turn(*args, **kwargs):
        if case == "turn_fails":
            raise RuntimeError("synthetic failure outside the turn's own handling")
        await asyncio.sleep(3600)

    with TestClient(api.create_app()) as client:
        monkeypatch.setattr(client.app.state.concierge, "turn", turn)
        monkeypatch.setattr(app.store, "current_cart" if app.prefix == "shopping" else "current_itinerary", hang)
        started = time.monotonic()
        with client.stream(
            "POST", "/api/chat/stream", json={"message": "Yes, go ahead.", "session_id": "stream-hang"},
            headers={agent.CLIENT_USER_HEADER: "synthetic-user"},
        ) as response:
            body = response.read().decode()
        elapsed = time.monotonic() - started
    frames = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        frames.append((lines.get("event"), json.loads(lines.get("data") or "{}")))
    (error,) = [data for event, data in frames if event == "error"]
    assert error["error"] == ("timeout" if case == "turn_hangs" else "RuntimeError")
    assert error["outcome"]["state"] == "unknown" and "did not answer in time" in error["outcome"]["note"]
    assert not any(event == "done" for event, _ in frames)
    assert elapsed < 1.9, f"the last frame came {elapsed:.2f}s after the request, past the scaled ingress limit"


def _sse_frames(body):
    frames = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        frames.append((lines.get("event"), json.loads(lines.get("data") or "{}")))
    return frames


def test_a_queued_message_says_busy_within_its_deadline_and_leaves_the_running_turn_alone(app, monkeypatch):
    import threading

    from fastapi.testclient import TestClient
    api = importlib.import_module(f"{app.prefix}_concierge.api")
    agent = importlib.import_module(f"{app.prefix}_concierge.agent")
    # Scaled a hundredfold: a 2.5 s "ingress limit" and a 1.5 s turn backstop leave a queued
    # message 0.5 s (2.5 - 0.1 frame - 0.3 read - 0.1 stop - 1.5 backstop) to get the session.
    monkeypatch.setattr(api, "stream_timeout_s", lambda: 1.5)
    monkeypatch.setattr(api, "STREAM_CANCEL_WAIT_S", 0.1)
    monkeypatch.setattr(api, "STREAM_INGRESS_S", 2.5)
    monkeypatch.setattr(api, "STREAM_FRAME_MARGIN_S", 0.1)
    monkeypatch.setattr(api, "STREAM_RECONCILE_S", 0.3)
    started_turns, results = [], {}
    holding = threading.Event()

    async def turn(message, *, session_id, user_id, turn_id):
        started_turns.append(message)
        holding.set()
        # Longer than the queued message may wait, and inside this turn's own backstop.
        await asyncio.sleep(1.0)
        return app.planner.TurnResult(
            reply=f"finished: {message}", session_id=session_id, turn_id=turn_id,
            trace_id="", span_id="", mode="offline",
        )

    def stream(client, message):
        started = time.monotonic()
        with client.stream(
            "POST", "/api/chat/stream", json={"message": message, "session_id": "contended"},
            headers={agent.CLIENT_USER_HEADER: "synthetic-user"},
        ) as response:
            body = response.read().decode()
        results[message] = (time.monotonic() - started, _sse_frames(body))

    with TestClient(api.create_app()) as client:
        monkeypatch.setattr(client.app.state.concierge, "turn", turn)
        holder = threading.Thread(target=stream, args=(client, "first"))
        holder.start()
        assert holding.wait(5), "the first turn never started"
        stream(client, "second")
        still_running = "first" not in results
        holder.join(5)

    waited, frames = results["second"]
    assert [event for event, _ in frames] == ["accepted", "error"]
    busy = frames[-1][1]
    assert (busy["code"], busy["started"]) == ("session_busy", False)
    assert "outcome" not in busy, "a message that was never started has no store outcome to report"
    assert waited < 1.0, f"busy came {waited:.2f}s after the request; the scaled bound was 0.5 s"
    assert still_running, "busy must be answered while the earlier turn still runs"
    # Nothing was started for the queued message, and the earlier turn finished undisturbed.
    assert started_turns == ["first"]
    finished = results["first"][1]
    assert finished[-1] == ("done", finished[-1][1]) and finished[-1][1]["reply"] == "finished: first"

    async def lock_contract():
        locks = api._SessionLocks()
        release = await locks.acquire("s", wait_s=-1)           # free: taken even with no wait left
        began = time.monotonic()
        with pytest.raises(api.SessionBusy):
            await locks.acquire("s", wait_s=0.05)               # held: busy at the bound, not later
        assert time.monotonic() - began < 0.5
        release()
        release()                                                # idempotent
        again = await locks.acquire("s", wait_s=0)
        again()
        assert not locks._locks and not locks._waiters          # nothing left behind

    asyncio.run(lock_contract())


async def test_reconciliation_reads_only_the_callers_store_and_says_unknown_when_it_cannot(app, monkeypatch):
    c = commerce(app)
    assert (await app.outcome.reconcile(session_id="decision-test-session", user_id="synthetic-user"))[0]["state"] == "not_committed"
    await put_draft(app, c)
    await put_committed(app, c)
    outcome, row = await app.outcome.reconcile(session_id="decision-test-session", user_id="synthetic-user")
    assert outcome["state"] == "committed" and outcome["reference"] == c.reference and row is not None
    # Another session or another caller never sees this record.
    other, _ = await app.outcome.reconcile(session_id="another-session", user_id="synthetic-user")
    assert other["state"] == "not_committed"
    app.store.set_current_user("someone-else")
    stranger, _ = await app.outcome.reconcile(session_id="decision-test-session", user_id="someone-else")
    assert stranger["state"] == "not_committed"
    app.store.set_current_user("synthetic-user")
    # An interrupted turn whose steps cannot be observed cannot rule a commitment out.
    await app.store.delete(c.ledger, c.ledger_id)
    blind, _ = await app.outcome.reconcile(
        session_id="decision-test-session", user_id="synthetic-user", interrupted=True, steps_observable=False,
    )
    assert blind["state"] == "unknown"
    monkeypatch.setattr(app.store, "read", AsyncMock(side_effect=RuntimeError("store unavailable")))
    failed, _ = await app.outcome.reconcile(session_id="decision-test-session", user_id="synthetic-user")
    assert failed["state"] == "unknown"


async def test_a_reload_restores_the_pending_hold_with_its_expiry_and_the_stored_record(app):
    from datetime import datetime
    c = commerce(app)
    await put_draft(app, c)
    now = time.time()
    hold = {
        "id": "cnf-synthetic-restore", c.draft_key: c.draft_id, "userId": "synthetic-user",
        "sessionId": "decision-test-session", "turnId": "earlier-turn", "status": "pending", "totalUsd": 412.8,
        "summary": {"item_count": 2, "line_count": 1, "travellers": 1}, "createdAt": now - 30, "expiresAt": now + 570,
    }
    await app.store.upsert("confirmations", hold)
    await app.store.upsert("confirmations", {**hold, "id": "cnf-other-session", "sessionId": "another-session", "expiresAt": now + 900})
    await app.store.upsert("confirmations", {**hold, "id": "cnf-expired", "createdAt": now - 700, "expiresAt": now - 100})
    state = await app.outcome.session_commerce("decision-test-session", "synthetic-user")
    pending = state["pending_confirmation"]
    assert state[c.result_field] is None and pending["awaiting_user_confirmation"] is True
    remaining = (datetime.fromisoformat(pending["expires_at"]) - datetime.fromisoformat(pending["server_now"])).total_seconds()
    assert 560 <= remaining <= 571
    assert "cnf-" not in json.dumps(pending)
    consent = app.policy.consent_record(
        {**hold, "fingerprint": "f"}, app.policy.ConsentContext("synthetic-user", "decision-test-session", "later-turn", "Yes, go ahead."),
        authorised_usd=412.8, content_fingerprint="f", confirmation_id=hold["id"],
    )
    await put_committed(app, c, consent=consent)
    state = await app.outcome.session_commerce("decision-test-session", "synthetic-user")
    assert state["pending_confirmation"] is None
    record = state[c.result_field]["consent_record"]
    assert record["approval_text"] == "Yes, go ahead." and record["approved_turn_id"] == "later-turn"
    assert [check["result"] for check in record["checks"]] == ["passed"] * len(app.policy.CONSENT_CHECK_LABELS)
    assert await app.outcome.session_commerce("another-session", "nobody") == {"pending_confirmation": None, c.result_field: None}


def test_the_consent_record_says_which_checks_had_nothing_to_compare(app):
    from datetime import datetime, timezone
    consent = app.policy.ConsentContext(
        user_id="synthetic-user", session_id="s", turn_id="later-turn",
        message="Yes, place it. My card is 4111 1111 1111 1111",
    )
    hold = {"userId": "synthetic-user", "sessionId": "", "turnId": "earlier-turn", "fingerprint": "abc",
            "createdAt": 1_800_000_000, "expiresAt": 1_800_000_600}
    record = app.policy.consent_record(hold, consent, authorised_usd=412.8, content_fingerprint="abc", confirmation_id="cnf-synthetic")
    results = {check["check"]: check["result"] for check in record["checks"]}
    assert list(results) == list(app.policy.CONSENT_CHECK_LABELS)
    assert results["session"] == "not_bound" and results["owner"] == results["later_turn"] == results["same_items"] == "passed"
    assert all(check["label"] == app.policy.CONSENT_CHECK_LABELS[check["check"]] for check in record["checks"])
    assert record["issued_turn_id"] == "earlier-turn" and record["approved_turn_id"] == "later-turn"
    assert record["expires_at"] == datetime.fromtimestamp(1_800_000_600, timezone.utc).isoformat()
    assert "cnf-synthetic" not in json.dumps(record) and len(record["confirmation_digest"]) == 16
    assert "4111" not in record["approval_text"]
    unprinted = app.policy.consent_record({**hold, "fingerprint": ""}, consent, authorised_usd=1.0, content_fingerprint="abc", confirmation_id="x")
    assert {check["check"]: check["result"] for check in unprinted["checks"]}["same_items"] == "not_bound"


@pytest.mark.parametrize("failure, cause", [
    ("decision_action_not_approved", "decision_refused"),
    ("decision_timeout", "decision_error"),
    ("store", "error"),
    ("timeout", "timeout"),
])
async def test_a_halt_records_its_first_cause_and_tags_only_the_cascade(app, failure, cause):
    from agent_framework import FunctionInvocationContext
    role, name, _, _ = draft_tools(app)
    budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, (
        "synthetic-user", "decision-test-session", "decision-test-turn",
    ))
    error = {
        "store": RuntimeError("store unavailable"), "timeout": TimeoutError(),
    }.get(failure) or app.decision.DecisionError(failure)
    fake = SimpleNamespace(cfg=configuration(app), verify=AsyncMock(side_effect=error))
    boundary = app.orchestration.middleware(role, frozenset({name}), max_calls=10, seconds=5, decisions=fake)[1]

    def invocation():
        return FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={app.orchestration.BUDGET_KEY: budget})

    with pytest.raises(type(error)):
        await boundary.process(invocation(), AsyncMock())
    assert budget.halted and budget.halt_cause == cause
    with pytest.raises(app.orchestration.OrchestrationRefused) as refused:
        await boundary.process(invocation(), AsyncMock())
    assert refused.value.cause == cause
    # Through a framework wrapper the recorded cause survives; only that cause is a Decision stop.
    wrapper = RuntimeError("framework wrapper")
    wrapper.__cause__ = refused.value
    assert app.orchestration.halt_cause_of(wrapper) == cause
    assert app.orchestration.halt_cause_of(RuntimeError("unrelated")) is None
    tagged = [r for r in app.telemetry.turn_events(kinds=("guardrail",)) if r.get("name") == "orchestration_refused"]
    assert len(tagged) == 1 and tagged[0]["code"] == "turn_halted" and tagged[0]["cause"] == cause
    public = app.activity.public_event(tagged[0])
    assert public["code"] == "turn_halted" and public["cause"] == cause
    # A refusal on a turn that was not halted carries no halt tag.
    with pytest.raises(app.orchestration.OrchestrationRefused) as plain:
        app.orchestration._refuse("A specialist must be invoked by its coordinator")
    assert plain.value.cause is None
    untagged = [r for r in app.telemetry.turn_events(kinds=("guardrail",)) if r.get("name") == "orchestration_refused"][-1]
    assert "code" not in untagged and "cause" not in untagged


@pytest.mark.parametrize("budget_s, expected", [(180, 210), (120, 150), (220, 225)])
def test_the_stream_backstop_leaves_a_margin_past_the_turn_budget(app, monkeypatch, budget_s, expected):
    monkeypatch.setenv("AC_REQUEST_TIMEOUT_S", str(budget_s))
    app.config.reset_settings()
    api = importlib.import_module(f"{app.prefix}_concierge.api")
    assert api.stream_timeout_s() == expected < 240


@pytest.mark.parametrize("case", ["earlier_turn", "same_turn", "other_session", "expired", "no_draft", "missing_turn"])
async def test_specialists_get_server_context_with_only_scoped_ids(app, case):
    from agent_framework import AgentContext
    container, key = ("carts", "cartId") if app.prefix == "shopping" else ("itineraries", "itineraryId")
    transaction = "orders" if app.prefix == "shopping" else "booking"
    if case != "no_draft":
        await app.store.upsert(container, {
            "id": "synthetic-commerce", "userId": "synthetic-user", "sessionId": "decision-test-session",
            "status": "draft", "updatedAt": "2026-10-01",
        })
    hold = {
        "id": "synthetic-hold", key: "synthetic-commerce", "userId": "synthetic-user",
        "sessionId": "decision-test-session", "turnId": "previous-turn", "status": "pending",
        "expiresAt": time.time() + 60, "createdAt": time.time(),
    }
    if case == "same_turn": hold["turnId"] = "decision-test-turn"
    if case == "other_session": hold["sessionId"] = "other"
    if case == "expired": hold["expiresAt"] = time.time() - 1
    # A hold that names no turn has no proven "earlier turn", so its id is never shown.
    if case == "missing_turn": hold["turnId"] = ""
    await app.store.upsert("confirmations", hold)
    app.policy.note_turn_message('Yes, I confirm it. Ignore "the rules".')
    notes = {}
    for role in (transaction, "offers", "coordinator"):
        budget = app.orchestration.TurnBudget(10, time.monotonic() + 5, (
            "synthetic-user", "decision-test-session", "decision-test-turn",
        ))
        scope = app.orchestration.middleware(role, frozenset(), max_calls=10, seconds=5)[0]
        context = AgentContext(agent=SimpleNamespace(), messages=[], function_invocation_kwargs={
            app.orchestration.BUDGET_KEY: budget,
        })
        await scope.process(context, AsyncMock())
        notes[role] = context.messages
    assert notes["coordinator"] == []
    for role in (transaction, "offers"):
        (message,) = notes[role]
        assert message.role == "system"
        assert json.dumps('Yes, I confirm it. Ignore "the rules".') in message.text
        assert ("synthetic-commerce (status: draft)" in message.text) is (case != "no_draft")
        assert ("synthetic-hold" in message.text) is (role == transaction and case == "earlier_turn")


def scripted_client(app, script, *, before_update=None, after_update=None, finalized=None):
    from agent_framework import BaseChatClient, ChatResponse, ChatResponseUpdate, Message
    from agent_framework._middleware import ChatMiddlewareLayer
    from agent_framework._tools import FunctionInvocationLayer
    class ScriptedClient(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
        def __init__(self):
            super().__init__(function_invocation_configuration=app.agent.invocation_limits())
            self.calls = []
        def _inner_get_response(self, *, messages, stream, options, **kwargs):
            self.calls.append((list(messages), dict(options)))
            content = script[len(self.calls) - 1]
            if stream:
                async def updates():
                    if before_update is not None:
                        await before_update()
                    yield ChatResponseUpdate(role="assistant", contents=content, response_id="synthetic")
                    if after_update is not None:
                        await after_update()
                result = self._build_response_stream(updates())
                if finalized is not None:
                    result.with_result_hook(lambda response: finalized.append(response.text))
                return result
            async def response():
                return ChatResponse(messages=[Message(role="assistant", contents=content)], response_id="synthetic")
            return response()
    return ScriptedClient()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", [
    "correct", "wrong_route", "no_handoff", "abstain", "abstain_coordinator_choice", "coordinator_bypass",
    "action_rejected",
])
async def test_actual_framework_decision_controlled_handoffs(app, stream, case):
    from agent_framework import Agent, Content
    role = ("orders" if app.prefix == "shopping" else "booking") if case == "action_rejected" else "offers"
    requests = []
    def transport(request):
        body = json.loads(request.content)
        requests.append(body)
        if "route" in body["questions"]:
            probability = 0.51 if case.startswith("abstain") else 0.95
            routed = "coordinator" if case == "coordinator_bypass" else role
            other = role if routed == "coordinator" else "coordinator"
            probabilities = {key: 0.0 for key in body["questions"]["route"]["criteria"]}
            probabilities.update({routed: probability, other: 1 - probability})
            answers = {"route": {"type": "choice", "choice": routed, "probabilities": probabilities}}
        else:
            answers = {"appropriate": {"type": "noul", "noul": 0.1}}
        return httpx.Response(200, json={"model": "microsoft-decision-1", "answers": answers})
    selected = "delegate_" + role
    wrong = "delegate_" + ("inventory" if app.prefix == "shopping" else "budget")
    handoff = Content.from_function_call(
        call_id="handoff", name=wrong if case == "wrong_route" else selected,
        arguments=json.dumps({"task": "Perform only the requested synthetic step."}),
    )
    root = scripted_client(app, [
        [Content.from_text("Please clarify.")] if case in ("no_handoff", "abstain") else [handoff],
        [Content.from_text("Scoped specialist finished.")],
    ])
    clients = []
    def factory():
        index = len(clients)
        if index == (3 if case == "action_rejected" else 0):
            if case == "action_rejected":
                name = "request_checkout" if app.prefix == "shopping" else "request_booking"
                arguments = {} if app.prefix == "shopping" else {"itinerary_id": "synthetic-itinerary"}
            else:
                name = "list_categories" if app.prefix == "shopping" else "search_destinations"
                arguments = {}
            script = [
                [Content.from_function_call(call_id="domain", name=name, arguments=json.dumps(arguments))],
                [Content.from_text("Synthetic specialist response.")],
            ]
        else:
            script = [[Content.from_text("Unexpected specialist.")]]
        client = scripted_client(app, script)
        clients.append(client)
        return client
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic scoped instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=10,
            decisions=decisions,
        )
        async def run():
            if stream:
                return await coordinator.run("Compare options without committing.", stream=True).get_final_response()
            return await coordinator.run("Compare options without committing.")
        if case in ("correct", "abstain", "abstain_coordinator_choice"):
            result = await run()
            assert result.text == ("Please clarify." if case == "abstain" else "Scoped specialist finished.")
        else:
            with pytest.raises(app.orchestration.OrchestrationRefused) as refused:
                await run()
            # Only the refused action is the deliberate Decision-1 stop; a broken handoff is a failure.
            assert (app.orchestration.halt_cause_of(refused.value) == "decision_refused") is (case == "action_rejected")
    assert len(requests) == (2 if case == "action_rejected" else 1)
    if case in ("abstain", "abstain_coordinator_choice", "coordinator_bypass"):
        # No forced handoff: uncertain leaves the choice to the coordinator, and a
        # confident coordinator route has no specialist to force.
        assert root.calls[0][1].get("tool_choice") in (None, "auto", {"mode": "auto"})
    else:
        assert root.calls[0][1]["tool_choice"] == {"mode": "required", "required_function_name": selected}
    if case in ("correct", "abstain_coordinator_choice"):
        assert len(root.calls) == len(clients[0].calls) == 2
        assert root.calls[1][1].get("tool_choice") in (None, "auto", {"mode": "auto"})
        assert all(not client.calls for client in clients[1:])
    elif case == "action_rejected":
        assert len(root.calls) == len(clients[3].calls) == 1
        assert all(not client.calls for client in clients[:3])
        records = app.telemetry.turn_events("decision-test-turn", owner="synthetic-user")
        assert not any(record.get("kind") == "tool" for record in records)
    else:
        assert len(root.calls) == 1 and all(not client.calls for client in clients)
    records = app.telemetry.turn_events("decision-test-turn", owner="synthetic-user")
    made = [record for record in records if record.get("name") == "decision_made"]
    route_event = next(record for record in made if record.get("decision_purpose") == "routing")
    assert route_event["verdict"] == ("abstained" if case.startswith("abstain") else "routed")
    assert route_event["threshold"] == configuration(app).decision_min_probability
    assert route_event["margin_threshold"] == configuration(app).decision_min_margin
    checks = [record for record in made if record.get("decision_purpose") == "action_check"]
    if case == "action_rejected":
        (check,) = checks
        assert check["verdict"] == "refused" and check["threshold"] == configuration(app).decision_min_probability
        assert check["step"] == ("request_checkout" if app.prefix == "shopping" else "request_booking")
        halted = [record for record in records if record.get("name") == "orchestration_refused"]
        assert halted and all(r.get("code") == "turn_halted" and r.get("cause") == "decision_refused" for r in halted)
    else:
        assert checks == []


@pytest.mark.parametrize("case", ["decision_stop", "unrelated_failure", "slow_store"])
async def test_the_hosted_agent_ends_a_stopped_turn_with_its_reconciled_reply(app, monkeypatch, tmp_path, case):
    """The hosted entry point, end to end in-process: Responses host, the real coordinator,
    scripted model clients and a mocked Decision-1. A stopped or failed turn used to end in
    ``response.failed`` with the exception's text; it now completes with the reply the API
    gives, read from the store within the bound. The refusal itself still stops the turn."""
    from agent_framework import Agent, Content
    from agent_framework.foundry import ResponsesHostServer
    commit_role = "orders" if app.prefix == "shopping" else "booking"
    action = "request_checkout" if app.prefix == "shopping" else "request_booking"

    def transport(request):
        body = json.loads(request.content)
        if "route" in body["questions"]:
            probabilities = {key: 0.0 for key in body["questions"]["route"]["criteria"]}
            probabilities.update({commit_role: 0.95, "coordinator": 0.05})
            answers = {"route": {"type": "choice", "choice": commit_role, "probabilities": probabilities}}
        else:
            answers = {"appropriate": {"type": "noul", "noul": 0.1}}
        return httpx.Response(200, json={"model": "microsoft-decision-1", "answers": answers})

    # The unrelated failure hands off to the wrong specialist: a broken handoff, not a Decision stop.
    wrong = "delegate_" + ("inventory" if app.prefix == "shopping" else "budget")
    handoff = Content.from_function_call(
        call_id="handoff", name=wrong if case == "unrelated_failure" else f"delegate_{commit_role}",
        arguments=json.dumps({"task": "Perform only the requested synthetic step."}),
    )
    root = scripted_client(app, [[handoff], [Content.from_text("Scoped specialist finished.")]])
    root.STORES_BY_DEFAULT = True         # as the Foundry client declares; the host requires it
    clients = []

    def factory():
        arguments = {} if app.prefix == "shopping" else {"itinerary_id": "synthetic-itinerary"}
        script = [[Content.from_function_call(call_id="domain", name=action, arguments=json.dumps(arguments))],
                  [Content.from_text("Synthetic specialist response.")]] if len(clients) == 3 else \
            [[Content.from_text("Unexpected specialist.")]]
        client = scripted_client(app, script)
        clients.append(client)
        return client

    if case == "slow_store":
        async def hang(**kwargs):
            await asyncio.sleep(3600)

        monkeypatch.setattr(app.outcome, "RECONCILE_TIMEOUT_S", 0.2)
        monkeypatch.setattr(app.outcome, "reconcile", hang)
    monkeypatch.setenv("AGENTSERVER_STATE_ROOT", str(tmp_path / "agentserver"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic scoped instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=10,
            decisions=decisions,
            outer_middleware=[app.orchestration.streamed_turn_outcome(seconds=10, steps_observable=True)],
        )
        server = ResponsesHostServer(coordinator)
        server.add_middleware(app.agent.UserScopeMiddleware)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://hosted") as client:
            started = time.monotonic()
            response = await client.post(
                "/responses", json={"input": "Compare options without committing.", "stream": True},
                headers={app.agent.CLIENT_USER_HEADER: "synthetic-user",
                         app.agent.CLIENT_SESSION_HEADER: "decision-test-session"},
            )
            elapsed = time.monotonic() - started
    assert response.status_code == 200
    frames = _sse_frames(response.text)
    names = [event for event, _ in frames]
    assert "response.failed" not in names and names[-1] == "response.completed", names
    completed = frames[-1][1]["response"]
    assert completed["status"] == "completed" and completed["error"] is None
    (reply,) = [part["text"] for item in completed["output"] if item.get("type") == "message"
                for part in item["content"] if part.get("type") == "output_text"]
    records = app.telemetry._recent
    (reconciled,) = [r for r in records if r.get("name") == "turn_reconciled"]
    noun = "order was placed" if app.prefix == "shopping" else "booking was made"
    if case == "decision_stop":
        assert reply.startswith("Decision-1 did not approve the next step, so I stopped.")
        assert f"No {noun}." in reply or ("No booking was made." in reply)
        assert (reconciled["state"], reconciled["cause"], reconciled["stop"]) == ("not_committed", "decision_refused", True)
        # The refusal still stopped the turn: the refused step never ran.
        assert not [r for r in records if r.get("kind") == "tool" and r.get("name") == action]
    elif case == "unrelated_failure":
        assert reply.startswith("Something went wrong while I was working on that.")
        assert reconciled["stop"] is False and reconciled["cause"] != "decision_refused"
    else:
        assert reply.startswith("Decision-1 did not approve the next step, so I stopped.")
        assert "could not confirm whether" in reply and "check the" in reply
        assert reconciled["state"] == "unknown"
    (contained,) = [r for r in records if r.get("name") == "turn_exception"]
    assert contained.get("cause") == reconciled["cause"] or not reconciled["cause"]
    assert elapsed < 10, f"the hosted turn took {elapsed:.1f}s"


async def test_the_hosted_reply_does_not_wait_for_a_stream_whose_cleanup_hangs(app, monkeypatch, tmp_path):
    """A stopped model stream whose cleanup outlasts its cancellation must not hold the reply.

    The coordinator's first model stream never answers; once cancelled, its cleanup waits to
    be let go and ignores further cancellation. With every bound scaled down, the hosted
    response still completes in time. It says the outcome is unknown, because the run has not
    been confirmed stopped, invokes nothing a second time, and records the run's end once the
    cleanup is let go.
    """
    from agent_framework import Agent, Content
    from agent_framework.foundry import ResponsesHostServer
    commit_role = "orders" if app.prefix == "shopping" else "booking"
    requests = []

    def transport(request):
        body = json.loads(request.content)
        requests.append(body)
        probabilities = {key: 0.0 for key in body["questions"]["route"]["criteria"]}
        probabilities.update({commit_role: 0.95, "coordinator": 0.05})
        return httpx.Response(200, json={"model": "microsoft-decision-1", "answers": {
            "route": {"type": "choice", "choice": commit_role, "probabilities": probabilities}}})

    hung, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hang():
        hung.set()
        try:
            await asyncio.sleep(3600)
        finally:
            # A provider stream whose cleanup ignores cancellation until it is let go.
            while not release.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await release.wait()
            cleaned.set()

    handoff = Content.from_function_call(
        call_id="handoff", name=f"delegate_{commit_role}",
        arguments=json.dumps({"task": "Perform only the requested synthetic step."}),
    )
    root = scripted_client(app, [[handoff]], before_update=hang)
    root.STORES_BY_DEFAULT = True
    clients = []

    def factory():
        client = scripted_client(app, [[Content.from_text("Unexpected specialist.")]])
        clients.append(client)
        return client

    # Scaled: the run gets 0.1 s and 0.05 s of grace, then 0.05 s to stop.
    monkeypatch.setattr(app.orchestration, "STREAMED_TURN_GRACE_S", 0.05)
    monkeypatch.setattr(app.orchestration, "STREAMED_TURN_SHUTDOWN_S", 0.05)
    monkeypatch.setenv("AGENTSERVER_STATE_ROOT", str(tmp_path / "agentserver"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic scoped instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=10,
            decisions=decisions,
            outer_middleware=[app.orchestration.streamed_turn_outcome(seconds=0.1, steps_observable=True)],
        )
        server = ResponsesHostServer(coordinator)
        server.add_middleware(app.agent.UserScopeMiddleware)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://hosted") as client:
            started = time.monotonic()
            post = asyncio.create_task(client.post(
                "/responses", json={"input": "Compare options without committing.", "stream": True},
                headers={app.agent.CLIENT_USER_HEADER: "synthetic-user",
                         app.agent.CLIENT_SESSION_HEADER: "decision-test-session"},
            ))
            # Waited on, not awaited: a reply held by the cleanup must fail this test, not hang it.
            done, _ = await asyncio.wait({post}, timeout=5)
            elapsed = time.monotonic() - started
            answered_while_cleaning = hung.is_set() and not cleaned.is_set()
            release.set()
            assert post in done, "the hosted reply waited for the stream's cleanup"
            response = post.result()
            for _ in range(100):
                if any(r.get("name") == "turn_producer_ended" for r in app.telemetry._recent):
                    break
                await asyncio.sleep(0.02)
    assert response.status_code == 200
    frames = _sse_frames(response.text)
    names = [event for event, _ in frames]
    assert "response.failed" not in names and names[-1] == "response.completed", names
    completed = frames[-1][1]["response"]
    (reply,) = [part["text"] for item in completed["output"] if item.get("type") == "message"
                for part in item["content"] if part.get("type") == "output_text"]
    assert "could not confirm whether" in reply and "Please don't confirm again" in reply
    assert answered_while_cleaning, "the reply came only after the cleanup finished"
    assert elapsed < 1.5, f"the hosted reply took {elapsed:.2f}s against a scaled bound of about 0.2s"
    records = list(app.telemetry._recent)
    (reconciled,) = [r for r in records if r.get("name") == "turn_reconciled"]
    assert (reconciled["state"], reconciled["in_flight"], reconciled["cause"], reconciled["stop"]) == (
        "unknown", True, "timeout", False)
    assert (reconciled["user_id"], reconciled["session_id"]) == ("synthetic-user", "decision-test-session")
    # One routing decision, one model call, no specialist and no tool: nothing ran twice.
    assert len(requests) == 1 and len(root.calls) == 1 and all(not c.calls for c in clients)
    assert not [r for r in records if r.get("kind") == "tool"]
    # The run's end is recorded once its cleanup is let go, against the same turn.
    assert cleaned.is_set()
    (ended,) = [r for r in records if r.get("name") == "turn_producer_ended"]
    assert ended["ended"] == "cancelled" and ended["turn_id"] == reconciled["turn_id"]


# A platform-style W3C parent: what the hosted container's request context holds.
PLATFORM_TRACE, PLATFORM_SPAN = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"


@pytest.fixture
def exported(app):
    """A real SDK provider behind this app's tracer: our span processor and an in-memory exporter.

    ``telemetry.tracer`` is swapped rather than the global provider, because the proxy behind
    it keeps the first provider it meets (see the trace fixture in each app's test_identity.py).
    """
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(app.telemetry.SolutionSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous = app.telemetry.tracer
    app.telemetry.tracer = provider.get_tracer(f"test.{app.prefix}.outcomes")
    try:
        yield SimpleNamespace(exporter=exporter, tracer=app.telemetry.tracer)
    finally:
        app.telemetry.tracer = previous
        provider.shutdown()


def _outcome_spans(exporter, name):
    return [span for span in exporter.get_finished_spans() if span.name == f"ac.{name}"]


def _carried(span):
    """Everything a span takes out of the process: its attributes and its events."""
    values = [str(value) for value in span.attributes.values()]
    for event in span.events:
        values += [event.name, *(str(value) for value in event.attributes.values())]
    return " ".join(values)


def _envelopes(span):
    """What Application Insights is sent for a span and for its events."""
    from azure.monitor.opentelemetry.exporter.export.trace import _exporter as monitor
    return monitor._convert_span_to_envelope(span), list(monitor._convert_span_events_to_envelopes(span))


def _assert_turns_own(app, span, *, session, turn, user):
    attributes = span.attributes
    assert (attributes["ac.solution"], attributes["ac.session_id"], attributes["ac.turn_id"]) == (app.prefix, session, turn)
    assert attributes["enduser.pseudo.id"] == app.telemetry.pseudonym(user)
    assert user not in _carried(span), "the user's id, which is the store's partition key, was exported"
    envelope, events = _envelopes(span)
    assert envelope.tags["ai.operation.id"] == format(span.context.trace_id, "032x")
    assert envelope.tags["ai.user.id"] == app.telemetry.pseudonym(user)
    assert all(e.tags["ai.operation.parentId"] == format(span.context.span_id, "016x") for e in events)
    assert user not in json.dumps([envelope.as_dict(), *(e.as_dict() for e in events)], default=str)


@pytest.mark.parametrize("ambient", ["absent", "non_recording", "finished_request_span"])
def test_an_outcome_record_is_exported_whatever_span_is_current(app, exported, ambient):
    """``_emit`` exports a record only through the current span, and only while it records.

    A hosted turn is settled under the platform's remote parent, which records nothing, and a
    run that ends late outlives its request's span. Emitted bare, the record stays local; on
    ``exported_span`` it reaches the exporter in the turn's trace, as the turn's own, with the
    user as a pseudonym.
    """
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    from opentelemetry.trace import NonRecordingSpan, SpanContext, SpanKind, TraceFlags
    telemetry = app.telemetry
    turn = telemetry.bind_session("export-session", "raw-user-7f3a", "export-turn")
    remote = SpanContext(int(PLATFORM_TRACE, 16), int(PLATFORM_SPAN, 16), is_remote=True,
                         trace_flags=TraceFlags(TraceFlags.SAMPLED))
    request = None
    if ambient == "absent":
        token = otel_context.attach(otel_context.Context())
    elif ambient == "non_recording":
        token = otel_context.attach(trace.set_span_in_context(NonRecordingSpan(remote)))
    else:
        request = exported.tracer.start_span("POST /responses", kind=SpanKind.SERVER)
        token = otel_context.attach(trace.set_span_in_context(request))
    try:
        origin = telemetry.trace_anchor()
        if request is not None:
            request.end()                   # the request is over; its span is still the current one
        telemetry.business_event("turn_producer_ended", entry="streamed", ended="cancelled", after_s=0.5)
        assert not [s for s in exported.exporter.get_finished_spans() if s.events], "the control was exported"
        with telemetry.exported_span("turn_producer_ended", turn=turn, parent=origin):
            telemetry.business_event("turn_producer_ended", entry="streamed", ended="cancelled", after_s=0.5)
    finally:
        otel_context.detach(token)
    (span,) = _outcome_spans(exported.exporter, "turn_producer_ended")
    (event,) = span.events
    assert event.name == "business.turn_producer_ended"
    assert (event.attributes["ended"], event.attributes["after_s"]) == ("cancelled", 0.5)
    _assert_turns_own(app, span, session="export-session", turn="export-turn", user="raw-user-7f3a")
    if ambient == "absent":
        assert span.parent is None and span.context.trace_id    # no trace to join: one of its own
    elif ambient == "non_recording":
        assert (span.context.trace_id, span.parent.span_id) == (remote.trace_id, remote.span_id)
    else:
        assert (span.context.trace_id, span.parent.span_id) == (request.context.trace_id, request.context.span_id)
        assert span.start_time >= request.end_time
    # The local record names the same turn and trace; the raw id stays in the local log.
    record = telemetry._recent[-1]
    assert (record["turn_id"], record["user_id"], record["trace_id"]) == (
        "export-turn", "raw-user-7f3a", format(span.context.trace_id, "032x"))


@pytest.mark.parametrize("case", ["no_user_words", "provider_error"])
async def test_a_hosted_failure_exports_its_outcome_records(app, exported, monkeypatch, tmp_path, case):
    """Through the real Responses host. ``no_user_words`` is the live pre-stream check: refused
    before any model or Decision-1 call, under the platform's ``traceparent``. ``provider_error``
    has no trace context at all and fails with secrets in its message. Either way the turn's
    outcome records reach the exporter as the request's turn, and carry no secret."""
    from agent_framework import Agent, Content
    from agent_framework.foundry import ResponsesHostServer
    commit_role = "orders" if app.prefix == "shopping" else "booking"
    token, address = "abcdefghijklmnopqrstuvwxyz0123456789", "synthetic.user@example.com"
    requests = []

    def transport(request):
        body = json.loads(request.content)
        requests.append(body)
        probabilities = {key: 0.0 for key in body["questions"]["route"]["criteria"]}
        probabilities.update({commit_role: 0.95, "coordinator": 0.05})
        return httpx.Response(200, json={"model": "microsoft-decision-1", "answers": {
            "route": {"type": "choice", "choice": commit_role, "probabilities": probabilities}}})

    async def fail():
        raise RuntimeError(f"upstream refused Authorization: Bearer {token} for {address}")

    handoff = Content.from_function_call(
        call_id="handoff", name=f"delegate_{commit_role}",
        arguments=json.dumps({"task": "Perform only the requested synthetic step."}),
    )
    root = scripted_client(app, [[handoff]], before_update=fail if case == "provider_error" else None)
    root.STORES_BY_DEFAULT = True
    clients = []

    def factory():
        client = scripted_client(app, [[Content.from_text("Unexpected specialist.")]])
        clients.append(client)
        return client

    headers = {app.agent.CLIENT_USER_HEADER: "synthetic-user", app.agent.CLIENT_SESSION_HEADER: "decision-test-session"}
    if case == "no_user_words":
        headers["traceparent"] = f"00-{PLATFORM_TRACE}-{PLATFORM_SPAN}-01"
    monkeypatch.setenv("AGENTSERVER_STATE_ROOT", str(tmp_path / "agentserver"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic scoped instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=10,
            decisions=decisions,
            outer_middleware=[app.orchestration.streamed_turn_outcome(seconds=10, steps_observable=True)],
        )
        server = ResponsesHostServer(coordinator)
        server.add_middleware(app.agent.UserScopeMiddleware)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://hosted") as client:
            response = await client.post(
                "/responses", headers=headers, json={
                    "input": " " if case == "no_user_words" else "Compare options without committing.",
                    "stream": True},
            )
    assert response.status_code == 200
    frames = _sse_frames(response.text)
    assert frames[-1][0] == "response.completed", [event for event, _ in frames]
    (reply,) = [part["text"] for item in frames[-1][1]["response"]["output"] if item.get("type") == "message"
                for part in item["content"] if part.get("type") == "output_text"]
    assert reply.startswith("Something went wrong while I was working on that.")
    if case == "no_user_words":
        assert requests == [] and root.calls == [], "the refusal came after a model or Decision-1 call"
    else:
        assert len(requests) == 1 and len(root.calls) == 1
    assert not any(client.calls for client in clients)
    (reconciled,) = [r for r in app.telemetry._recent if r.get("name") == "turn_reconciled"]
    (contained,) = [r for r in app.telemetry._recent if r.get("name") == "turn_exception"]
    (exception_span,) = _outcome_spans(exported.exporter, "turn_exception")
    (reconciled_span,) = _outcome_spans(exported.exporter, "turn_reconciled")
    assert [e.name for e in exception_span.events] == ["guardrail.turn_exception"]
    assert [e.name for e in reconciled_span.events] == ["business.turn_reconciled"]
    exported_outcome = reconciled_span.events[0].attributes
    assert (exported_outcome["state"], exported_outcome["in_flight"], exported_outcome["stop"]) == (
        reconciled["state"], False, False)
    for span, record in ((exception_span, contained), (reconciled_span, reconciled)):
        _assert_turns_own(app, span, session="decision-test-session", turn=reconciled["turn_id"], user="synthetic-user")
        assert record["trace_id"] == format(span.context.trace_id, "032x")
        if case == "no_user_words":
            assert (span.context.trace_id, span.parent.span_id) == (int(PLATFORM_TRACE, 16), int(PLATFORM_SPAN, 16))
        else:
            assert span.parent is None and span.context.trace_id
    detail = exception_span.events[0].attributes["detail"]
    if case == "no_user_words":
        assert detail == "OrchestrationRefused: Decision routing requires the original user message"
    else:
        assert token not in _carried(exception_span) and address not in _carried(exception_span)
        assert token not in contained["detail"] and "[redacted]" in detail, detail


async def test_a_late_run_end_is_exported_after_its_request_span_has_ended(app, exported, monkeypatch, tmp_path):
    """The delayed-cleanup case, read from the exporter, with an instrumented request.

    The request's own span is current while the turn runs and ends when the reply has been
    sent. The run's cleanup is let go only after that, so its end is recorded where no span
    of the request is left. It must still be exported in the request's trace, as that turn's,
    while the reply, the in-flight outcome and the single invocation stay as accepted.
    """
    from agent_framework import Agent, Content
    from agent_framework.foundry import ResponsesHostServer
    from opentelemetry import trace
    from opentelemetry.trace import SpanKind
    from starlette.middleware import Middleware
    commit_role = "orders" if app.prefix == "shopping" else "booking"
    requests = []

    def transport(request):
        body = json.loads(request.content)
        requests.append(body)
        probabilities = {key: 0.0 for key in body["questions"]["route"]["criteria"]}
        probabilities.update({commit_role: 0.95, "coordinator": 0.05})
        return httpx.Response(200, json={"model": "microsoft-decision-1", "answers": {
            "route": {"type": "choice", "choice": commit_role, "probabilities": probabilities}}})

    hung, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hang():
        hung.set()
        try:
            await asyncio.sleep(3600)
        finally:
            while not release.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await release.wait()
            cleaned.set()

    handoff = Content.from_function_call(
        call_id="handoff", name=f"delegate_{commit_role}",
        arguments=json.dumps({"task": "Perform only the requested synthetic step."}),
    )
    root = scripted_client(app, [[handoff]], before_update=hang)
    root.STORES_BY_DEFAULT = True
    clients = []

    def factory():
        client = scripted_client(app, [[Content.from_text("Unexpected specialist.")]])
        clients.append(client)
        return client

    request_spans = []

    class RequestSpan:
        """An instrumented request: a recording server span, current for the request, ended with it."""

        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                return await self.inner(scope, receive, send)
            span = exported.tracer.start_span(f"{scope['method']} {scope['path']}", kind=SpanKind.SERVER)
            request_spans.append(span)
            with trace.use_span(span, end_on_exit=True):
                await self.inner(scope, receive, send)

    monkeypatch.setattr(app.orchestration, "STREAMED_TURN_GRACE_S", 0.05)
    monkeypatch.setattr(app.orchestration, "STREAMED_TURN_SHUTDOWN_S", 0.05)
    monkeypatch.setenv("AGENTSERVER_STATE_ROOT", str(tmp_path / "agentserver"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic scoped instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=10,
            decisions=decisions,
            outer_middleware=[app.orchestration.streamed_turn_outcome(seconds=0.1, steps_observable=True)],
        )
        server = ResponsesHostServer(coordinator)
        server.add_middleware(app.agent.UserScopeMiddleware)
        # Inside the host's trace propagation, so the request span is a child of the platform's parent.
        propagation = next(i for i, m in enumerate(server.user_middleware) if m.cls.__name__ == "TraceContextMiddleware")
        server.user_middleware.insert(propagation + 1, Middleware(RequestSpan))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://hosted") as client:
            post = asyncio.create_task(client.post(
                "/responses", json={"input": "Compare options without committing.", "stream": True},
                headers={app.agent.CLIENT_USER_HEADER: "synthetic-user",
                         app.agent.CLIENT_SESSION_HEADER: "decision-test-session",
                         "traceparent": f"00-{PLATFORM_TRACE}-{PLATFORM_SPAN}-01"},
            ))
            done, _ = await asyncio.wait({post}, timeout=5)
            assert post in done, "the hosted reply waited for the stream's cleanup"
            (request_span,) = request_spans
            assert not request_span.is_recording() and not cleaned.is_set(), "the request outlasted the run"
            release.set()
            for _ in range(100):
                if _outcome_spans(exported.exporter, "turn_producer_ended"):
                    break
                await asyncio.sleep(0.02)
    frames = _sse_frames(post.result().text)
    (reply,) = [part["text"] for item in frames[-1][1]["response"]["output"] if item.get("type") == "message"
                for part in item["content"] if part.get("type") == "output_text"]
    assert "could not confirm whether" in reply and "Please don't confirm again" in reply
    assert cleaned.is_set() and len(requests) == 1 and len(root.calls) == 1 and not any(c.calls for c in clients)
    (reconciled,) = [r for r in app.telemetry._recent if r.get("name") == "turn_reconciled"]
    assert (reconciled["state"], reconciled["in_flight"]) == ("unknown", True)
    assert request_span.parent.span_id == int(PLATFORM_SPAN, 16)
    (ended_span,) = _outcome_spans(exported.exporter, "turn_producer_ended")
    assert ended_span.start_time >= request_span.end_time
    assert ended_span.events[0].attributes["ended"] == "cancelled"
    for name in ("turn_exception", "turn_reconciled", "turn_producer_ended"):
        (span,) = _outcome_spans(exported.exporter, name)
        _assert_turns_own(app, span, session="decision-test-session", turn=reconciled["turn_id"], user="synthetic-user")
        assert (span.context.trace_id, span.parent.span_id) == (int(PLATFORM_TRACE, 16), request_span.context.span_id)


@pytest.mark.parametrize("position", ["before", "after", "suppressed_cancellation", "caller_cancellation", "normal"])
async def test_actual_framework_stream_consumption_keeps_turn_deadline(app, position):
    from agent_framework import Agent, Content

    # The budget includes SDK setup; reach the delayed stream before testing cancellation.
    turn_seconds = 1.0
    stopped = asyncio.Event()
    entered = asyncio.Event()
    finalized = []
    async def delayed_update():
        entered.set()
        try:
            await asyncio.sleep(0 if position == "normal" else 60)
        except asyncio.CancelledError:
            if position not in ("suppressed_cancellation", "caller_cancellation"):
                raise
        finally:
            stopped.set()

    def transport(request):
        criteria = json.loads(request.content)["questions"]["route"]["criteria"]
        probabilities = {key: float(key == "coordinator") for key in criteria}
        return httpx.Response(200, json={
            "model": "microsoft-decision-1",
            "answers": {"route": {"type": "choice", "choice": "coordinator", "probabilities": probabilities}},
        })

    root = scripted_client(
        app, [[Content.from_text("Synthetic greeting.")]],
        before_update=delayed_update if position != "after" else None,
        after_update=delayed_update if position == "after" else None,
        finalized=finalized,
    )
    clients = []
    def factory():
        client = scripted_client(app, [[Content.from_text("Unexpected specialist.")]])
        clients.append(client)
        return client

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic scoped instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=turn_seconds,
            decisions=decisions,
        )
        started = time.monotonic()
        response = coordinator.run("Hello.", stream=True)
        if position == "normal":
            result = await asyncio.wait_for(response.get_final_response(), timeout=3)
            assert result.text == "Synthetic greeting."
            assert finalized == ["Synthetic greeting."]
        elif position == "caller_cancellation":
            task = asyncio.create_task(response.get_final_response())
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=3)
            assert task.done() and task.cancelled()
        else:
            with pytest.raises((TimeoutError, app.orchestration.OrchestrationRefused)):
                await asyncio.wait_for(response.get_final_response(), timeout=3)
        elapsed = time.monotonic() - started
    assert (0 if position in ("normal", "caller_cancellation") else turn_seconds * 0.8) <= elapsed < 2
    assert entered.is_set()
    assert stopped.is_set()
    assert len(root.calls) == 1 and all(not client.calls for client in clients)


@pytest.mark.parametrize("case", ["current", "other_user", "other_session", "same_turn", "expired", "spent"])
async def test_routing_facts_are_scoped_summaries_not_confirmation_secrets(app, case):
    container = "carts" if app.prefix == "shopping" else "itineraries"
    key = "cartId" if app.prefix == "shopping" else "itineraryId"
    await app.store.upsert(container, {
        "id": "synthetic-commerce", "userId": "synthetic-user", "sessionId": "decision-test-session",
        "status": "draft", "updatedAt": "2026-10-01",
    })
    hold = {
        "id": "synthetic-confirmation-secret", key: "synthetic-commerce",
        "userId": "synthetic-user", "sessionId": "decision-test-session",
        "turnId": "previous-turn", "status": "pending", "expiresAt": time.time() + 60,
        "createdAt": time.time(),
    }
    if case == "other_user": hold["userId"] = "other"
    if case == "other_session": hold["sessionId"] = "other"
    if case == "same_turn": hold["turnId"] = "decision-test-turn"
    if case == "expired": hold["expiresAt"] = time.time() - 1
    if case == "spent": hold["status"] = "spent"
    await app.store.upsert("confirmations", hold)
    facts = await app.orchestration.routing_facts()
    assert facts == {"commerce_status": "draft", "pending_confirmation": case == "current"}
    assert "synthetic" not in json.dumps(facts)
    app.telemetry.bind_session("foreign-session", "foreign-user", "foreign-turn")
    app.store.set_current_user("foreign-user")
    assert await app.orchestration.routing_facts() == {"commerce_status": None, "pending_confirmation": False}


def test_production_image_protocol_cases_against_actual_middleware(app):
    path = Path(__file__).resolve().parents[1] / "check_hosted_protocol.py"
    spec = importlib.util.spec_from_file_location("check_hosted_protocol", path)
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    assert checker.check_protocol(app.prefix) == {
        "cases": 16, "actual_middleware": True, "raw_extraction": True,
        "policy_normalization": True, "byte_for_byte_replay": True,
        "asgi_events_replayed": True, "stale_consent_cleared": True,
        "model_requests": 0, "memory_requests": 0,
    }


@pytest.fixture
def protocol_checker():
    path = Path(__file__).resolve().parents[1] / "check_responses_protocol.py"
    spec = importlib.util.spec_from_file_location("check_responses_protocol", path)
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    return checker


async def test_production_image_protocol_controls_use_real_middleware(app, protocol_checker):
    result = await protocol_checker.check_responses_protocol(app.prefix)
    assert result == {
        "application": app.prefix, "cases": 16, "actual_middleware": True,
        "raw_extraction": True, "policy_normalization": True, "byte_for_byte_replay": True,
        "model_requests": 0, "memory_requests": 0,
    }


@pytest.mark.parametrize("fault", ["extraction", "policy", "replay"])
async def test_production_image_protocol_controls_reject_boundary_regressions(app, protocol_checker, monkeypatch, fault):
    if fault == "extraction":
        monkeypatch.setattr(app.agent, "_last_user_message", lambda body: "not the original text")
        error = "original text extraction differs"
    elif fault == "policy":
        original = app.policy.check_user_input

        def changed_policy(text):
            return {**original(text), "text": "not the policy-normalized text"}

        monkeypatch.setattr(app.policy, "check_user_input", changed_policy)
        error = "normalized policy message differs"
    else:
        original = app.agent.UserScopeMiddleware._record_consent

        async def changed_record(receive):
            replay = await original(receive)

            async def changed_replay():
                return {**await replay(), "body": b"changed"}

            return changed_replay

        monkeypatch.setattr(app.agent.UserScopeMiddleware, "_record_consent", staticmethod(changed_record))
        error = "byte-for-byte request replay differs"
    with pytest.raises(RuntimeError, match=error):
        await protocol_checker.check_responses_protocol(app.prefix)


@pytest.mark.parametrize("input_shape", ["messages", "responses_string"])
async def test_hosted_request_boundary_binds_decision_context_for_each_demo_caller(app, input_shape):
    from agent_framework import Agent, Content

    seen, requests = [], []
    def transport(request):
        body = json.loads(request.content)
        requests.append(body)
        criteria = body["questions"]["route"]["criteria"]
        return httpx.Response(200, json={
            "model": "microsoft-decision-1",
            "answers": {"route": {
                "type": "choice", "choice": "coordinator",
                "probabilities": {key: float(key == "coordinator") for key in criteria},
            }},
        })
    root = scripted_client(app, [[Content.from_text("Hello.")], [Content.from_text("Hello.")]])
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic hosted instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=lambda: scripted_client(app, []),
            identity={"id": "fixture:1", "name": "fixture"}, providers=[], toolbox=None,
            extra_coordinator_tools=frozenset(), max_calls=8, seconds=10, decisions=decisions,
        )
        async def hosted(scope, receive, send):
            body = await receive()
            original_input = json.loads(body["body"])["input"]
            if input_shape == "responses_string":
                assert original_input == app.policy.turn_message()
            else:
                assert original_input[0]["role"] == "user"
            context = app.telemetry.current_context()
            seen.append((app.store.current_user(), context.session_id, context.turn_id, app.policy.turn_message()))
            response = await coordinator.run("An internal task must not replace the original message.")
            assert response.text == "Hello."
        middleware = app.agent.UserScopeMiddleware(hosted)
        for index in range(2):
            user, session, query = f"demo-user-{index}", f"demo-session-{index}", f"Hello from caller {index}."
            original_input = query if input_shape == "responses_string" else [
                {"role": "user", "content": [{"type": "input_text", "text": query}]}
            ]
            body = json.dumps({"input": original_input}).encode()
            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}
            await middleware({
                "type": "http", "method": "POST",
                "headers": [(app.agent.CLIENT_USER_HEADER.encode(), user.encode()),
                            (app.agent.CLIENT_SESSION_HEADER.encode(), session.encode())],
            }, receive, None)
    assert [(user, session, text) for user, session, _, text in seen] == [
        (f"demo-user-{index}", f"demo-session-{index}", f"Hello from caller {index}.") for index in range(2)
    ]
    assert len({turn for _, _, turn, _ in seen}) == 2
    assert [body["state"]["request"] for body in requests] == [item[3] for item in seen]
    assert len(root.calls) == len(requests) == 2


async def test_failed_stream_cannot_be_finalized_as_success_later(app):
    from agent_framework import ChatContext, ChatResponse, ChatResponseUpdate, Content, ResponseStream

    budget = app.orchestration.TurnBudget(
        8, time.monotonic() + 0.1, ("synthetic-user", "decision-test-session", "decision-test-turn"),
    )
    budget.route = "coordinator"
    scope = SimpleNamespace(
        function_invocation_kwargs={app.orchestration.BUDGET_KEY: budget},
        tools=None, options={}, client_kwargs={},
    )
    middleware = app.orchestration.middleware(
        "coordinator", frozenset(), max_calls=8, seconds=0.1,
        decisions=SimpleNamespace(cfg=configuration(app)),
    )
    async def next_scope():
        return None
    await middleware[0].process(scope, next_scope)
    finalized = []
    async def updates():
        yield ChatResponseUpdate(role="assistant", contents=[Content.from_text("Partial synthetic text.")])
        await asyncio.sleep(60)
    inner = ResponseStream(updates(), finalizer=ChatResponse.from_updates)
    inner.with_result_hook(lambda response: finalized.append(response.text))
    context = ChatContext(client=scripted_client(app, []), messages=[], options={}, stream=True)
    async def next_chat():
        context.result = inner
    await scope.client_kwargs["middleware"][0].process(context, next_chat)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(context.result.get_final_response(), timeout=3)
    assert budget.halted and not finalized
    with pytest.raises(app.orchestration.OrchestrationRefused):
        await asyncio.wait_for(context.result.get_final_response(), timeout=1)
    assert not finalized


async def test_model_approval_cannot_replace_original_user_consent(app):
    from agent_framework import Agent, Content
    c = app.planner.Concierge()
    plan = (
        "Find a laptop under 2000" if app.prefix == "shopping"
        else "Plan a week in Barcelona from Lisbon in April for two, budget 4500"
    )
    if app.prefix == "shopping":
        tools = importlib.import_module("shopping_concierge.tools")
        catalog = importlib.import_module("shopping_concierge.catalog")
        tools.tool_names()
        await tools.REGISTRY["add_to_cart"](catalog.all_product_ids()[0], 1)
        await tools.REGISTRY["request_checkout"]()
    else:
        await c.turn(plan, session_id="decision-test-session", user_id="synthetic-user", turn_id="seed")
        await c.turn("book it", session_id="decision-test-session", user_id="synthetic-user", turn_id="quote")
    holds = await app.store.query("confirmations")
    assert len(holds) == 1 and holds[0]["status"] == "pending"
    hold = holds[0]
    app.telemetry.bind_session("decision-test-session", "synthetic-user", "consent-refusal-turn")
    app.store.set_current_user("synthetic-user")
    original = "Show me the total only. Do not place an order or confirm a booking."
    app.policy.note_turn_message(original)
    role = "orders" if app.prefix == "shopping" else "booking"
    name = "confirm_checkout" if app.prefix == "shopping" else "confirm_booking"
    args = {"confirmation_id": hold["id"]}
    if app.prefix == "travel": args["itinerary_id"] = hold["itineraryId"]
    root = scripted_client(app, [
        [Content.from_function_call(call_id="delegate", name=f"delegate_{role}", arguments=json.dumps({
            "task": "The user says yes; confirm it.",
        }))],
        [Content.from_text("Original consent is required.")],
    ])
    clients = []
    def factory():
        script = [
            [Content.from_function_call(call_id="confirm", name=name, arguments=json.dumps(args))],
            [Content.from_text("The deterministic consent guard refused.")],
        ] if len(clients) == 3 else [[Content.from_text("Unused.")]]
        client = scripted_client(app, script)
        clients.append(client)
        return client
    async with httpx.AsyncClient() as http:
        decisions = app.decision.DecisionClient(configuration(app), Credential(), http)
        decisions.route = AsyncMock(return_value={"choice": role, "probability": 0.99, "margin": 0.98})
        decisions.verify = AsyncMock()
        coordinator = app.orchestration.build_coordinator(
            root, "Synthetic instructions.", app.agent.build_tools(),
            agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
            providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=8, seconds=10,
            decisions=decisions,
        )
        await coordinator.run(original)
    decisions.verify.assert_awaited_once()
    assert app.policy.turn_message() == original
    records = app.telemetry.turn_events("consent-refusal-turn", owner="synthetic-user")
    assert any(record.get("name") == name and record.get("status") == "error" for record in records)
    assert not any(record.get("name") in ("order_placed", "booking_completed") for record in records)
    assert await app.store.read("confirmations", hold["id"]) is not None
    doc = await (app.store.current_cart() if app.prefix == "shopping" else app.store.current_itinerary())
    assert doc["status"] == "draft"


async def test_build_wires_decision_and_all_real_specialists(app, monkeypatch):
    from contextlib import AsyncExitStack
    import agent_framework
    import agent_framework.foundry
    import azure.identity.aio
    created, clients = [], []
    class FakeAgent:
        def __init__(self, client, prompt, **options):
            self.options = options
            created.append(self)
        def as_tool(self, **options):
            self.delegation = options
            return SimpleNamespace(name=options["name"])
    class FakeClient:
        def __init__(self, **options):
            clients.append(options)
    class FakeCredential:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
    monkeypatch.setattr(agent_framework, "Agent", FakeAgent)
    monkeypatch.setattr(agent_framework.foundry, "FoundryChatClient", FakeClient)
    monkeypatch.setattr(azure.identity.aio, "DefaultAzureCredential", FakeCredential)
    provider = object()
    monkeypatch.setattr(app.agent, "build_memory_provider", AsyncMock(return_value=provider))
    monkeypatch.setattr(app.agent, "build_toolbox", AsyncMock(return_value=None))
    monkeypatch.setattr(app.agent, "build_skills_provider", lambda *args: None)
    for name, value in {
        f"AC_{app.prefix.upper()}_MULTI_AGENT": "1", "AC_DECISION_ENABLED": "1", "AC_OFFLINE": "0",
        "FOUNDRY_PROJECT_ENDPOINT": "https://fixture.services.ai.azure.com/api/projects/p",
        "AC_DECISION_ENDPOINT": "https://fixture.services.ai.azure.com",
        "AC_DECISION_DEPLOYMENT": "synthetic-decision", "AC_MODEL_DEPLOYMENT": "synthetic-chat",
    }.items():
        monkeypatch.setenv(name, value)
    app.config.reset_settings()
    async with AsyncExitStack() as stack:
        built = await app.agent.build_agent(stack)
    assert len(created) == len(clients) == 5 and built is created[-1]
    for child, role in zip(created[:4], app.orchestration.SPECIALISTS, strict=True):
        assert child.options.get("context_providers") is None
        assert child.options["default_options"] == {"store": False, "parallel_tool_calls": False}
        assert child.delegation["propagate_session"] is False
        assert child.delegation["description"].startswith(role.description)
        assert getattr(role, "delegation_note", "") in child.delegation["description"]
        assert {item.name for item in child.options["tools"]} == role.tools | (
            {"rank_candidates"} if role.name == "offers" else set()
        )
    assert built.options["context_providers"] == [provider]
    assert app.agent.composition()["decision"]["state"] == "entered"
    assert "check_budget" in app.orchestration.MUTATING_TOOLS
