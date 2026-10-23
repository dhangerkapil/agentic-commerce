"""The payment rail inside checkout: where it is asked, what a refusal costs the shopper,
and what an unknown payment leaves behind.

The rail is asked twice. ``preflight`` runs after consent and eligibility are established
and before the hold is redeemed, so a missing prerequisite never costs the shopper their
approval. ``execute`` runs after the redeem, and only a committed payment writes an order.
The fakes here are providers, not wire fakes: what is under test is checkout's handling of
each outcome. ``test_payments.py`` covers the provider itself.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest
from fastapi.testclient import TestClient

from shopping_concierge import api, identity, outcome, planner, policy, store, telemetry
from shopping_concierge.agent import CLIENT_USER_HEADER
from shopping_concierge.payments import principal, provider
from shopping_concierge.tools import checkout

NEED = "I need headphones for long flights, budget 300"
ADD = "add the Meridian Pulse Plus to my cart"
USER = "pay-user"
SESSION = "pay"


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


def _chat(client, message: str) -> dict:
    return client.post("/api/chat", json={"message": message, "session_id": SESSION},
                       headers={CLIENT_USER_HEADER: USER}).json()


def _quote(client) -> tuple[str, str, float]:
    """Fill a cart and open the gate on it. Returns (cart_id, confirmation_id, total)."""
    _chat(client, NEED)
    assert _chat(client, ADD)["cart"]["line_count"] >= 1
    body = _chat(client, "check out")
    assert body["pending_confirmation"]["awaiting_user_confirmation"] is True
    (pending,) = asyncio.run(store.query("confirmations", USER, limit=10))
    return pending["cartId"], pending["id"], body["pending_confirmation"]["order_total_usd"]


def _agree(turn: str = "turn-yes") -> None:
    """A later turn in which the shopper says yes, bound the way the entry point binds it."""
    store.set_current_user(USER)
    telemetry.bind_session(SESSION, USER, turn)
    policy.note_input_signals(())
    policy.note_turn_message("yes, place the order")


def _confirm(cart_id: str, confirmation_id: str) -> dict:
    return asyncio.run(checkout.confirm_checkout(confirmation_id=confirmation_id, cart_id=cart_id))


def _orders() -> list[dict]:
    return asyncio.run(store.query("orders", USER, limit=10))


def _refused(result: dict, code: str) -> None:
    assert result.get("status") == "error", result
    assert result.get("error_code") == code, result


class FakeRail:
    """A non-simulated provider with a scripted outcome."""

    name = "fake_real_rail"
    simulated = False

    def __init__(self, *, refuse: str = "", status: str = "authorized") -> None:
        self.refuse = refuse
        self.status = status
        self.preflights: list[provider.Purchase] = []
        self.executions: list[provider.Purchase] = []

    async def preflight(self, purchase: provider.Purchase) -> None:
        self.preflights.append(purchase)
        if self.refuse:
            raise provider.PaymentRefusal(self.refuse, "Not available.", "Say so plainly.")

    async def execute(self, purchase: provider.Purchase) -> provider.PaymentOutcome:
        self.executions.append(purchase)
        exposure = {"authorized": "HELD", "unknown": "POSSIBLE", "declined": "NOT_AUTHORIZED",
                    "not_sent": "NONE", "failed_safe": "NONE"}[self.status]
        return provider.PaymentOutcome(self.name, False, self.status, exposure, f"Scripted {self.status}.",
                                       references={"ledger": "pay-scripted"})


# --------------------------------------------------------------------------------

def test_the_default_rail_is_simulated_and_the_order_says_no_money_moved(client):
    cart_id, confirmation_id, _ = _quote(client)
    _agree()
    placed = _confirm(cart_id, confirmation_id)
    assert placed.get("order_status") == "confirmed", placed
    assert placed["payment"] == {"provider": "simulated", "simulated": True, "status": "simulated"}
    assert "no payment was taken" in placed["message"]
    (order,) = _orders()
    assert order["payment"] == {"provider": "simulated", "simulated": True, "status": "simulated",
                                "exposure": "NONE", "code": "", "references": {}}
    assert asyncio.run(store.query("payments", USER, limit=10)) == []


def test_the_visa_rail_refuses_a_demo_identity_before_the_approval_is_spent(client, monkeypatch):
    cart_id, confirmation_id, _ = _quote(client)
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    provider.reset_provider()
    _agree()
    principal.bind(identity.Identity(user_id=USER, method=identity.DEMO, verified=False), SESSION)

    _refused(_confirm(cart_id, confirmation_id), "payment_identity_not_verified")
    assert _orders() == []
    assert asyncio.run(store.read("confirmations", confirmation_id, USER)) is not None, "the approval was spent"

    # The approval is still the shopper's: with the simulated rail it places the order, once.
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "simulated")
    provider.reset_provider()
    _agree("turn-yes-again")
    assert _confirm(cart_id, confirmation_id).get("order_status") == "confirmed"
    assert len(_orders()) == 1


def test_through_the_api_a_demo_session_cannot_reach_a_real_payment(client, monkeypatch):
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    provider.reset_provider()
    _chat(client, NEED)
    _chat(client, ADD)
    assert _chat(client, "check out")["pending_confirmation"]
    body = _chat(client, "yes, place the order")
    assert body["order"] is None
    confirm = [t for t in body["tool_calls"] if t.get("name") == "confirm_checkout"]
    assert confirm and confirm[-1]["error_code"] == "payment_identity_not_verified"
    assert "payment_unavailable" in [g["name"] for g in body["guardrails"]]
    assert len(asyncio.run(store.query("confirmations", USER, limit=10))) == 1, "the approval was spent"


def test_through_the_api_the_turns_receipt_carries_the_payment_record(client):
    """The receipt is drawn from the turn's own order, before any reload: it must say how it was paid."""
    provider.set_provider(FakeRail(status="authorized"))
    _chat(client, NEED)
    _chat(client, ADD)
    assert _chat(client, "check out")["pending_confirmation"]
    body = _chat(client, "yes, place the order")
    assert body["order"]["confirmed"] is True
    assert body["order"]["payment"] == {"provider": "fake_real_rail", "simulated": False, "status": "authorized"}
    restored = client.get(f"/api/session/{SESSION}", headers={CLIENT_USER_HEADER: USER}).json()
    assert restored["order"]["payment"] == body["order"]["payment"]


