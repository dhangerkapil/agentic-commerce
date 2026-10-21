"""Microsoft Agent Framework coordinator and scoped travel specialists."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import policy, store, telemetry

if TYPE_CHECKING:
    from .decision import DecisionClient

BUDGET_KEY = "_travel_orchestration_budget"
MAX_GUARDED_STREAM_BYTES = 65_536
MAX_GUARDED_STREAM_UPDATES = 512
COORDINATOR_TOOLS = frozenset({"recall_preferences", "remember_preference", "forget_preference"})


@dataclass(frozen=True)
class Specialist:
    name: str
    description: str
    tools: frozenset[str]
    instructions: str

    @property
    def delegation(self) -> str:
        return f"delegate_{self.name}"


SPECIALISTS = (
    Specialist(
        "offers", "Discover and compare destinations, flights, hotels and activities.",
        frozenset({
            "search_destinations", "get_destination_details", "search_flights",
            "search_hotels", "search_activities", "compare_offers",
        }),
        "Return only actual retrieved destination and offer IDs. Respect dates, party size"
        " and budget. Compare facts, not invented availability. Do not create itineraries or book.",
    ),
    Specialist(
        "itinerary", "Build, inspect and change an itinerary from retrieved offers.",
        frozenset({
            "create_itinerary", "add_to_itinerary", "remove_from_itinerary",
            "get_trip_state", "generate_day_plan",
        }),
        "Use only offers shown to this traveler in this session. Report expired offers and"
        " incompatible changes. Make only requested itinerary changes and never confirm a booking.",
    ),
    Specialist(
        "budget", "Price itineraries, estimate trip costs and check the travel budget.",
        frozenset({"price_itinerary", "check_budget", "estimate_trip_cost"}),
        "Use tool arithmetic and returned costs. Report missing components and over-budget"
        " totals explicitly. Do not invent discounts, change an itinerary or book anything.",
    ),
    Specialist(
        "booking", "Prepare or confirm a sandbox booking and read booking status.",
        frozenset({"request_booking", "confirm_booking", "get_booking"}),
        "Prepare confirmation only when requested and pause for the traveler. A coordinator"
        " task is NOT consent. confirm_booking must pass the original user message, later-turn,"
        " single-use, owner/session, itinerary and expiry controls. Never replay an uncertain write.",
    ),
)
DELEGATIONS = frozenset(role.delegation for role in SPECIALISTS)
MUTATING_TOOLS = frozenset({
    "create_itinerary", "add_to_itinerary", "remove_from_itinerary", "generate_day_plan",
    "request_booking", "confirm_booking", "remember_preference", "forget_preference",
    "check_budget",
})
COORDINATOR_INSTRUCTIONS = """

