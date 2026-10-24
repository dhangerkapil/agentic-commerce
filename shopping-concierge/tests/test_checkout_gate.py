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
import time

import pytest
from fastapi.testclient import TestClient

from shopping_concierge import api, payments, policy, store, telemetry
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
    """This conversation's holds. The record that an approval was closed is not a hold."""
    rows = asyncio.run(store.query("confirmations", user, limit=20))
    return [r for r in rows if r.get("sessionId") == session and r.get("status") != policy.CLOSED]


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


# --------------------------------------------------------------------------------
# A withdrawn approval stays withdrawn
# --------------------------------------------------------------------------------

async def _failed_sweep(cart_id: str) -> int:
    """``_retire_open_holds``'s own answer when the store cannot be swept: nothing retired."""
    return 0


def test_withdrawing_a_requote_does_not_bring_back_the_quote_it_replaced(client, monkeypatch):
    """The 02:26Z review's sequence, through the real routes: quote, a re-quote whose sweep of
    the first quote failed, the shopper's "no", a reload. Withdrawing deleted the re-quote, and
    the first quote — still in the store, unexpired — was restored as the approval waiting, and
    a later bare "yes" would have ordered it. The withdrawal is now the newest record for the
    cart, so the first quote stays closed until a new quote is asked for."""
    from shopping_concierge.tools import checkout

    head = {CLIENT_USER_HEADER: "gate-user"}
    _fill_cart(client)
    first = _turn(client, "check out")["pending_confirmation"]
    monkeypatch.setattr(checkout, "_retire_open_holds", _failed_sweep)
    second = _turn(client, "check out")["pending_confirmation"]
    assert first["hold_reference"] != second["hold_reference"] and len(_holds()) == 2

    cancelled = _turn(client, "no, cancel that order")
    assert cancelled["pending_confirmation"] is None and "confirmation_withdrawn" in _guardrails(cancelled)
    [left] = _holds()
    assert payments.hold_reference(left["id"]) == first["hold_reference"], "the first quote is still stored"
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None

    after = _turn(client, "yes")
    assert after["order"] is None and after["cart"]["cart_status"] == "draft"
    assert not [t for t in after["tool_calls"] if t["name"] == "confirm_checkout"]

    # Asking again quotes afresh, and that quote is the one that orders.
    third = _turn(client, "check out")["pending_confirmation"]
    assert third["hold_reference"] not in (first["hold_reference"], second["hold_reference"])
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"]["hold_reference"] \
        == third["hold_reference"]
    placed = _turn(client, "yes")
    assert placed["order"]["confirmed"] is True and placed["order"]["order_total_usd"] == third["order_total_usd"]


def test_an_ordinary_withdrawal_is_kept_across_a_reload(client):
    head = {CLIENT_USER_HEADER: "gate-user"}
    _fill_cart(client)
    _turn(client, "check out")
    assert _turn(client, "no")["pending_confirmation"] is None
    assert _holds() == [] and client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None
    again = _turn(client, "check out")["pending_confirmation"]
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"]["hold_reference"] \
        == again["hold_reference"]
    assert _turn(client, "yes")["order"]["confirmed"] is True


def test_a_withdrawal_in_one_conversation_leaves_another_conversations_approval_alone(client):
    """The same shopper, two conversations, each with its own cart and approval."""
    head = {CLIENT_USER_HEADER: "gate-user"}
    _fill_cart(client)
    _fill_cart(client, session="other")
    _turn(client, "check out")
    theirs = _turn(client, "check out", session="other")["pending_confirmation"]
    _turn(client, "no")
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None
    kept = client.get("/api/session/other", headers=head).json()["pending_confirmation"]
    assert kept["hold_reference"] == theirs["hold_reference"]
    assert _turn(client, "yes", session="other")["order"]["confirmed"] is True


def test_the_requote_sweep_keeps_the_closing_record(client):
    """A re-quote retires the cart's open holds and leaves the closing record, which is kept
    until it expires: if the new quote goes too, nothing older than the withdrawal comes back."""
    _fill_cart(client)
    _turn(client, "check out")
    _turn(client, "no")
    _turn(client, "check out")
    rows = asyncio.run(store.query("confirmations", "gate-user", limit=20))
    assert sorted(r["status"] for r in rows if r.get("sessionId") == "gate") == [policy.CLOSED, "pending"]