def test_the_rail_is_asked_about_exactly_the_purchase_the_shopper_approved(client):
    cart_id, confirmation_id, total = _quote(client)
    rail = FakeRail()
    provider.set_provider(rail)
    _agree()
    placed = _confirm(cart_id, confirmation_id)
    assert placed.get("order_status") == "confirmed", placed
    (asked,) = rail.preflights
    assert rail.executions == [asked]
    assert (asked.domain, asked.business_ref, asked.hold_id) == ("order", checkout.order_document_id(cart_id), confirmation_id)
    assert (asked.amount, asked.currency) == (provider.Purchase.money(total), "USD")


def test_an_authorized_payment_is_recorded_on_the_order_as_references_only(client):
    cart_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(status="authorized"))
    _agree()
    placed = _confirm(cart_id, confirmation_id)
    assert placed["payment"] == {"provider": "fake_real_rail", "simulated": False, "status": "authorized"}
    assert "authorized in the Visa and Cybersource sandbox and not captured" in placed["message"]
    (order,) = _orders()
    assert order["payment"]["references"] == {"ledger": "pay-scripted"}
    view = outcome.public_order(order)
    assert view["payment"] == {"provider": "fake_real_rail", "simulated": False, "status": "authorized"}


class _HeldRail(FakeRail):
    """Authorizes, but only when the test lets it: the window a cancelled turn falls in."""

    def __init__(self) -> None:
        super().__init__(status="authorized")
        self.entered: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    async def execute(self, purchase: provider.Purchase) -> provider.PaymentOutcome:
        assert self.entered is not None and self.release is not None
        self.entered.set()
        await self.release.wait()
        return await super().execute(purchase)


def test_a_turn_cancelled_mid_payment_cannot_separate_the_payment_from_its_order(client):
    """The 23 October code review's scenario: the hold is redeemed and the payment is still
    completing when the turn is cancelled — a closed browser, a stream deadline. The payment
    and the order insert are one unit that finishes behind the cancelled turn, so an
    authorized payment always has its order, which the read-only status check then finds."""
    cart_id, confirmation_id, _ = _quote(client)
    rail = _HeldRail()
    provider.set_provider(rail)
    _agree()

    async def scenario() -> None:
        rail.entered, rail.release = asyncio.Event(), asyncio.Event()
        turn = asyncio.create_task(checkout.confirm_checkout(confirmation_id=confirmation_id, cart_id=cart_id))
        await asyncio.wait_for(rail.entered.wait(), 5)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        rail.release.set()
        for _ in range(500):
            if await store.read("orders", checkout.order_document_id(cart_id), USER):
                return
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    (order,) = _orders()
    assert (order["cartId"], order["payment"]["status"]) == (cart_id, "authorized")
    assert len(rail.executions) == 1


@pytest.mark.parametrize("refusal", ["payment_assurance_required", "payment_contract_not_pinned",
                                     "payment_prerequisite_missing"])
def test_a_rail_that_cannot_pay_keeps_the_approval_and_settles_the_step(client, refusal):
    cart_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(refuse=refusal))
    _agree()
    _refused(_confirm(cart_id, confirmation_id), refusal)
    assert _orders() == []
    assert asyncio.run(store.read("confirmations", confirmation_id, USER)) is not None
    started, settled = outcome.commitment_steps("turn-yes", USER)
    assert started and settled, "a refusal before the redeem wrote nothing and must read as settled"


