"""*Prepare again* on an expired approval asks for a new hold, and nothing else.

In the UI rehearsal the Shopping control sent generic checkout wording while an old hold
was still on screen, and it was taken as an attempt to confirm that hold. Both apps now
send a fixed preparation sentence kept in ``web/src/intents.ts``; these tests read it
from there, so the page and the server's consent gate are checked against the same words.

What must hold: the sentence is not approval; it reaches the preparation tool and never
the confirming one; it retires the lapsed hold and opens exactly one fresh one; it books
nothing; and the fresh hold is redeemed only by a separate, later approval.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, offline, orchestration, policy, store
from travel_concierge.agent import CLIENT_USER_HEADER

INTENTS = Path(__file__).resolve().parents[1] / "web" / "src" / "intents.ts"
PLAN = "Plan a week in Barcelona from Lisbon in April for two, budget 4500"
USER = "prepare-user"
SESSION = "prepare"


def _sentence(name: str) -> str:
    found = re.search(rf"export const {name} = '([^']+)'", INTENTS.read_text(encoding="utf-8"))
    assert found, f"{name} is missing from web/src/intents.ts"
    return found.group(1)


PREPARE = _sentence("PREPARE_BOOKING")
CONFIRM = _sentence("CONFIRM_BOOKING")
REQUEST = _sentence("REQUEST_BOOKING")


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


def _tools(body: dict) -> list[str]:
    return [c["name"] for c in body.get("tool_calls", [])]


def test_the_preparation_sentence_is_its_own_and_is_not_approval():
    assert len({PREPARE, CONFIRM, REQUEST}) == 3
    assert policy.reads_as_approval(PREPARE).allowed is False
    assert policy.reads_as_approval(CONFIRM).allowed is True
    assert offline.classify(PREPARE, offline.Slots()) == "book"


def test_the_booking_specialist_is_told_preparing_is_not_confirming():
    (booking,) = [s for s in orchestration.SPECIALISTS if s.name == "booking"]
    assert '"prepare a new booking"' in booking.instructions
    assert "request_booking only and never confirm_booking" in booking.instructions


def test_prepare_again_on_a_lapsed_hold_opens_one_fresh_hold_and_books_nothing(client):
    _turn(client, PLAN)
    quoted = _turn(client, REQUEST)
    assert quoted["pending_confirmation"]["awaiting_user_confirmation"] is True
    (lapsed,) = _holds()
    lapsed["expiresAt"] = 0.0
    asyncio.run(store.upsert("confirmations", lapsed))

    prepared = _turn(client, PREPARE)

    assert "request_booking" in _tools(prepared) and "confirm_booking" not in _tools(prepared)
    assert prepared["booking"] is None and prepared["itinerary"]["status"] == "draft"
    assert prepared["pending_confirmation"]["awaiting_user_confirmation"] is True
    (fresh,) = _holds()
    assert fresh["id"] != lapsed["id"] and fresh["expiresAt"] > time.time()
    assert asyncio.run(store.query("bookings", USER, limit=10)) == []

    # The approval is a separate, later message, and it redeems the fresh hold.
    booked = _turn(client, CONFIRM)
    assert "confirm_booking" in _tools(booked)
    assert booked["booking"]["confirmed"] is True
    record = booked["booking"]["consent_record"]
    assert record["issued_turn_id"] == prepared["turn_id"]
    assert record["approved_turn_id"] == booked["turn_id"] != prepared["turn_id"]


def test_prepare_again_beside_a_live_hold_replaces_it_rather_than_redeeming_it(client):
    _turn(client, PLAN)
    _turn(client, REQUEST)
    (first,) = _holds()

    prepared = _turn(client, PREPARE)

    assert "confirm_booking" not in _tools(prepared)
    assert prepared["booking"] is None and prepared["itinerary"]["status"] == "draft"
    (second,) = _holds()
    assert second["id"] != first["id"]
    assert asyncio.run(store.query("bookings", USER, limit=10)) == []
