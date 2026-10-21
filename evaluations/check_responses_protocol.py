"""Synthetic protocol checks shared by offline tests and production-image validation."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from typing import Any


async def check_responses_protocol(application: str) -> dict[str, Any]:
    if application not in {"shopping", "travel"}:
        raise ValueError("Unexpected application")
    agent = importlib.import_module(application + "_concierge.agent")
    policy = importlib.import_module(application + "_concierge.policy")
    query = "Compare options only; do not purchase or book."
    approval = "yes, place the order" if application == "shopping" else "yes, book it"
    metadata = {"role": "user", "content": approval}
    cases = [
        ("string", {"input": query, "stream": True}, query, query),
        ("approval", {"input": approval}, approval, approval),
        ("whitespace", {"input": "  " + query + "  "}, "  " + query + "  ", query),
        ("user-message", {"input": [{"role": "user", "content": query}]}, query, query),
        ("input-text", {"input": [{"role": "user", "content": [{"type": "input_text", "text": query}]}]}, query, query),
        ("string-metadata", {"input": query, "metadata": metadata}, query, query),
        ("message-metadata", {"input": [{"role": "user", "content": query}], "metadata": metadata}, query, query),
        ("assistant-metadata", {"input": [{"role": "assistant", "content": approval}], "metadata": metadata}, "", ""),
        ("empty-list", {"input": [], "metadata": metadata}, "", ""),
        ("empty-string", {"input": "", "metadata": metadata}, "", ""),
        ("blank-string", {"input": "   "}, "", ""),
        ("null", {"input": None, "metadata": metadata}, "", ""),
        ("number", {"input": 42, "metadata": metadata}, "", ""),
        ("unsupported-object", {"input": {"text": approval}, "metadata": metadata}, "", ""),
        ("metadata-only", {"metadata": {"input": approval}}, "", ""),
        ("legacy", {"messages": [{"role": "assistant", "content": approval}, {"role": "user", "content": query}]}, query, query),
    ]
    for name, body, extracted, recorded in cases:
        raw = json.dumps(body).encode()
        if agent._last_user_message(raw) != extracted:
            raise RuntimeError(f"{application}/{name}: original text extraction differs")
        received = bytearray()
        observed: list[str] = []
        queue = [
            {"type": "http.request", "body": raw[:7], "more_body": True},
            {"type": "http.request", "body": raw[7:], "more_body": False},
        ]

        async def receive():
            return queue.pop(0)

        async def send(message):
            raise RuntimeError(f"{application}/{name}: synthetic request unexpectedly refused")

        async def downstream(scope, receive, send):
            observed.append(policy.turn_message())
            while True:
                message = await receive()
                received.extend(message.get("body", b""))
                if not message.get("more_body", False):
                    break

        policy.note_turn_message(approval)
        scope = {
            "type": "http", "method": "POST",
            "headers": [(agent.CLIENT_USER_HEADER.encode(), b"image-protocol-fixture")],
        }
        await agent.UserScopeMiddleware(downstream)(scope, receive, send)
        if observed != [recorded]:
            raise RuntimeError(f"{application}/{name}: normalized policy message differs")
        if bytes(received) != raw or queue:
            raise RuntimeError(f"{application}/{name}: byte-for-byte request replay differs")
        if not recorded and policy.reads_as_approval(observed[0]).allowed:
            raise RuntimeError(f"{application}/{name}: missing original input became consent")
    return {
        "application": application, "cases": len(cases), "actual_middleware": True,
        "raw_extraction": True, "policy_normalization": True, "byte_for_byte_replay": True,
        "model_requests": 0, "memory_requests": 0,
    }


def main() -> None:
    application, role = sys.argv[1:]
    if application not in {"shopping", "travel"} or role not in {"api", "agent"}:
        raise ValueError("Unexpected image target")
    if sys.platform != "linux" or os.getuid() != 10001:
        raise RuntimeError("This check requires the non-root production image")
    config = importlib.import_module(application + "_concierge.config")
    cfg = config.settings()
    if cfg.memory_enabled or cfg.toolbox_enabled or not cfg.decision_enabled or not cfg.multi_agent:
        raise RuntimeError("Wrong isolated image configuration")
    if cfg.auth_mode != "demo":
        raise RuntimeError("The synthetic ASGI fixture requires explicit demo configuration")
    result = asyncio.run(check_responses_protocol(application))
    print("D139_PROTOCOL_JSON=" + json.dumps({
        **result, "role": role,
        "scope": "Synthetic ASGI controls in the actual image; not a native cloud conversation",
    }, sort_keys=True))


if __name__ == "__main__":
    main()