def test_an_unknown_payment_writes_no_order_and_reads_as_unknown(client):
    cart_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(status="unknown"))
    _agree()
    result = _confirm(cart_id, confirmation_id)
    _refused(result, "payment_unknown")
    assert result["payment_exposure"] == "POSSIBLE"
    assert _orders() == []
    # The approval was used: an unknown payment is never attempted again with it.
    assert asyncio.run(store.read("confirmations", confirmation_id, USER)) is None
    state, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes"))
    assert state["state"] == "unknown"


def test_a_ledger_record_with_no_order_reads_as_unknown_whatever_the_turn_shows(client):
    cart_id, _, _ = _quote(client)
    asyncio.run(store.upsert("payments", {
        "id": "pay-" + checkout.order_document_id(cart_id), "userId": USER, "kind": "purchase",
        "state": "unknown", "exposure": "POSSIBLE", "provider": "visa_sandbox", "attempt": 1,
    }))
    state, row = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="a-later-turn"))
    assert (state["state"], row) == ("unknown", None)
    assert "reconciled, not repeated" in state["note"]
    restored = asyncio.run(outcome.session_commerce(SESSION, USER))
    assert restored["payment"]["state"] == "unknown"


def test_a_declined_payment_places_nothing_and_settles_the_step(client):
    cart_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(status="declined"))
    _agree()
    _refused(_confirm(cart_id, confirmation_id), "payment_declined")
    assert _orders() == []
    state, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes"))
    assert state["state"] == "not_committed"


def test_no_checkout_tool_argument_can_choose_who_pays_or_with_what():
    forbidden = ("org", "tenant", "consumer", "card", "token", "key", "credential", "provider", "payment", "user")
    for tool in (checkout.request_checkout, checkout.confirm_checkout, checkout.cancel_checkout):
        for name in inspect.signature(tool).parameters:
            assert not any(word in name for word in forbidden), (tool.__name__, name)


def test_a_same_turn_void_never_deletes_an_order_a_real_provider_paid(clean_store):
    store.set_current_user(USER)
    order_id = checkout.order_document_id("cart-paid")
    asyncio.run(store.upsert("orders", {
        "id": order_id, "userId": USER, "cartId": "cart-paid", "orderReference": "ORD-PAID",
        "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"},
    }))
    problem = asyncio.run(planner._void_order("cart-paid", "ORD-PAID"))
    assert "real payment provider" in problem
    assert asyncio.run(store.read("orders", order_id, USER)) is not None


def test_the_ui_config_reports_the_rail_and_its_prerequisites_without_values(client):
    rail = client.get("/api/config").json()["payments"]
    assert (rail["provider"], rail["simulated"]) == ("simulated", True)
    visa = rail["visa_sandbox"]
    assert visa["implemented"] is True and visa["selected"] is False and visa["ready"] is False
    names = {item["name"] for item in visa["prerequisites"]}
    assert {"verified_sign_in", "signer_registration", "consumer_authentication", "vic_to_smartpay"} <= names
    assert {"credential_reader", "ceremony_intake", "reversal_reporting"} <= names
    assert all(set(item) == {"name", "state", "owner", "detail"} for item in visa["prerequisites"])


def _intake(client, **body) -> tuple[int, dict]:
    sent = {"session_id": SESSION, "hold_id": "cnf-1", "intent": "create", "result": {}, **body}
    response = client.post("/api/payments/assurance", json=sent, headers={CLIENT_USER_HEADER: USER})
    return response.status_code, response.json()


def test_the_assurance_intake_is_a_route_that_refuses_until_visa_can_be_verified(client, monkeypatch):
    status, body = _intake(client)
    assert (status, body["accepted"], body["code"]) == (409, False, "payment_rail_not_visa")
    assert _intake(client, intent="approve")[0] == 422
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    provider.reset_provider()
    status, body = _intake(client)
    assert (status, body["code"]) == (409, "payment_identity_not_verified")
    assert asyncio.run(store.query("payments", USER, limit=10)) == []


def test_shutdown_waits_for_the_cancelled_vault_probe_before_closing_shared_credentials(clean_store, monkeypatch):
    order: list[str] = []

    async def slow_probe():
        order.append("probe_started")
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            order.append("probe_unwound")
            raise

    async def recording_shutdown():
        order.append("shutdown")
        return []

    monkeypatch.setenv("AC_PAYMENT_KEY_VAULT_URL", "https://ac-test-kv.vault.azure.net/")
    provider.reset_provider()
    monkeypatch.setattr(api.payments, "observe", slow_probe)
    monkeypatch.setattr(api.payments, "shutdown", recording_shutdown)
    with TestClient(api.create_app()) as c:
        c.get("/api/health")
        for _ in range(200):
            if order:
                break
            c.get("/api/health")
    assert order == ["probe_started", "probe_unwound", "shutdown"]