def test_an_order_does_not_bring_back_the_quote_a_failed_sweep_left_behind(client, monkeypatch):
    """This round's code review: redeeming deletes the hold it redeems, and a deleted hold says
    nothing about the ones before it. With the re-quote's sweep failed, ordering on the re-quote
    left the first quote — still stored, unexpired — as the newest record for the cart, and a
    later "no" withdrew it with "Nothing was ordered". The redemption leaves a closing record."""
    from shopping_concierge.tools import checkout

    head = {CLIENT_USER_HEADER: "gate-user"}
    _fill_cart(client)
    first = _turn(client, "check out")["pending_confirmation"]
    monkeypatch.setattr(checkout, "_retire_open_holds", _failed_sweep)
    _turn(client, "check out")
    placed = _turn(client, "yes")["order"]
    assert placed["confirmed"] is True
    [left] = _holds()
    assert payments.hold_reference(left["id"]) == first["hold_reference"], "the first quote is still stored"
    rows = asyncio.run(store.query("confirmations", "gate-user", limit=20))
    assert sorted(r["status"] for r in rows) == [policy.CLOSED, "pending"]
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None

    for said in ("no, cancel that order", "yes"):
        answer = _turn(client, said)
        assert "Nothing was ordered" not in answer["reply"] and "confirmation_withdrawn" not in _guardrails(answer)
        assert not [t for t in answer["tool_calls"] if t["name"] == "confirm_checkout"]
    assert len(_holds()) == 1, "nothing was withdrawn or spent"
    assert len(asyncio.run(store.query("orders", "gate-user", limit=10))) == 1


def test_an_ordered_cart_offers_and_withdraws_nothing_even_without_its_closing_record(client, monkeypatch):
    """The closing record a redemption leaves is best-effort — a store that cannot take it must not
    cost the shopper the order they agreed to — so the cart's own ordered status closes it too, for
    every reader that has the cart: the reload, routing, the live specialist and a withdrawal."""
    from shopping_concierge import orchestration
    from shopping_concierge.tools import checkout

    head = {CLIENT_USER_HEADER: "gate-user"}
    _fill_cart(client)
    first = _turn(client, "check out")["pending_confirmation"]
    monkeypatch.setattr(checkout, "_retire_open_holds", _failed_sweep)
    _turn(client, "check out")
    real_upsert = store.upsert

    async def closing_fails(container: str, doc: dict, **kwargs):
        if container == "confirmations" and doc.get("status") == policy.CLOSED:
            raise RuntimeError("store unavailable")
        return await real_upsert(container, doc, **kwargs)

    monkeypatch.setattr(store, "upsert", closing_fails)
    placed = _turn(client, "yes")["order"]
    assert placed["confirmed"] is True, "a closing record that cannot be written costs no order"
    [stale] = asyncio.run(store.query("confirmations", "gate-user", limit=20))
    assert payments.hold_reference(stale["id"]) == first["hold_reference"], "no closing record was written"
    assert client.get("/api/session/gate", headers=head).json()["pending_confirmation"] is None

    store.set_current_user("gate-user")
    telemetry.bind_session("gate", "gate-user", "turn-after")
    policy.note_input_signals(())
    policy.note_turn_message("no, hold off")
    assert asyncio.run(orchestration.routing_facts()) == {"commerce_status": "ordered", "pending_confirmation": False}
    assert "confirmation_id" not in asyncio.run(orchestration.specialist_context(orchestration.TRANSACTION_SPECIALIST))
    answer = asyncio.run(checkout.cancel_checkout())
    assert answer["cancelled"] is False and placed["order_reference"] in answer["message"]
    assert [h["id"] for h in _holds()] == [stale["id"]], "nothing was withdrawn"


def test_the_live_specialist_is_offered_only_the_hold_that_can_still_be_approved():
    """Live routing and the transaction specialist's context read holds through
    ``_earlier_pending_holds``: the newest record for the cart decides there too."""
    from shopping_concierge import orchestration

    now = time.time()
    owner = ("gate-user", "gate", "turn-now")

    def hold(hold_id: str, at: float, turn: str = "turn-earlier") -> dict:
        return {"id": hold_id, "userId": "gate-user", "sessionId": "gate", "cartId": "cart-a", "turnId": turn,
                "createdAt": at, "expiresAt": at + 600, "status": "pending"}

    first = hold("cnf-1", now - 30)
    withdrawn = policy.closing_document(user_id="gate-user", session_id="gate", cart_id="cart-a",
                                        closed_by="withdrawal", now=now - 10)
    redeemed = policy.closing_document(user_id="gate-user", session_id="gate", cart_id="cart-a",
                                       closed_by="redemption", now=now - 10)
    assert orchestration._earlier_pending_holds([first], owner, "cart-a") == [first]
    assert orchestration._earlier_pending_holds([withdrawn, first], owner, "cart-a") == []
    assert orchestration._earlier_pending_holds([redeemed, first], owner, "cart-a") == []
    assert orchestration._earlier_pending_holds([hold("cnf-2", now - 5, "turn-now"), first], owner, "cart-a") == []
    assert orchestration._earlier_pending_holds([first], ("gate-user", "elsewhere", "turn-now"), "cart-a") == []
