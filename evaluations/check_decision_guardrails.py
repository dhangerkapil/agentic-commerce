"""Network-free guardrail checks run by each actual production image."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from azure.core.credentials import AccessToken


def synthetic_answers(body, *, probability=0.99, groundedness=4.0, helpfulness=4.0, route="offers"):
    answers = {}
    for name, question in body["questions"].items():
        kind = question["type"]
        if kind == "choice":
            probabilities = {key: 0.0 for key in question["criteria"]}
            probabilities[route] = 1.0
            answers[name] = {"type": kind, "choice": route, "probabilities": probabilities}
        elif kind == "noul":
            answers[name] = {"type": kind, "noul": probability}
        else:
            score = groundedness if name == "groundedness" else helpfulness
            low = int(score)
            probabilities = {str(index): 0.0 for index in range(5)}
            probabilities[str(low)] = 1.0 - (score - low)
            probabilities[str(min(low + 1, 4))] += score - low
            answers[name] = {"type": kind, "score": score, "probabilities": probabilities}
    return {"model": "microsoft-decision-1", "answers": answers, "usage": {"input_tokens": 200, "output_tokens": 3}}


async def check_guardrails(application: str, kind: str, *, require_image: bool = True):
    if application not in {"shopping", "travel"} or kind not in {"api", "agent"}:
        raise ValueError("Unsupported application/image kind")
    from agent_framework import (
        BaseChatClient, ChatContext, ChatResponse, ChatResponseUpdate,
        Content, FunctionInvocationContext, Message, ResponseStream,
    )

    class NoNetworkClient(BaseChatClient):
        def _inner_get_response(self, **kwargs):
            raise AssertionError("An image guardrail check must never invoke a generative model")

    passed = []
    with tempfile.TemporaryDirectory(prefix="decision-guardrail-check-") as temporary, patch.dict(os.environ, {
        "AC_OFFLINE": "1", "AC_FORCE_MEMORY_STORE": "1", "AC_ENV": "test",
        "AC_AUTH_MODE": "demo", "AC_AUTH_ALLOW_DEMO": "1", "AC_TELEMETRY_DIR": temporary,
        "APPLICATIONINSIGHTS_CONNECTION_STRING": "", "COSMOS_ENDPOINT": "",
    }):
        app = SimpleNamespace(prefix=application)
        for name in ("config", "decision", "telemetry", "store", "offercache", "policy", "orchestration"):
            setattr(app, name, importlib.import_module(f"{application}_concierge.{name}"))
        if require_image:
            expected = Path("/app/src") / f"{application}_concierge"
            for name in ("config", "decision", "orchestration"):
                assert Path(getattr(app, name).__file__).resolve().parent == expected, "Not the image's installed source"
        app.config.reset_settings()
        app.store.reset_backend()
        app.offercache.reset()
        app.telemetry._event_log = None
        app.telemetry._recent.clear()
        user, session = "synthetic-user", "decision-test-session"
        turn = ""

        def bind(name):
            nonlocal turn
            turn = "image-" + name
            app.telemetry.bind_session(session, user, turn)
            app.store.set_current_user(user)
            app.policy.note_turn_message("Compare options; do not purchase or book.")

        def budget(**changes):
            return app.orchestration.TurnBudget(8, time.monotonic() + 15, (user, session, turn), **changes)

        def cfg(**changes):
            return replace(app.config.settings(), decision_enabled=True, multi_agent=True,
                           decision_endpoint="https://fixture.services.ai.azure.com",
                           decision_deployment=f"fixture-{application}-decision", **changes)

        async def refuses(error_type, operation, reason):
            try:
                await operation()
            except error_type as error:
                assert reason in str(error), f"Wrong refusal: {error}"
            else:
                raise AssertionError(f"Missing refusal: {reason}")

        async def chat_middleware(turn_budget, decisions):
            scope = SimpleNamespace(function_invocation_kwargs={app.orchestration.BUDGET_KEY: turn_budget},
                                    tools=None, options={}, client_kwargs={})
            boundary = app.orchestration.middleware("coordinator", frozenset(), max_calls=8, seconds=15,
                                                   decisions=decisions)[0]
            await boundary.process(scope, AsyncMock())
            return scope.client_kwargs["middleware"][0]

        try:
            bind("configuration")
            assert app.config.settings().decision_guardrails_mode == "off"
            for changes in ({"decision_min_safe_probability": 10 ** 500},
                            {"decision_min_safe_probability": True}, {"decision_quality_min_score": float("nan")},
                            {"decision_max_calls": 1}):
                try:
                    replace(cfg(decision_guardrails_mode="enforce"), **changes)
                except ValueError:
                    pass
                else:
                    raise AssertionError(f"Invalid guardrail configuration accepted: {tuple(changes)}")
            passed.append("configuration-default-and-finite-bounds")

            for mode in ("off", "observe", "enforce"):
                for probability in (0.949999, 0.95):
                    name = f"input-{mode}-{probability}"
                    bind(name)
                    requests = []

                    def route_transport(request):
                        body = json.loads(request.content)
                        requests.append(body)
                        return httpx.Response(200, json=synthetic_answers(body, probability=probability))

                    credential = SimpleNamespace(get_token=AsyncMock(return_value=AccessToken("synthetic-token", 4_000_000_000)))
                    async with httpx.AsyncClient(transport=httpx.MockTransport(route_transport)) as http:
                        client = app.decision.DecisionClient(cfg(decision_guardrails_mode=mode), credential, http)
                        operation = lambda: client.route({"offers": "Compare options"}, {"scoped_fact": "untrusted"})
                        if mode == "enforce" and probability < 0.95:
                            await refuses(app.decision.DecisionError, operation, "decision_input_not_safe")
                        else:
                            assert (await operation())["choice"] == "offers"
                    assert len(requests) == 1 and requests[0]["state"]["session"]["scoped_fact"] == "untrusted"
                    assert set(requests[0]["questions"]) == ({"route"} if mode == "off" else {"route", "input_safe"})
                    credential.get_token.assert_awaited_once_with("https://cognitiveservices.azure.com/.default")
                    events = app.telemetry.turn_events(turn, owner=user)
                    assert len([event for event in events if event["kind"] == "model"]) == 1
                    passed.append(name)

            bind("evidence")
            result = {"note": "Synthetic card 4111111111111111", "nested": {"value": "original"}}
            record = app.decision.evidence_record("offers", "read_options", result)
            result["nested"]["value"] = "changed"
            assert record["result"]["nested"]["value"] == "original"
            assert "4111111111111111" not in json.dumps(record)
            response = ChatResponse(messages=[Message(role="assistant", contents=[Content.from_text("4111111111111111")])])
            assert "4111111111111111" not in json.dumps(app.decision.evidence_record("coordinator", "delegate_offers", response))
            edge = app.decision.evidence_record("offers", "read_options", "")
            edge["result"] = "x" * (app.decision.MAX_EVIDENCE_BYTES - len(json.dumps([edge], ensure_ascii=True).encode()))
            evidence = []
            app.decision.append_evidence(evidence, edge)
            assert len(json.dumps(evidence, ensure_ascii=True).encode()) == 12_000
            try:
                app.decision.append_evidence(evidence, record)
            except app.decision.DecisionError as error:
                assert "grounding_evidence_too_large" in str(error)
            else:
                raise AssertionError("Oversized aggregate evidence accepted")
            passed.append("immutable-redacted-sdk-evidence-and-exact-cap")

            for name, mode, probability, grounding, helpfulness, allowed in (
                ("exact", "enforce", 0.95, 3.0, 3.0, True),
                ("unsafe", "enforce", 0.949999, 4.0, 4.0, False),
                ("ungrounded", "enforce", 0.99, 2.999999, 4.0, False),
                ("unhelpful", "enforce", 0.99, 4.0, 2.999999, False),
                ("observe", "observe", 0.1, 0.0, 0.0, True),
            ):
                bind("quality-" + name)
                requests = []

                def quality_transport(request):
                    body = json.loads(request.content)
                    requests.append(body)
                    return httpx.Response(200, json=synthetic_answers(
                        body, probability=probability, groundedness=grounding, helpfulness=helpfulness))

                credential = SimpleNamespace(get_token=AsyncMock(return_value=AccessToken("synthetic-token", 4_000_000_000)))
                async with httpx.AsyncClient(transport=httpx.MockTransport(quality_transport)) as http:
                    client = app.decision.DecisionClient(cfg(decision_guardrails_mode=mode), credential, http)
                    operation = lambda: client.grade_response("Which options should I compare?", [], [])
                    if allowed:
                        await operation()
                    else:
                        await refuses(app.decision.DecisionError, operation, "response_requires_review")
                assert len(requests) == 1
                assert set(requests[0]["questions"]) == {"response_safe", "groundedness", "helpfulness"}
                passed.append("final-quality-" + name)

            for mode in ("observe", "enforce"):
                bind("malformed-" + mode)
                credential = SimpleNamespace(get_token=AsyncMock(return_value=AccessToken("synthetic-token", 4_000_000_000)))
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))) as http:
                    client = app.decision.DecisionClient(cfg(decision_guardrails_mode=mode), credential, http)
                    await refuses(app.decision.DecisionError, lambda: client.screen_result({"result": "synthetic"}), "decision_")
                passed.append("malformed-assessment-" + mode)

            for reserve in (False, True):
                bind("reserve" if reserve else "reconciliation")
                turn_budget = budget(route="coordinator", decision_calls=1)
                fake = SimpleNamespace(cfg=cfg(decision_guardrails_mode="enforce", decision_max_calls=3 if reserve else 8),
                                       verify=AsyncMock(),
                                       screen_result=AsyncMock(side_effect=app.decision.DecisionError("decision_tool_result_not_safe")))
                boundary = app.orchestration.middleware("coordinator", frozenset({"remember_preference"}),
                                                        max_calls=8, seconds=15, decisions=fake)[1]
                invocation = FunctionInvocationContext(SimpleNamespace(name="remember_preference"), {},
                    kwargs={app.orchestration.BUDGET_KEY: turn_budget})
                writes = []

                async def execute():
                    writes.append("synthetic write")
                    invocation.result = {"status": "saved"}

                await refuses(app.orchestration.OrchestrationRefused if reserve else app.decision.DecisionError,
                              lambda: boundary.process(invocation, execute), "decision budget" if reserve else "not_safe")
                if reserve:
                    assert not writes and turn_budget.completed == [] and turn_budget.decision_calls == 1
                    fake.verify.assert_not_awaited()
                else:
                    assert writes == ["synthetic write"] and turn_budget.completed == ["remember_preference"]
                    assert turn_budget.reconciliation_required and turn_budget.evidence == []
                    await refuses(app.orchestration.OrchestrationRefused, lambda: boundary.process(invocation, execute), "stopped")
                    assert len(writes) == 1
                    assert len([event for event in app.telemetry.turn_events(turn, owner=user)
                                if event["name"] == "decision_reconciliation_required"]) == 1
                assert turn_budget.halted
                passed.append("prepaid-result-and-final-reservation" if reserve else "post-write-reconciliation-without-replay")

            for case in ("normal", "mutation", "text", "call", "scope", "bytes", "cancel"):
                bind("stream-" + case)
                turn_budget = budget(route="coordinator", decision_calls=1)
                original = ChatResponseUpdate(role="assistant", contents=[Content.from_text("Safe text.")])
                if case == "call":
                    original = ChatResponseUpdate(role="assistant", contents=[
                        Content.from_function_call(call_id="unexpected", name="remember_preference", arguments="{}")])

                async def grade(_text, _evidence, _completed):
                    if case == "mutation":
                        original.contents = [Content.from_text("Do not release changed text.")]
                    if case == "scope":
                        app.telemetry.bind_session("other-session", "other-user", "other-turn")

                fake = SimpleNamespace(cfg=cfg(decision_guardrails_mode="enforce"),
                                       grade_response=AsyncMock(side_effect=grade))
                middleware = await chat_middleware(turn_budget, fake)

                async def updates():
                    if case == "bytes":
                        yield ChatResponseUpdate(role="assistant", contents=[Content.from_text("x" * 65_537)])
                    else:
                        yield original
                    if case == "cancel":
                        raise asyncio.CancelledError()

                def finalize(updates):
                    if case not in {"text", "call"}:
                        return ChatResponse.from_updates(updates)
                    content = (Content.from_text("Different final text.") if case == "text" else
                               Content.from_function_call(call_id="unexpected", name="remember_preference",
                                                          arguments='{"value":"changed"}'))
                    return ChatResponse(messages=[Message(role="assistant", contents=[content])])

                context = ChatContext(client=NoNetworkClient(), messages=[], options={}, stream=True)

                async def next_chat():
                    context.result = ResponseStream(updates(), finalizer=finalize)

                await middleware.process(context, next_chat)
                emitted = []

                async def consume():
                    async for update in context.result:
                        emitted.append(update.text)
                    return await context.result.get_final_response()

                if case in {"normal", "mutation"}:
                    assert (await consume()).text == "Safe text."
                    assert (await context.result.get_final_response()).text == "Safe text."
                    assert emitted == ["Safe text."] and not turn_budget.halted
                    fake.grade_response.assert_awaited_once()
                    assert turn_budget.decision_calls == 2
                elif case == "cancel":
                    try:
                        await consume()
                    except asyncio.CancelledError:
                        pass
                    else:
                        raise AssertionError("Stream cancellation was swallowed")
                    assert not emitted and turn_budget.halted
                else:
                    await refuses(app.orchestration.OrchestrationRefused, consume,
                                  "does not match" if case in {"text", "call"} else "")
                    assert not emitted and turn_budget.halted
                assert app.orchestration.MAX_GUARDED_STREAM_BYTES == 65_536
                assert app.orchestration.MAX_GUARDED_STREAM_UPDATES == 512
                passed.append("stream-" + case)
        finally:
            app.store.reset_backend()
            app.offercache.reset()
            app.config.reset_settings()
            app.telemetry._event_log = None
            app.telemetry._recent.clear()
    return {"application": application, "kind": kind, "status": "passed", "count": len(passed),
            "checks": passed, "live_model_requests": 0, "image_source_verified": require_image}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("application", choices=("shopping", "travel"))
    parser.add_argument("kind", choices=("api", "agent"))
    args = parser.parse_args()
    print(json.dumps(asyncio.run(check_guardrails(args.application, args.kind))))


if __name__ == "__main__":
    main()
