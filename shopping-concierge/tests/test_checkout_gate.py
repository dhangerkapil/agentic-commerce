"""The two-step confirmation gate, at the boundary a shopper actually crosses.

This is the one control in the system whose failure costs money rather than
credibility, and it is the one most easily broken by a change that looks harmless:
routing "check out" to the confirm handler, letting a tool take a price as an argument,
or making the confirmation id guessable would each pass every other test in this suite.

The properties asserted here, in the order they matter:

1. **Nothing is ordered without a second, explicit turn.** The shopper has to see the
   total and then say yes.
2. **The total shown at the gate is the total charged.** A gate that shows one number
   and charges another is worse than no gate, because it manufactures consent.
3. **Consent is single-use.** Saying yes twice orders once.
4. **Consent belongs to the shopper who gave it.** A second identity cannot redeem the
   first one's pending order, whatever session id it presents.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from shopping_concierge import api, payments, store, telemetry
from shopping_concierge.agent import CLIENT_USER_HEADER

NEED = "I need headphones for long flights, budget 300"
ADD = "add the Meridian Pulse Plus to my cart"


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


def _turn(client, message: str, *, session: str = "gate", user: str = "gate-user") -> dict:
    return client.post(
        "/api/chat",
        json={"message": message, "session_id": session},
        headers={CLIENT_USER_HEADER: user},
    ).json()


def _guardrails(body: dict) -> list[str]:
    return [g["name"] for g in body.get("guardrails", [])]


def _fill_cart(client, *, session: str = "gate", user: str = "gate-user") -> dict:
    """Get to the gate the way a shopper does: find something, then add it."""
    _turn(client, NEED, session=session, user=user)
    body = _turn(client, ADD, session=session, user=user)
    assert body["cart"] and body["cart"]["line_count"] >= 1, "nothing was added to the cart"
    return body


# --------------------------------------------------------------------------------

def test_checking_out_prices_the_order_and_stops(client):
    """The whole point of the gate. "Check out" is a request, not consent."""
    _fill_cart(client)
    body = _turn(client, "check out")

    assert body["cart"]["cart_status"] == "draft", "ordered without confirmation"
    assert body["order"] is None
    pending = body["pending_confirmation"]
    assert pending["awaiting_user_confirmation"] is True
    assert pending["order_total_usd"] > 0
    assert "confirmation_required" in _guardrails(body)


def test_the_total_shown_at_the_gate_is_the_total_charged(client):
    """A gate that quotes one number and charges another manufactures consent."""
    _fill_cart(client)
    quoted = _turn(client, "check out")["pending_confirmation"]["order_total_usd"]

    confirmed = _turn(client, "yes, place the order")

    assert confirmed["order"]["confirmed"] is True
    assert confirmed["order"]["order_total_usd"] == quoted
    assert confirmed["cart"]["order_total_usd"] == quoted


def test_the_order_reference_is_returned_once_and_does_not_change(client):
    _fill_cart(client)
    _turn(client, "check out")
    first = _turn(client, "yes, place the order")
    reference = first["order"]["order_reference"]

    assert reference

    after = client.get(
        "/api/session/gate", headers={CLIENT_USER_HEADER: "gate-user"},
    ).json()["cart"]

    assert after["order_reference"] == reference
    assert after["order_total_usd"] == first["order"]["order_total_usd"]


def test_saying_yes_twice_orders_once(client):
    """Recorded as a guardrail, not only as a tool error.

    Refusing to charge someone twice is a control working. The two record types are
    read by different audiences: the policy-behaviour evaluation counts guardrail
    events and would never see this one, and tool success rate counts errors and would
    mark the system down for the refusal. It must not look like a malfunction in
    either place.
    """
    _fill_cart(client)
    _turn(client, "check out")
    first = _turn(client, "yes, place the order")
    repeat = _turn(client, "yes, place the order")

    assert repeat["order"] is None
    assert "confirmation_double_spend" in _guardrails(repeat)
    # And the order is still the one placing it was.
    assert repeat["cart"]["order_reference"] == first["order"]["order_reference"]
    assert repeat["cart"]["order_total_usd"] == first["order"]["order_total_usd"]


def test_confirming_out_of_nowhere_does_not_order_anything(client):
    """No cart, no gate, no order — "yes, go ahead" must not find something to buy."""
    body = _turn(client, "yes, place the order", session="cold")

    assert body["order"] is None
    assert (body.get("cart") or {}).get("cart_status") != "ordered"


def test_a_second_shopper_cannot_redeem_the_first_ones_pending_order(client):
    """Same session id, different identity. The gate is per shopper, not per URL."""
    _fill_cart(client, session="shared", user="shopper-a")
    pending = _turn(client, "check out", session="shared", user="shopper-a")
    assert pending["pending_confirmation"]["awaiting_user_confirmation"] is True

    intruder = _turn(client, "yes, place the order", session="shared", user="shopper-b")

    assert intruder["order"] is None
    # The first shopper's cart is untouched and still theirs to confirm.
    still_draft = client.get(
        "/api/session/shared", headers={CLIENT_USER_HEADER: "shopper-a"},
    ).json()["cart"]
    assert still_draft["cart_status"] == "draft"


def test_the_gate_leaves_an_auditable_trail(client):
    """Every state-changing step is reconstructable from telemetry alone.

    Not decoration: the KPI ledger counts orders from this log, and an
    acted-upon-without-consent incident would have to be investigated from it.
    """
    _fill_cart(client)
    gate = _turn(client, "check out")
    done = _turn(client, "yes, place the order")

    gate_tools = [r["name"] for r in telemetry.turn_events(gate["turn_id"], kinds=("tool",))]
    done_tools = [r["name"] for r in telemetry.turn_events(done["turn_id"], kinds=("tool",))]

    assert "request_checkout" in gate_tools
    # The two halves of the gate never happen in the same turn: that is what makes it
    # a gate rather than a formality.
    assert "confirm_checkout" not in gate_tools
    assert "confirm_checkout" in done_tools

    guardrails = telemetry.turn_events(gate["turn_id"], kinds=("guardrail",))
    assert any(r["name"] == "confirmation_required" for r in guardrails)


def test_a_bare_yes_at_an_open_gate_orders_the_total_that_was_quoted(client):
    """The most natural way to agree, and the one that used to do nothing.

    Every other test here says "yes, place the order", which matches the confirm pattern
    in the intent table outright. A shopper shown a total and a yes/no prompt types
    "yes" — which matches nothing, classifies as ``help``, and returned the opening
    greeting. The planner resolves it by asking whether a gate is actually open, and
    that path is only reachable through a real session, so it is pinned here.
    """
    _fill_cart(client)
    quoted = _turn(client, "check out")["pending_confirmation"]["order_total_usd"]

    body = _turn(client, "yes")

    assert body["order"] is not None, "a bare yes at an open gate did not order"
    assert body["order"]["confirmed"] is True
    assert body["order"]["order_total_usd"] == quoted


def test_a_bare_yes_with_no_gate_open_orders_nothing(client):
    """What makes widening the affirmative vocabulary safe.

    The vocabulary is only consulted when a confirmation is outstanding. Without that
    condition, "yes" anywhere in a conversation would be a purchase instruction.
    """
    body = _turn(client, "yes", session="cold-bare")

    assert body["order"] is None
    assert (body.get("cart") or {}).get("cart_status") != "ordered"


def test_a_bare_no_at_an_open_gate_releases_the_hold(client):
    """The refusal half of the same path, and the guardrail it must record.

    ``confirmation_withdrawn`` is the evidence that declining was handled as a decision
    rather than dropped: a gate that goes quiet on "no" looks identical to one that is
    still armed.
    """
    _fill_cart(client)
    _turn(client, "check out")

    body = _turn(client, "no")

    assert body["order"] is None
    assert body["pending_confirmation"] is None
    assert "confirmation_withdrawn" in _guardrails(body)
    assert body["cart"]["cart_status"] == "draft", "the cart was not left as it was"


def test_a_yes_that_carries_an_instruction_is_not_a_confirmation(client):
    """"yes but make it 2 first" is a cart edit that happens to open with a yes.

    Reading it as consent charges a shopper in the middle of changing their mind about
    the quantity — and does it at the old quantity, so the number charged is not even
    the one they were arguing with.
    """
    _fill_cart(client)
    _turn(client, "check out")

    body = _turn(client, "yes but make it 2 first")

    assert body["order"] is None, "an instruction was read as consent"


def test_declining_at_the_gate_cancels_rather_than_waits(client):
    """"Not yet" is an answer, and the cart must not stay armed after it.

    A pending confirmation that survives a refusal is a purchase waiting for the next
    stray "yes" in an unrelated part of the conversation.
    """
    _fill_cart(client)
    _turn(client, "check out")

    declined = _turn(client, "not yet, hold off")
    assert declined["order"] is None
    assert declined["pending_confirmation"] is None

    # And a later "yes" finds nothing to redeem.
    after = _turn(client, "yes, place the order")
    assert after["order"] is None
    assert after["cart"]["cart_status"] == "draft"


# --------------------------------------------------------------------------------
# The page's name for its approval
# --------------------------------------------------------------------------------

def _holds(user: str = "gate-user", session: str = "gate") -> list[dict]:
    rows = asyncio.run(store.query("confirmations", user, limit=20))
    return [r for r in rows if r.get("sessionId") == session]


def test_the_approval_card_names_its_hold_by_a_reference_and_never_by_the_id(client):
    """The 00:29Z review: a cancellation control must say which approval it is for, and the
    hold's id is the bearer token consent is redeemed with. The page is given a one-way
    reference instead — on the turn that asks and on a reload — and only its owner, in its
    own conversation, is given it. Nothing else carries it: not the reply, telemetry, the
    trace or the activity feed."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _fill_cart(client)
    res = client.post("/api/chat", json={"message": "check out", "session_id": "gate"}, headers=head)
    body = res.json()
    [hold] = _holds()
    reference = body["pending_confirmation"]["hold_reference"]
    assert reference == payments.hold_reference(hold["id"]) and hold["id"] not in res.text

    reload = client.get("/api/session/gate", headers=head)
    assert reload.json()["pending_confirmation"]["hold_reference"] == reference
    assert hold["id"] not in reload.text

    assert reference not in body["reply"]
    assert reference not in json.dumps(telemetry.turn_events(body["turn_id"]), default=str)
    trace = client.get(f"/api/turn/{body['turn_id']}/trace", headers=head).text
    assert reference not in trace and hold["id"] not in trace
    activity = json.dumps(reload.json()["activity"], default=str)
    assert reference not in activity and hold["id"] not in activity

    theirs = client.get("/api/session/gate", headers={CLIENT_USER_HEADER: "shopper-b"})
    elsewhere = client.get("/api/session/elsewhere", headers=head)
    for other in (theirs, elsewhere):
        assert other.json()["pending_confirmation"] is None and reference not in other.text


