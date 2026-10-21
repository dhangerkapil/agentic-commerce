"""Synthetic checks shared by local tests and production-image validation."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import sys
from typing import Any


def check_protocol(application: str) -> dict[str, int | bool]:
    if application not in {"shopping", "travel"}:
        raise ValueError("Unknown application")
    agent = importlib.import_module(f"{application}_concierge.agent")
    policy = importlib.import_module(f"{application}_concierge.policy")
    query = "Compare options only; do not purchase or book."
    approval = "yes, place the order" if application == "shopping" else "yes, book it"
    metadata = {"role": "user", "content": approval}
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"input": query, "stream": True}, query, query),
        ({"input": approval}, approval, approval),
        ({"input": f"  {query}  "}, f"  {query}  ", query),
        ({"input": [{"role": "user", "content": query}]}, query, query),
        ({"input": [{"role": "user", "content": [{"type": "input_text", "text": query}]}]}, query, query),
        ({"input": query, "metadata": metadata}, query, query),
        ({"input": [{"role": "user", "content": query}], "metadata": metadata}, query, query),
        ({"input": [{"role": "assistant", "content": approval}], "metadata": metadata}, "", ""),
        ({"input": [], "metadata": metadata}, "", ""),
        ({"input": "", "metadata": metadata}, "", ""),
        ({"input": "   "}, "", ""),
        ({"input": None, "metadata": metadata}, "", ""),
        ({"input": 42, "metadata": metadata}, "", ""),
        ({"input": {"text": approval}, "metadata": metadata}, "", ""),
        ({"metadata": {"input": approval}}, "", ""),
        ({"messages": [{"role": "assistant", "content": approval}, {"role": "user", "content": query}]}, query, query),
    ]

    async def check(index: int, body: dict[str, Any], extracted: str, recorded: str) -> None:
        raw = json.dumps(body).encode()
        if agent._last_user_message(raw) != extracted:
            raise RuntimeError(f"Protocol case {index}: raw user-text extraction differs")
        messages = [
            {"type": "http.request", "body": raw[:7], "more_body": True},
            {"type": "http.request", "body": raw[7:], "more_body": False},
        ]
        queue = [dict(message) for message in messages]
        replayed, observed = [], []

        async def receive():
            return queue.pop(0)

        async def send(message):
            raise RuntimeError(f"Protocol case {index}: synthetic request was rejected")

        async def downstream(scope, receive, send):
            observed.append(policy.turn_message())
            while True:
                message = await receive()
                replayed.append(message)
                if not message.get("more_body", False):
                    break

        policy.note_turn_message(approval)
        scope = {
            "type": "http", "method": "POST",
            "headers": [
                (agent.CLIENT_USER_HEADER.encode(), b"image-protocol-fixture"),
                (agent.CLIENT_SESSION_HEADER.encode(), b"image-protocol-session"),
            ],
        }
        await agent.UserScopeMiddleware(downstream)(scope, receive, send)
        if observed != [recorded]:
            raise RuntimeError(f"Protocol case {index}: policy-normalized turn text differs")
        if replayed != messages or queue:
            raise RuntimeError(f"Protocol case {index}: original ASGI messages were not replayed exactly")
        if not recorded and policy.reads_as_approval(observed[0]).allowed:
            raise RuntimeError(f"Protocol case {index}: missing current input became consent")

    for index, (body, extracted, recorded) in enumerate(cases, 1):
        asyncio.run(check(index, body, extracted, recorded))
    return {
        "cases": len(cases), "actual_middleware": True, "raw_extraction": True,
        "policy_normalization": True, "byte_for_byte_replay": True,
        "asgi_events_replayed": True, "stale_consent_cleared": True,
        "model_requests": 0, "memory_requests": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("application", choices=("shopping", "travel"))
    parser.add_argument("role", choices=("api", "agent"))
    args = parser.parse_args()
    if sys.platform != "linux" or os.getuid() != 10001:
        raise RuntimeError("This entry point requires the non-root production image")
    cfg = importlib.import_module(f"{args.application}_concierge.config").settings()
    if cfg.memory_enabled or cfg.toolbox_enabled or not cfg.decision_enabled or not cfg.multi_agent:
        raise RuntimeError("Wrong isolated image configuration")
    if cfg.auth_mode != "demo":
        raise RuntimeError("The synthetic ASGI fixture requires explicit demo configuration")
    result = check_protocol(args.application)
    print("D139_PROTOCOL_JSON=" + json.dumps({
        "application": args.application, "role": args.role, **result,
        "scope": "Synthetic ASGI checks in the actual image; not a native cloud conversation",
    }, sort_keys=True))


if __name__ == "__main__":
    main()
