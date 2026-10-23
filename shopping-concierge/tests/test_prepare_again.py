"""*Prepare again* on an expired approval asks for a new hold, and nothing else.

In the UI rehearsal this control sent "I would like to check out now" while the lapsed
hold was still on screen, and it was routed to Confirm checkout. It now sends a fixed
preparation sentence kept in ``web/src/intents.ts``; these tests read it from there, so
the page and the server's consent gate are checked against the same words.

What must hold: the sentence is not approval; it reaches the preparation tool and never
the confirming one; it retires the lapsed hold and opens exactly one fresh one; it orders
nothing; and the fresh hold is redeemed only by a separate, later approval.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shopping_concierge import api, offline, orchestration, policy, store
from shopping_concierge.agent import CLIENT_USER_HEADER

INTENTS = Path(__file__).resolve().parents[1] / "web" / "src" / "intents.ts"
NEED = "I need headphones for long flights, budget 300"
ADD = "add the Meridian Pulse Plus to my cart"
USER = "prepare-user"
SESSION = "prepare"


def _sentence(name: str) -> str:
    found = re.search(rf"export const {name} = '([^']+)'", INTENTS.read_text(encoding="utf-8"))
    assert found, f"{name} is missing from web/src/intents.ts"
    return found.group(1)


PREPARE = _sentence("PREPARE_CHECKOUT")
CONFIRM = _sentence("CONFIRM_ORDER")
REQUEST = _sentence("REQUEST_CHECKOUT")


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


def _turn(client, message: str) -> dict:
    return client.post(
        "/api/chat", json={"message": message, "session_id": SESSION}, headers={CLIENT_USER_HEADER: USER},
    ).json()


def _holds() -> list[dict]:
    return asyncio.run(store.query("confirmations", USER, limit=20))


def _orders() -> list[dict]:
    return asyncio.run(store.query("orders", USER, limit=20))


def _tools(body: dict) -> list[str]:
    return [c["name"] for c in body.get("tool_calls", [])]


def _quoted(client) -> dict:
    _turn(client, NEED)
    assert _turn(client, ADD)["cart"]["line_count"] >= 1
    quoted = _turn(client, REQUEST)
    assert quoted["pending_confirmation"]["awaiting_user_confirmation"] is True
    (hold,) = _holds()
    return hold


def test_the_preparation_sentence_is_its_own_and_is_not_approval():
    assert len({PREPARE, CONFIRM, REQUEST}) == 3
    assert policy.reads_as_approval(PREPARE).allowed is False
    assert policy.reads_as_approval(CONFIRM).allowed is True
    assert offline.classify(PREPARE, offline.Slots()) == "checkout"


def test_the_orders_specialist_is_told_preparing_is_not_confirming():
    (orders,) = [s for s in orchestration.SPECIALISTS if "request_checkout" in s.tools]
    assert '"prepare a new checkout"' in orders.instructions
    assert "request_checkout only and never confirm_checkout" in orders.instructions


def test_prepare_again_on_a_lapsed_hold_opens_one_fresh_hold_and_orders_nothing(client):
    lapsed = _quoted(client)
    lapsed["expiresAt"] = 0.0
    asyncio.run(store.upsert("confirmations", lapsed))

    prepared = _turn(client, PREPARE)

    assert "request_checkout" in _tools(prepared) and "confirm_checkout" not in _tools(prepared)
    assert prepared["order"] is None and prepared["cart"]["cart_status"] == "draft"
    assert prepared["pending_confirmation"]["awaiting_user_confirmation"] is True
    (fresh,) = _holds()
    assert fresh["id"] != lapsed["id"] and fresh["expiresAt"] > time.time()
    assert _orders() == []

    # The approval is a separate, later message, and it redeems the fresh hold.
    placed = _turn(client, CONFIRM)
    assert "confirm_checkout" in _tools(placed)
    assert placed["order"]["confirmed"] is True
    record = placed["order"]["consent_record"]
    assert record["issued_turn_id"] == prepared["turn_id"]
    assert record["approved_turn_id"] == placed["turn_id"] != prepared["turn_id"]


def test_prepare_again_beside_a_live_hold_replaces_it_rather_than_redeeming_it(client):
    first = _quoted(client)

    prepared = _turn(client, PREPARE)

    assert "confirm_checkout" not in _tools(prepared)
    assert prepared["order"] is None and prepared["cart"]["cart_status"] == "draft"
    (second,) = _holds()
    assert second["id"] != first["id"]
    assert _orders() == []