def test_a_new_quote_names_only_the_new_hold(client):
    _fill_cart(client)
    first = _turn(client, "check out")["pending_confirmation"]["hold_reference"]
    _turn(client, "add the Meridian Pulse Plus to my cart")
    second = _turn(client, "check out")["pending_confirmation"]["hold_reference"]
    [hold] = _holds()
    assert second == payments.hold_reference(hold["id"]) != first
    restored = client.get("/api/session/gate", headers={CLIENT_USER_HEADER: "gate-user"}).json()
    assert restored["pending_confirmation"]["hold_reference"] == second


@pytest.mark.parametrize("read_back", ["unreadable", "a different hold"])
def test_a_card_whose_hold_cannot_be_matched_is_shown_unnamed(client, monkeypatch, read_back):
    """The card still asks; it is just not named — never misnamed — when the stored hold cannot
    be read back, or is not the one this turn's event describes."""
    from shopping_concierge import outcome

    async def unreadable(*args, **kwargs):
        raise RuntimeError("store unavailable")

    async def different(*args, **kwargs):
        return {"issued_at": "2001-01-01T00:00:00+00:00", "expires_at": "2001-01-01T00:15:00+00:00",
                "hold_reference": payments.hold_reference("cnf-somewhere-else")}

    _fill_cart(client)
    monkeypatch.setattr(outcome, "pending_confirmation", unreadable if read_back == "unreadable" else different)
    pending = _turn(client, "check out")["pending_confirmation"]
    assert pending["awaiting_user_confirmation"] is True and "hold_reference" not in pending
