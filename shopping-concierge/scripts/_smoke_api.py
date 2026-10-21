"""Throwaway: exercise every API route against a running server.

Run the server first:

    PYTHONIOENCODING=utf-8 AC_FORCE_MEMORY_STORE=1 AC_OFFLINE=1 \
      AC_TELEMETRY_DIR=/tmp/ac-sapi PYTHONPATH=src AC_API_PORT=8098 \
      AC_API_HOST=127.0.0.1 <venv-python> -m shopping_concierge.api

Deleted once ``tests/test_api.py`` covers the same ground with assertions.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx

BASE = os.environ.get("AC_SMOKE_BASE", "http://127.0.0.1:8098")
SESSION = "smoke-api-1"
USER = "smoke-api-shopper"
HEADERS = {"x-client-user-id": USER}

FAILURES: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{' — ' + detail if detail else ''}")
    if not ok:
        FAILURES.append(label)


async def stream_turn(client: httpx.AsyncClient, message: str) -> tuple[dict, list[dict]]:
    """POST /api/chat/stream, returning (done payload, activity records)."""
    activity: list[dict] = []
    done: dict = {}
    body = {"message": message, "session_id": SESSION}
    async with client.stream("POST", "/api/chat/stream", json=body, headers=HEADERS) as r:
        r.raise_for_status()
        event = ""
        async for line in r.aiter_lines():
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                payload = json.loads(line[6:])
                if event == "activity":
                    activity.append(payload)
                elif event == "done":
                    done = payload
                elif event == "error":
                    raise RuntimeError(f"stream error: {payload}")
    return done, activity


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE, timeout=120.0) as client:
        print("\n== health / config ==")
        h = (await client.get("/api/health")).json()
        check("health ok", h["status"] == "ok", f"mode={h['mode']} store={h['store'].get('backend')}")
        check("simulated flagged", h["simulated"] is True)
        check("no secrets in config", not any(
            "KEY" in k.upper() or "CONNECTION_STRING" in k.upper()
            for k, v in h["config"].items() if isinstance(v, str) and len(str(v)) > 40
        ), f"{len(h['config'])} config keys")

        c = (await client.get("/api/config")).json()
        check("config carries suggestions", len(c["suggestions"]) >= 4)
        check("config is shopping", c["solution"] == "shopping", c["agent"])

        print("\n== conversation (streamed) ==")
        done, activity = await stream_turn(client, "I need headphones for long flights, budget $300")
        check("turn 1 replied", bool(done.get("reply")), done.get("reply", "")[:70])
        check("turn 1 shows products", bool(done.get("products")), f"{len(done.get('products') or [])} shown")
        check("turn 1 streamed activity", len(activity) > 0, f"{len(activity)} records")
        kinds = sorted({a.get("kind") for a in activity})
        check("activity has tool records", "tool" in kinds, f"kinds={kinds}")
        leaked = [k for a in activity for k in a if k not in (
            "ts", "turn_id", "arguments", "detail",
        ) and k not in __import__("shopping_concierge.api", fromlist=["x"]).PUBLIC_EVENT_FIELDS]
        check("activity carries no unlisted fields", not leaked, str(sorted(set(leaked))))
        turn_id = done["turn_id"]

        done2, _ = await stream_turn(client, "add it")
        check("turn 2 built a cart", bool(done2.get("cart")), str((done2.get("cart") or {}).get("cart_id")))

        print("\n== non-streamed chat ==")
        r = await client.post(
            "/api/chat", json={"message": "what's in my cart?", "session_id": SESSION}, headers=HEADERS
        )
        plain = r.json()
        check("plain chat same shape", set(plain) == set(done), "")
        check("plain chat sees the cart", bool(plain.get("cart")))

        print("\n== session state (reconnect) ==")
        s = (await client.get(f"/api/session/{SESSION}", headers=HEADERS)).json()
        check("session returns cart", bool(s.get("cart")), f"lines={(s.get('cart') or {}).get('line_count')}")
        check("session returns shown products", bool(s.get("products")), f"{len(s.get('products') or [])}")
        check("session returns activity", len(s.get("activity") or []) > 0, f"{len(s.get('activity') or [])}")

        # Same session id, different shopper. The id is short and travels in a URL, so
        # "guessed it" is the realistic case — and the answer has to be the same empty
        # shape as a session that never existed, on all three fields and not just the
        # cart. The activity feed is the one that was leaking.
        other = (await client.get(f"/api/session/{SESSION}", headers={"x-client-user-id": "someone-else"})).json()
        check("other shopper sees no cart", other.get("cart") is None, "isolation")
        check("other shopper sees no products", not other.get("products"), "isolation")
        check("other shopper sees no activity", not other.get("activity"), "isolation")

        print("\n== trace ==")
        t = (await client.get(f"/api/turn/{turn_id}/trace", headers=HEADERS)).json()
        check("trace found", len(t["events"]) > 0, f"{len(t['events'])} events, trace={t['trace_id'][:12]}")
        missing = (await client.get("/api/turn/deadbeef0000/trace", headers=HEADERS)).status_code
        check("unknown trace 404s", missing == 404, str(missing))
        # A real turn id, the wrong shopper: 404, identical to the line above. Anything
        # that distinguished the two would confirm the id exists.
        stolen = (await client.get(
            f"/api/turn/{turn_id}/trace", headers={"x-client-user-id": "someone-else"},
        )).status_code
        check("another shopper's trace 404s", stolen == 404, str(stolen))

        print("\n== checkout gate ==")
        gate, _ = await stream_turn(client, "check out")
        check("checkout asks first", bool(gate.get("pending_confirmation")), str(gate.get("pending_confirmation")))
        check("no order yet", not gate.get("order"))
        placed, _ = await stream_turn(client, "yes please")
        check("order placed on confirm", bool(placed.get("order")),
              str((placed.get("order") or {}).get("order_reference")))

        print("\n== kpi ==")
        k = (await client.get("/api/kpi")).json()
        check("kpi has funnel", len(k["funnel"]) == 5, str([f["key"] for f in k["funnel"]]))
        check("kpi counted this session", k["business_kpis"]["orders"] >= 1,
              f"orders={k['business_kpis']['orders']} sessions={k['provenance']['sessions']}")
        md = (await client.get("/api/kpi/markdown")).json()["markdown"]
        check("kpi markdown renders", "Business KPIs" in md, f"{len(md)} chars")

        print("\n== reset ==")
        # Carries the header: a reset is scoped to the caller, so without it this would
        # cheerfully return ``{"reset": true}`` having dropped the *demo* shopper's
        # thread and left this one exactly where it was.
        d = (await client.delete(f"/api/session/{SESSION}", headers=HEADERS)).json()
        check("reset acknowledged", d["reset"] is True)

    print()
    if FAILURES:
        print(f"RESULT: FAIL — {len(FAILURES)} check(s): {FAILURES}")
        sys.exit(1)
    print("RESULT: PASS — all checks")


if __name__ == "__main__":
    asyncio.run(main())
