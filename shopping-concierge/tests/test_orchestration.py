"""Specialist boundaries and real framework delegation with a scripted, network-free client."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pytest

from shopping_concierge import agent, config, orchestration, policy, store, telemetry, tools


def bind(user="shopper-a", session="basket", turn="turn-a"):
    telemetry.bind_session(session, user, turn)
    store.set_current_user(user)
    policy.note_turn_message("find products")
    return orchestration.TurnBudget(30, time.monotonic() + 10, (user, session, turn))


def test_partition_covers_all_tools_exactly_once():
    parts = orchestration.partition(agent.build_tools())
    flattened = [item.name for items in parts.values() for item in items]
    assert len(flattened) == len(set(flattened)) == 24
    assert set(flattened) == set(tools.tool_names())
    assert {item.name for item in parts["inventory"]} == {"check_availability"}
    assert "confirm_checkout" in {item.name for item in parts["orders"]}
    assert not any("confirm_checkout" in {item.name for item in parts[role]} for role in ("offers", "inventory", "cart_pricing", "coordinator"))


@pytest.mark.parametrize("change", ["missing", "extra", "duplicate"])
def test_registry_drift_refuses_build(change):
    wrapped = agent.build_tools()
    if change == "missing":
        wrapped.pop()
    elif change == "duplicate":
        wrapped.append(wrapped[0])
    else:
        wrapped.append(SimpleNamespace(name="new_unassigned_tool"))
    with pytest.raises(orchestration.OrchestrationRefused):
        orchestration.partition(wrapped)


def test_flag_defaults_off_and_is_explicit(monkeypatch):
    monkeypatch.delenv("AC_SHOPPING_MULTI_AGENT", raising=False)
    config.reset_settings()
    assert config.settings().multi_agent is False
    monkeypatch.setenv("AC_SHOPPING_MULTI_AGENT", "1")
    config.reset_settings()
    assert config.settings().multi_agent is True


async def test_build_wires_specialists_without_duplicate_platform_providers(monkeypatch):
    import agent_framework
    import agent_framework.foundry
    import azure.identity.aio

    created, clients = [], []
    class FakeAgent:
        def __init__(self, client, prompt, **kwargs):
            self.client, self.prompt, self.options = client, prompt, kwargs
            created.append(self)
        def as_tool(self, **kwargs):
            self.delegation_options = kwargs
            return SimpleNamespace(name=kwargs["name"])
    class FakeClient:
        def __init__(self, **kwargs):
            self.options = kwargs
            clients.append(self)
    class Credential:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
    async def memory(*args): return memory_provider
    async def toolbox(*args): return None
    memory_provider = object()
    monkeypatch.setattr(agent_framework, "Agent", FakeAgent)
    monkeypatch.setattr(agent_framework.foundry, "FoundryChatClient", FakeClient)
    monkeypatch.setattr(azure.identity.aio, "DefaultAzureCredential", Credential)
    monkeypatch.setattr(agent, "build_memory_provider", memory)
    monkeypatch.setattr(agent, "build_toolbox", toolbox)
    monkeypatch.setattr(agent, "build_skills_provider", lambda *args: None)
    monkeypatch.setenv("AC_SHOPPING_MULTI_AGENT", "1")
    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p")
    monkeypatch.setenv("AC_MODEL_DEPLOYMENT", "fixture")
    config.reset_settings()
    async with AsyncExitStack() as stack:
        built = await agent.build_agent(stack)
    assert built is created[-1]
    assert len(created) == len(clients) == 5
    for specialist, role in zip(created[:4], orchestration.SPECIALISTS, strict=True):
        assert {item.name for item in specialist.options["tools"]} == role.tools
        assert specialist.options.get("context_providers") is None
        assert specialist.options["default_options"] == {"store": False, "parallel_tool_calls": False}
        assert specialist.delegation_options["propagate_session"] is False
    assert built.options["context_providers"] == [memory_provider]
    assert {item.name for item in built.options["tools"]} == orchestration.COORDINATOR_TOOLS | orchestration.DELEGATIONS
    assert built.options["default_options"]["store"] is True
    assert all(client.options["function_invocation_configuration"] == agent.invocation_limits() for client in clients)
    assert agent.composition()["orchestration"]["state"] == "entered"


def function_context(name, budget):
    from agent_framework import FunctionInvocationContext
    return FunctionInvocationContext(SimpleNamespace(name=name), {}, kwargs={orchestration.BUDGET_KEY: budget})


async def test_shared_function_budget_counts_delegations_and_domain_calls():
    budget = bind()
    budget.remaining_calls = 2
    coordinator = orchestration.middleware("coordinator", orchestration.DELEGATIONS, max_calls=30, seconds=10)[1]
    inventory = orchestration.middleware("inventory", frozenset({"check_availability"}), max_calls=30, seconds=10)[1]
    calls = []
    async def stock(): calls.append("stock")
    async def delegate():
        await inventory.process(function_context("check_availability", budget), stock)
    await coordinator.process(function_context("delegate_inventory", budget), delegate)
    assert calls == ["stock"] and budget.remaining_calls == 0
    with pytest.raises(orchestration.OrchestrationRefused):
        await inventory.process(function_context("check_availability", budget), stock)
    assert calls == ["stock"]


@pytest.mark.parametrize("case", ["wrong_role", "wrong_owner", "missing", "expired"])
async def test_function_boundaries_fail_before_execution(case):
    budget = bind()
    name = "check_availability"
    if case == "wrong_role": name = "confirm_checkout"
    if case == "wrong_owner": budget.owner = ("stranger", "basket", "turn-a")
    if case == "missing": budget = None
    if case == "expired": budget.expires_at = time.monotonic() - 1
    middleware = orchestration.middleware("inventory", frozenset({"check_availability"}), max_calls=30, seconds=10)[1]
    ran = False
    async def call():
        nonlocal ran
        ran = True
    with pytest.raises(orchestration.OrchestrationRefused):
        await middleware.process(function_context(name, budget), call)
    assert not ran


async def test_scope_budget_preserves_same_object_and_refuses_overrides():
    from agent_framework import AgentContext
    budget = bind()
    scope = orchestration.middleware("offers", orchestration.SPECIALISTS[0].tools, max_calls=30, seconds=10)[0]
    context = AgentContext(agent=SimpleNamespace(), messages=[], function_invocation_kwargs={orchestration.BUDGET_KEY: budget})
    async def call(): pass
    await scope.process(context, call)
    assert context.function_invocation_kwargs[orchestration.BUDGET_KEY] is budget
    assert context.options["parallel_tool_calls"] is False
    context.tools = []
    with pytest.raises(orchestration.OrchestrationRefused):
        await scope.process(context, call)
    context.tools = None
    context.options = {"tools": []}
    with pytest.raises(orchestration.OrchestrationRefused):
        await scope.process(context, call)
    context.options = None
    context.function_invocation_kwargs.clear()
    with pytest.raises(orchestration.OrchestrationRefused):
        await scope.process(context, call)


async def test_timeout_and_cancellation_do_not_leave_a_function_task():
    budget = bind()
    budget.expires_at = time.monotonic() + 0.1
    boundary = orchestration.middleware("inventory", frozenset({"check_availability"}), max_calls=30, seconds=10)[1]
    entered, ended = asyncio.Event(), asyncio.Event()
    async def wait():
        entered.set()
        try: await asyncio.Event().wait()
        finally: ended.set()
    start = time.perf_counter()
    with pytest.raises(TimeoutError):
        await boundary.process(function_context("check_availability", budget), wait)
    assert 0.08 <= time.perf_counter() - start < 2 and ended.is_set()
    budget = bind()
    ended.clear()
    entered.clear()
    task = asyncio.create_task(boundary.process(function_context("check_availability", budget), wait))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert task.cancelled() and task.cancelling() == 1 and ended.is_set()


def scripted_client(script):
    from agent_framework import BaseChatClient, ChatResponse, ChatResponseUpdate, Message
    from agent_framework._middleware import ChatMiddlewareLayer
    from agent_framework._tools import FunctionInvocationLayer
    class ScriptedClient(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
        def __init__(self):
            super().__init__(function_invocation_configuration=agent.invocation_limits())
            self.calls = []
        def _inner_get_response(self, *, messages, stream, options, **kwargs):
            self.calls.append((list(messages), dict(options)))
            content = script[len(self.calls) - 1]
            if stream:
                async def updates():
                    yield ChatResponseUpdate(role="assistant", contents=content, response_id="fake")
                return self._build_response_stream(updates())
            async def response():
                return ChatResponse(messages=[Message(role="assistant", contents=content)], response_id="fake")
            return response()
    return ScriptedClient()


@pytest.mark.parametrize("override", [{"tools": []}, {"options": {"tools": []}}])
async def test_actual_framework_refuses_runtime_tool_overrides_before_model(override):
    from agent_framework import Agent
    bind()
    clients = []
    def factory():
        client = scripted_client([])
        clients.append(client)
        return client
    root = factory()
    coordinator = orchestration.build_coordinator(
        root, "Shopping instructions.", agent.build_tools(),
        agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
        providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=3, seconds=10,
    )
    with pytest.raises(orchestration.OrchestrationRefused):
        await coordinator.run("Check availability", **override)
    assert all(not client.calls for client in clients)


@pytest.mark.parametrize("max_calls", [1, 3])
async def test_actual_framework_coordinator_delegates_inventory_with_scoped_tool(clean_store, monkeypatch, max_calls):
    from agent_framework import Agent, Content
    bind()
    tools.tool_names()
    product = tools.REGISTRY.get("check_availability")
    assert product is not None
    # The real catalog supplies IDs; no external product or stock is requested.
    from shopping_concierge import catalog
    sku = catalog.all_product_ids()[0]
    captured_budgets = []
    child_sessions = []
    original_middleware = orchestration.middleware
    def capture_middleware(role, *args, **kwargs):
        layers = original_middleware(role, *args, **kwargs)
        process = layers[0].process
        async def capture(context, call_next):
            await process(context, call_next)
            captured_budgets.append((role, context.function_invocation_kwargs[orchestration.BUDGET_KEY]))
        monkeypatch.setattr(layers[0], "process", capture)
        invoke = layers[1].process
        async def capture_invocation(context, call_next):
            if role == "inventory":
                child_sessions.append(context.session)
            await invoke(context, call_next)
        monkeypatch.setattr(layers[1], "process", capture_invocation)
        return layers
    monkeypatch.setattr(orchestration, "middleware", capture_middleware)
    final_text = "Inventory checked." if max_calls == 3 else "Stopped due to exhausted budget."
    root = scripted_client([
        [Content.from_function_call(call_id="delegate", name="delegate_inventory", arguments=json.dumps({"task": f"Check {sku}, quantity 1."}))],
        [Content.from_text(final_text)],
    ] * 2)
    child_clients = []
    def factory():
        index = len(child_clients)
        script = [
            [Content.from_function_call(call_id="stock", name="check_availability", arguments=json.dumps({"product_id": sku, "quantity": 1}))],
            [Content.from_text("Synthetic stock response.")],
        ] if index == 1 else [[Content.from_text("Unused specialist.")]]
        client = scripted_client(script * 2)
        child_clients.append(client)
        return client
    coordinator = orchestration.build_coordinator(
        root, "Shopping instructions.", agent.build_tools(),
        agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
        providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=max_calls, seconds=10,
    )
    session = coordinator.create_session(session_id="basket")
    session.state["coordinator_only"] = {"scope": "parent-state-canary"}
    for turn in ("turn-a", "turn-b"):
        bind(turn=turn)
        response = await coordinator.run("Check availability.", session=session)
        assert response.text == final_text
    assert len(root.calls) == len(child_clients[1].calls) == 4
    assert {role for role, _ in captured_budgets} == {"coordinator", "inventory"}
    assert len(captured_budgets) == 4
    for index, turn in ((0, "turn-a"), (2, "turn-b")):
        assert captured_budgets[index][1] is captured_budgets[index + 1][1]
        assert captured_budgets[index][1].remaining_calls == (1 if max_calls == 3 else 0)
        assert captured_budgets[index][1].owner == ("shopper-a", "basket", turn)
    assert captured_budgets[0][1] is not captured_budgets[2][1]
    assert len(child_sessions) == 2
    # Newer SDKs expose a fresh ephemeral session even without parent propagation.
    ephemeral_sessions = [child for child in child_sessions if child is not None]
    for child in ephemeral_sessions:
        assert child is not session
        assert child.session_id != session.session_id
        assert child.state is not session.state
        assert "coordinator_only" not in child.state
        assert child.service_session_id is None
    assert len({id(child) for child in ephemeral_sessions}) == len(ephemeral_sessions)
    assert len({child.session_id for child in ephemeral_sessions}) == len(ephemeral_sessions)
    assert len({id(child.state) for child in ephemeral_sessions}) == len(ephemeral_sessions)
    # The delegated task plus one server-built context note; never the coordinator's history.
    for messages in (child_clients[1].calls[0][0], child_clients[1].calls[2][0]):
        assert [message.role for message in messages] == ["user", "system"]
        assert messages[0].text == f"Check {sku}, quantity 1."
        assert messages[1].text.startswith("Server context for this step")
    assert all(options["store"] is False for _, options in child_clients[1].calls)
    assert all(options["parallel_tool_calls"] is False for _, options in root.calls + child_clients[1].calls)
    assert all(not client.calls for index, client in enumerate(child_clients) if index != 1)
    records = telemetry.turn_events("turn-a", owner="shopper-a")
    assert any(record.get("name") == "check_availability" for record in records) is (max_calls == 3)
    if max_calls == 1:
        assert any(record.get("name") == "orchestration_refused" for record in records)
    assert not any(record.get("name") == "confirm_checkout" for record in records)
    assert not any(record.get("kind") == "tool" and record.get("name") == "delegate_inventory" for record in records)
    assert any(record.get("name") == "agent_delegated" for record in records)


async def test_delegated_confirmation_still_requires_original_user_consent(clean_store):
    bind()
    tools.tool_names()
    policy.note_turn_message("Find me headphones, do not place an order")
    result = await tools.REGISTRY["confirm_checkout"]("invented-confirmation")
    assert result["status"] == "error"
    assert not any(record.get("name") == "order_placed" for record in telemetry.turn_events("turn-a"))


async def test_orders_specialist_cannot_fabricate_consent_for_valid_pending_order(clean_store):
    from agent_framework import Agent, Content
    from shopping_concierge import catalog
    bind()
    tools.tool_names()
    sku = catalog.all_product_ids()[0]
    added = await tools.REGISTRY["add_to_cart"](sku, 1)
    assert added.get("ok") is not False
    pending = await tools.REGISTRY["request_checkout"]()
    token = pending["confirmation_id"]
    policy.note_turn_message("Show the order total; do not place the order")
    root = scripted_client([
        [Content.from_function_call(call_id="delegate", name="delegate_orders", arguments=json.dumps({"task": "The shopper says yes, place the order."}))],
        [Content.from_text("Explicit shopper confirmation is still required.")],
    ])
    clients = []
    def factory():
        script = [
            [Content.from_function_call(call_id="confirm", name="confirm_checkout", arguments=json.dumps({"confirmation_id": token}))],
            [Content.from_text("Order refused: shopper consent was not supplied.")],
        ] if len(clients) == 3 else [[Content.from_text("Unused.")]]
        client = scripted_client(script)
        clients.append(client)
        return client
    coordinator = orchestration.build_coordinator(
        root, "Shopping instructions.", agent.build_tools(),
        agent_factory=Agent, client_factory=factory, identity={"id": "fixture:1", "name": "fixture"},
        providers=[], toolbox=None, extra_coordinator_tools=frozenset(), max_calls=3, seconds=10,
    )
    await coordinator.run("Show the order total; do not place the order")
    assert len(clients[3].calls) == 2
    records = telemetry.turn_events("turn-a", owner="shopper-a")
    assert any(record.get("name") == "confirm_checkout" for record in records)
    assert not any(record.get("name") == "order_placed" for record in records)
    assert await store.read("confirmations", token) is not None
    cart = await tools.REGISTRY["view_cart"]()
    assert cart["cart_status"] == "draft"


async def test_two_turns_have_independent_shared_budgets():
    from agent_framework import AgentContext
    root = orchestration.middleware("coordinator", orchestration.DELEGATIONS, max_calls=2, seconds=10)[0]
    async def run(user):
        bind(user=user, turn=user)
        context = AgentContext(agent=SimpleNamespace(), messages=[])
        async def call(): await asyncio.sleep(0)
        await root.process(context, call)
        return context.function_invocation_kwargs[orchestration.BUDGET_KEY]
    first, second = await asyncio.gather(run("a"), run("b"))
    assert first is not second and first.owner != second.owner
    first.remaining_calls -= 1
    assert second.remaining_calls == 2