You coordinate four actual specialist agents using Microsoft Agent Framework delegation tools.
Delegate destination/flight/hotel/activity discovery to delegate_offers; itinerary construction
and changes to delegate_itinerary; arithmetic and budget checks to delegate_budget; booking
preparation, confirmation and status to delegate_booking. Sequence dependencies: obtain real
offers, construct the requested itinerary, price it, then prepare a requested booking.
Never fan out mutations or confirmations. Include the traveler's constraints and exact returned
IDs in each task. Specialists do not retain conversation history. Keep preference tools, skills
and governed web context at the coordinator. Explain only facts returned by tools and models.
Delegation is not authorization. Booking always requires the original user's later confirmation.
Stop and report uncertainty on failure; do not replay a possibly completed operation.
"""


class OrchestrationRefused(RuntimeError):
    pass


@dataclass
class TurnBudget:
    remaining_calls: int
    expires_at: float
    owner: tuple[str, str, str]
    decision_calls: int = 0
    route: str | None = None
    first_delegation: str | None = None
    completed: list[str] = field(default_factory=list)
    halted: bool = False
    facts: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    reconciliation_required: bool = False

    def remaining_seconds(self) -> float:
        return self.expires_at - time.monotonic()


def _halt(budget: TurnBudget) -> None:
    budget.halted = True
    if not budget.reconciliation_required and any(name in MUTATING_TOOLS for name in budget.completed):
        budget.reconciliation_required = True
        if budget.owner == _owner():
            telemetry.guardrail_event("decision_reconciliation_required", action="reconcile")


def partition(wrapped: list[Any]) -> dict[str, list[Any]]:
    names = [str(getattr(item, "name", "")) for item in wrapped]
    assigned = [name for role in SPECIALISTS for name in role.tools] + list(COORDINATOR_TOOLS)
    if len(set(assigned)) != len(assigned) or set(assigned) != set(names) or len(names) != len(set(names)):
        raise OrchestrationRefused("The specialist tool partition does not match the registered surface")
    by_name = dict(zip(names, wrapped, strict=True))
    return {
        **{role.name: [by_name[name] for name in sorted(role.tools)] for role in SPECIALISTS},
        "coordinator": [by_name[name] for name in sorted(COORDINATOR_TOOLS)],
    }


def _owner() -> tuple[str, str, str]:
    context = telemetry.current_context()
    return context.user_id, context.session_id, context.turn_id


def _refuse(reason: str) -> None:
    telemetry.guardrail_event("orchestration_refused", action="blocked", detail=reason)
    raise OrchestrationRefused(reason)


async def routing_facts() -> dict[str, Any]:
    owner = _owner()
    itinerary = await store.current_itinerary(owner[1], owner[0])
    holds = await store.query("confirmations", owner[0], limit=20) if itinerary else []
    pending = any(
        row.get("userId") == owner[0] and row.get("sessionId") == owner[1]
        and row.get("itineraryId") == itinerary["id"] and row.get("status") == "pending"
        and row.get("turnId") != owner[2] and float(row.get("expiresAt", 0)) > time.time()
        for row in holds
    )
    return {"commerce_status": itinerary.get("status") if itinerary else None, "pending_confirmation": pending}


def middleware(
    role: str, allowed: frozenset[str], *, max_calls: int, seconds: float,
    decisions: DecisionClient | None = None,
) -> list[Any]:
    from agent_framework import (
        AgentContext, AgentMiddleware, ChatContext, ChatMiddleware, ChatResponse, ChatResponseUpdate, Content,
        FunctionInvocationContext, FunctionMiddleware, Message, ResponseStream,
    )
    from .decision import append_evidence, evidence_record

    if type(max_calls) is not int or max_calls < 1 or not math.isfinite(seconds) or seconds <= 0:
        raise OrchestrationRefused("Orchestration limits must be positive and finite")

    guardrails = decisions is not None and decisions.cfg.decision_guardrails_mode != "off"

    def spend_decision(budget: TurnBudget, count: int = 1, *, final_assessment: bool = False) -> None:
        if decisions is None:
            _refuse("Decision service is not configured")
        reserve = 1 if guardrails and not final_assessment else 0
        if budget.decision_calls + count > decisions.cfg.decision_max_calls - reserve or budget.remaining_seconds() <= 0:
            _refuse("The decision budget is exhausted")
        budget.decision_calls += count

    class ScopeBudgetMiddleware(AgentMiddleware):
        async def process(self, context: AgentContext, call_next: Callable) -> None:
            budget = context.function_invocation_kwargs.get(BUDGET_KEY)
            if budget is None:
                if role != "coordinator":
                    _refuse("A specialist must be invoked by its coordinator")
                owner = _owner()
                if not all(owner):
                    _refuse("A scoped traveler, session and turn are required")
                budget = TurnBudget(max_calls, time.monotonic() + seconds, owner)
                context.function_invocation_kwargs[BUDGET_KEY] = budget
            if not isinstance(budget, TurnBudget) or budget.owner != _owner():
                _refuse("The delegated budget belongs to another traveler, session or turn")
            if budget.halted:
                _refuse("This turn has stopped; no further specialist or model calls are permitted")
            if context.tools is not None or "tools" in (context.options or {}):
                _refuse("Run-level tool overrides are not permitted in specialist orchestration")
            context.options = {**(context.options or {}), "parallel_tool_calls": False}
            if role == "coordinator" and decisions is not None and budget.route is None:
                if not policy.turn_message():
                    _refuse("Decision routing requires the original user message")
                routed = False
                try:
                    spend_decision(budget)
                    async with asyncio.timeout(budget.remaining_seconds()):
                        budget.facts = await routing_facts()
                        route = await decisions.route({item.name: item.description for item in SPECIALISTS}, budget.facts)
                    routed = True
                finally:
                    if not routed:
                        _halt(budget)
                confident = (
                    route["probability"] >= decisions.cfg.decision_min_probability
                    and route["margin"] >= decisions.cfg.decision_min_margin
                )
                budget.route = route["choice"] if confident else "coordinator"
                if not confident:
                    telemetry.guardrail_event("decision_abstained", action="clarify")
                instruction = (
                    "Decision-1 requires you to answer conversationally or ask for clarification; do not delegate."
                    if budget.route == "coordinator" else
                    f"Decision-1 selected delegate_{budget.route} for the first specialist handoff."
                    " You must use that handoff first; later steps may use other specialists as needed."
                )
                context.messages = [*context.messages, Message(role="system", contents=[Content.from_text(instruction)])]
            if decisions is not None:
                # Tool-only kwargs are not forwarded to per-round chat middleware.
                existing = context.client_kwargs.get("middleware")
                previous = list(existing) if isinstance(existing, (list, tuple)) else ([] if existing is None else [existing])
                context.client_kwargs["middleware"] = [DecisionRoutingMiddleware(budget), *previous]
            await call_next()
            if decisions is not None and budget.halted:
                _refuse("A decision or specialist failed; this turn cannot report a successful completion")

    class DecisionRoutingMiddleware(ChatMiddleware):
        def __init__(self, budget: TurnBudget):
            self.budget = budget

        async def process(self, context: ChatContext, call_next: Callable) -> None:
            budget = self.budget
            if not isinstance(budget, TurnBudget) or budget.owner != _owner():
                _refuse("Missing or cross-session decision context")
            if budget.halted or budget.remaining_seconds() <= 0:
                _refuse("This decision-controlled turn has stopped")
            required = (
                f"delegate_{budget.route}"
                if role == "coordinator" and budget.route != "coordinator" and budget.first_delegation is None
                else None
            )
            if required:
                context.options["tool_choice"] = {"mode": "required", "required_function_name": required}

                def validate_handoff(response: Any) -> None:
                    calls = [
                        content.name for message in response.messages for content in message.contents
                        if content.type == "function_call"
                    ]
                    if calls != [required]:
                        budget.halted = True
                        _refuse("The model did not return exactly the required first specialist handoff")

                if context.stream:
                    context.stream_result_hooks.append(validate_handoff)
            elif role == "coordinator" and budget.first_delegation is not None:
                context.options["tool_choice"] = "auto"
            assessed_fingerprint: str | None = None

            async def assess_response(response: ChatResponse) -> None:
                nonlocal assessed_fingerprint
                if not guardrails or role != "coordinator":
                    return
                if not isinstance(response, ChatResponse):
                    _refuse("The coordinator did not return an assessable response")
                if any(content.type == "function_call" for message in response.messages for content in message.contents):
                    return

                def fingerprint() -> str:
                    state = [policy.turn_message(), response.text, budget.evidence, budget.completed, budget.owner]
                    return hashlib.sha256(json.dumps(state, ensure_ascii=True, allow_nan=False).encode("utf-8")).hexdigest()

                if budget.owner != _owner() or budget.halted:
                    _refuse("The response assessment belongs to a stopped or different turn")
                before = fingerprint()
                if assessed_fingerprint is not None:
                    if assessed_fingerprint != before:
                        _refuse("The assessed response or its evidence changed")
                    return
                if decisions is None:
                    _refuse("Decision service is not configured")
                spend_decision(budget, final_assessment=True)
                async with asyncio.timeout(budget.remaining_seconds()) as assessment_timeout:
                    await decisions.grade_response(response.text, budget.evidence, budget.completed)
                if (
                    budget.owner != _owner() or budget.halted or budget.remaining_seconds() <= 0
                    or assessment_timeout.expired() or fingerprint() != before
                ):
                    _refuse("The response assessment expired or its scoped evidence changed")
                assessed_fingerprint = before

            complete = False
            try:
                async with asyncio.timeout(budget.remaining_seconds()) as request_timeout:
                    await call_next()
                if context.stream:
                    if not isinstance(context.result, ResponseStream):
                        _refuse("The model did not return a response stream")
                    inner = context.result
                    buffered: list[str] = []

                    def check_stream_budget(timeout: asyncio.Timeout | None = None) -> None:
                        task = asyncio.current_task()
                        if task is not None and task.cancelling():
                            raise asyncio.CancelledError
                        if budget.owner != _owner():
                            _refuse("The decision-controlled stream belongs to a different turn")
                        if budget.halted or budget.remaining_seconds() <= 0 or (timeout is not None and timeout.expired()):
                            _refuse("The decision-controlled stream stopped or exceeded its deadline")

                    async def bounded_updates() -> AsyncIterator[ChatResponseUpdate]:
                        finished = False
                        buffered_bytes = 0
                        try:
                            iterator = aiter(inner)
                            while True:
                                check_stream_budget()
                                try:
                                    # A timeout must not remain active while the consumer handles a yielded update.
                                    async with asyncio.timeout(budget.remaining_seconds()) as pull_timeout:
                                        update = await anext(iterator)
                                except StopAsyncIteration:
                                    check_stream_budget(pull_timeout)
                                    break
                                check_stream_budget(pull_timeout)
                                if guardrails and role == "coordinator":
                                    serialized = update.to_json()
                                    buffered_bytes += len(serialized.encode("utf-8"))
                                    if (
                                        len(buffered) >= MAX_GUARDED_STREAM_UPDATES
                                        or buffered_bytes > MAX_GUARDED_STREAM_BYTES
                                    ):
                                        _refuse("The guarded response stream exceeded its buffer limit")
                                    buffered.append(serialized)
                                else:
                                    yield update
                            if guardrails and role == "coordinator":
                                result = await guarded_final()
                                if required:
                                    validate_handoff(result)
                                for serialized in buffered:
                                    check_stream_budget()
                                    yield ChatResponseUpdate.from_dict(json.loads(serialized))
                            finished = True
                        finally:
                            if not finished:
                                _halt(budget)

                    async def guarded_final() -> ChatResponse:
                        check_stream_budget()
                        async with asyncio.timeout(budget.remaining_seconds()) as final_timeout:
                            result = await inner.get_final_response()
                            if guardrails and role == "coordinator":
                                represented = ChatResponse.from_updates([
                                    ChatResponseUpdate.from_dict(json.loads(item)) for item in buffered
                                ])

                                def calls(response: ChatResponse) -> list[tuple[Any, ...]]:
                                    return [
                                        (content.call_id, content.name, content.arguments)
                                        for message in response.messages for content in message.contents
                                        if content.type == "function_call"
                                    ]

                                if represented.text != result.text or calls(represented) != calls(result):
                                    _refuse("The final response does not match the buffered stream")
                            await assess_response(result)
                        check_stream_budget(final_timeout)
                        return result

                    async def bounded_finalizer(_updates: Sequence[ChatResponseUpdate]) -> ChatResponse:
                        finished = False
                        try:
                            result = await guarded_final()
                            finished = True
                            return result
                        finally:
                            if not finished:
                                _halt(budget)

                    context.result = ResponseStream(bounded_updates(), finalizer=bounded_finalizer)
                if required and not context.stream:
                    validate_handoff(context.result)
                if not context.stream:
                    await assess_response(context.result)
                if budget.halted or budget.remaining_seconds() <= 0 or request_timeout.expired():
                    _refuse("This decision-controlled turn exceeded its deadline")
                complete = True
            finally:
                if not complete:
                    _halt(budget)

    class SpecialistBoundaryMiddleware(FunctionMiddleware):
        async def process(self, context: FunctionInvocationContext, call_next: Callable) -> None:
            name = str(getattr(context.function, "name", ""))
            budget = context.kwargs.get(BUDGET_KEY)
            if not isinstance(budget, TurnBudget) or budget.owner != _owner():
                _refuse("Missing or cross-session orchestration budget")
            complete = False
            try:
                if budget.halted:
                    _refuse("This turn has stopped; further tools are not permitted")
                if name not in allowed:
                    _refuse(f"{role} cannot execute {name}")
                remaining = budget.remaining_seconds()
                if budget.remaining_calls <= 0 or remaining <= 0:
                    _refuse("The shared orchestration budget is exhausted")
                budget.remaining_calls -= 1
                if name in DELEGATIONS:
                    selected = name.removeprefix("delegate_")
                    if decisions is not None and budget.first_delegation is None:
                        if budget.route != selected:
                            _refuse("The first specialist handoff does not match the Decision-1 route")
                        budget.first_delegation = selected
                    telemetry.business_event("agent_delegated", specialist=selected)
                async with asyncio.timeout(remaining):
                    decision_requests = int(name in MUTATING_TOOLS or name == "rank_candidates") + int(guardrails)
                    if decisions is not None and decision_requests:
                        # Reserve the post-result screen before any domain action can execute.
                        spend_decision(budget, decision_requests)
                    if decisions is not None and name in MUTATING_TOOLS:
                        await decisions.verify(role, name, context.arguments, budget.completed, budget.facts)
                    await call_next()
                    if name not in DELEGATIONS:
                        budget.completed.append(name)
                    if guardrails and decisions is not None:
                        if budget.owner != _owner() or budget.halted or budget.remaining_seconds() <= 0:
                            _refuse("The tool result belongs to a stopped or different turn")
                        record = evidence_record(role, name, context.result)
                        await decisions.screen_result(record)
                        if budget.owner != _owner() or budget.halted or budget.remaining_seconds() <= 0:
                            _refuse("The screened result belongs to a stopped or different turn")
                        if name not in DELEGATIONS:
                            append_evidence(budget.evidence, record)
                    complete = True
            except TimeoutError:
                telemetry.guardrail_event("orchestration_timeout", action="interrupted", specialist=role)
                raise
            finally:
                if decisions is not None and not complete:
                    _halt(budget)

    return [ScopeBudgetMiddleware(), SpecialistBoundaryMiddleware()]


def build_coordinator(
    client: Any, prompt: str, wrapped: list[Any], *,
    agent_factory: Callable[..., Any], client_factory: Callable[[], Any],
    identity: Mapping[str, str], providers: list[Any], toolbox: Any | None,
    extra_coordinator_tools: frozenset[str], max_calls: int, seconds: float,
    decisions: DecisionClient | None = None,
) -> Any:
    parts = partition(wrapped)
    delegation_tools = []
    for role in SPECIALISTS:
        ranking = [decisions.rank_tool()] if decisions is not None and role.name == "offers" else []
        allowed = role.tools | (frozenset({"rank_candidates"}) if ranking else frozenset())
        ranking_instruction = (
            " After retrieving two or more candidates, use rank_candidates with 2-5 returned IDs before"
            " recommending a winner. Describe its scores as relative fit, not guaranteed availability."
        ) if ranking else ""
        specialist = agent_factory(
            client_factory(), prompt + "\n\nSpecialist boundary:\n" + role.instructions + ranking_instruction,
            id=f"{identity['id']}:{role.name}", name=f"{identity['name']}-{role.name}",
            description=role.description, tools=[*parts[role.name], *ranking],
            middleware=middleware(role.name, allowed, max_calls=max_calls, seconds=seconds, decisions=decisions),
            default_options={"store": False, "parallel_tool_calls": False},
        )
        delegation_tools.append(specialist.as_tool(
            name=role.delegation, description=role.description, propagate_session=False,
        ))
    coordinator_tools = [*parts["coordinator"], *delegation_tools]
    if toolbox is not None:
        coordinator_tools.append(toolbox)
    return agent_factory(
        client, prompt + COORDINATOR_INSTRUCTIONS, id=identity["id"], name=identity["name"],
        description="Travel coordinator with offers, itinerary, budget and sandbox-booking specialists.",
        tools=coordinator_tools, context_providers=providers or None,
        middleware=middleware(
            "coordinator", COORDINATOR_TOOLS | DELEGATIONS | extra_coordinator_tools,
            max_calls=max_calls, seconds=seconds, decisions=decisions,
        ),
        default_options={"store": True, "parallel_tool_calls": False},
    )
