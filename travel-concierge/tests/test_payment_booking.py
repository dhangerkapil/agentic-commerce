"""The payment rail inside booking: where it is asked, what a refusal costs the traveller,
and what an unknown payment leaves behind.

The rail is asked twice. ``preflight`` runs after consent and eligibility are established
and before the hold is redeemed, so a missing prerequisite never costs the traveller their
approval. ``execute`` runs after the redeem, and only a committed payment writes a
booking. The fakes here are providers, not wire fakes: what is under test is booking's
handling of each outcome. ``test_payments.py`` covers the provider itself.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, identity, outcome, planner, policy, store, telemetry
from travel_concierge.agent import CLIENT_USER_HEADER
from travel_concierge.payments import ledger, principal, provider
from travel_concierge.tools import booking
from test_payments import Rail, keys, rail, tenant_env  # noqa: F401 - the Visa rail, wired to fakes

PLAN = "Plan a week in Barcelona from Lisbon in April for two, budget 4500"
USER = "pay-traveller"
SESSION = "pay"


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


def _chat(client, message: str) -> dict:
    return client.post("/api/chat", json={"message": message, "session_id": SESSION},
                       headers={CLIENT_USER_HEADER: USER}).json()


def _quote(client) -> tuple[str, str, float]:
    """Plan a trip and open the gate on it. Returns (itinerary_id, confirmation_id, total)."""
    _chat(client, PLAN)
    body = _chat(client, "book it")
    assert body["pending_confirmation"]["awaiting_user_confirmation"] is True
    (pending,) = asyncio.run(store.query("confirmations", USER, limit=10))
    return pending["itineraryId"], pending["id"], body["pending_confirmation"]["total_usd"]


def _agree(turn: str = "turn-yes") -> None:
    """A later turn in which the traveller says yes, bound the way the entry point binds it."""
    store.set_current_user(USER)
    telemetry.bind_session(SESSION, USER, turn)
    policy.note_input_signals(())
    policy.note_turn_message("yes, confirm the booking")


def _confirm(itinerary_id: str, confirmation_id: str) -> dict:
    return asyncio.run(booking.confirm_booking(itinerary_id=itinerary_id, confirmation_id=confirmation_id))


def _bookings() -> list[dict]:
    return asyncio.run(store.query("bookings", USER, limit=10))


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

def test_the_default_rail_is_simulated_and_the_booking_says_no_money_moved(client):
    itinerary_id, confirmation_id, _ = _quote(client)
    _agree()
    booked = _confirm(itinerary_id, confirmation_id)
    assert booked.get("booking_status") == "confirmed", booked
    assert booked["payment"] == {"provider": "simulated", "simulated": True, "status": "simulated"}
    assert "no payment was taken" in booked["disclaimer"]
    (row,) = _bookings()
    assert row["payment"] == {"provider": "simulated", "simulated": True, "status": "simulated",
                              "exposure": "NONE", "code": "", "references": {}}
    assert asyncio.run(store.query("payments", USER, limit=10)) == []


def test_the_visa_rail_refuses_a_demo_identity_before_the_approval_is_spent(client, monkeypatch):
    itinerary_id, confirmation_id, _ = _quote(client)
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    provider.reset_provider()
    _agree()
    principal.bind(identity.Identity(user_id=USER, method=identity.DEMO, verified=False), SESSION)

    _refused(_confirm(itinerary_id, confirmation_id), "payment_identity_not_verified")
    assert _bookings() == []
    assert asyncio.run(store.read("confirmations", confirmation_id, USER)) is not None, "the approval was spent"

    # The approval is still the traveller's: with the simulated rail it books, once.
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "simulated")
    provider.reset_provider()
    _agree("turn-yes-again")
    assert _confirm(itinerary_id, confirmation_id).get("booking_status") == "confirmed"
    assert len(_bookings()) == 1


def test_through_the_api_a_demo_session_cannot_reach_a_real_payment(client, monkeypatch):
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    provider.reset_provider()
    _chat(client, PLAN)
    assert _chat(client, "book it")["pending_confirmation"]
    body = _chat(client, "yes, confirm the booking")
    assert body["booking"] is None
    confirm = [t for t in body["tool_calls"] if t.get("name") == "confirm_booking"]
    assert confirm and confirm[-1]["error_code"] == "payment_identity_not_verified"
    assert "payment_unavailable" in [g["name"] for g in body["guardrails"]]
    assert len(asyncio.run(store.query("confirmations", USER, limit=10))) == 1, "the approval was spent"


def test_through_the_api_the_turns_receipt_carries_the_payment_record(client):
    """The receipt is drawn from the turn's own booking, before any reload: it must say how it was paid."""
    provider.set_provider(FakeRail(status="authorized"))
    _chat(client, PLAN)
    assert _chat(client, "book it")["pending_confirmation"]
    body = _chat(client, "yes, confirm the booking")
    assert body["booking"]["confirmed"] is True
    assert body["booking"]["payment"] == {"provider": "fake_real_rail", "simulated": False, "status": "authorized"}
    restored = client.get(f"/api/session/{SESSION}", headers={CLIENT_USER_HEADER: USER}).json()
    assert restored["booking"]["payment"] == body["booking"]["payment"]


def test_the_rail_is_asked_about_exactly_the_trip_the_traveller_approved(client):
    itinerary_id, confirmation_id, total = _quote(client)
    rail = FakeRail()
    provider.set_provider(rail)
    _agree()
    booked = _confirm(itinerary_id, confirmation_id)
    assert booked.get("booking_status") == "confirmed", booked
    (asked,) = rail.preflights
    assert rail.executions == [asked]
    assert (asked.domain, asked.business_ref, asked.hold_id) == (
        "booking", booking.booking_document_id(itinerary_id), confirmation_id)
    assert (asked.amount, asked.currency) == (provider.Purchase.money(total), "USD")


def test_an_authorized_payment_is_recorded_on_the_booking_as_references_only(client):
    itinerary_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(status="authorized"))
    _agree()
    booked = _confirm(itinerary_id, confirmation_id)
    assert booked["payment"] == {"provider": "fake_real_rail", "simulated": False, "status": "authorized"}
    assert "authorized in the Visa and Cybersource sandbox and not captured" in booked["disclaimer"]
    (row,) = _bookings()
    assert row["payment"]["references"] == {"ledger": "pay-scripted"}
    assert outcome.public_booking(row)["payment"] == {"provider": "fake_real_rail", "simulated": False,
                                                       "status": "authorized"}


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


def test_a_turn_cancelled_mid_payment_cannot_separate_the_payment_from_its_booking(client):
    """The 23 October code review's scenario: the hold is redeemed and the payment is still
    completing when the turn is cancelled — a closed browser, a stream deadline. The payment
    and the booking insert are one unit that finishes behind the cancelled turn, so an
    authorized payment always has its booking, which the read-only status check then finds."""
    itinerary_id, confirmation_id, _ = _quote(client)
    rail = _HeldRail()
    provider.set_provider(rail)
    _agree()

    async def scenario() -> None:
        rail.entered, rail.release = asyncio.Event(), asyncio.Event()
        turn = asyncio.create_task(booking.confirm_booking(itinerary_id=itinerary_id, confirmation_id=confirmation_id))
        await asyncio.wait_for(rail.entered.wait(), 5)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        rail.release.set()
        for _ in range(500):
            if await store.read("bookings", booking.booking_document_id(itinerary_id), USER):
                return
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    (row,) = _bookings()
    assert (row["itineraryId"], row["payment"]["status"]) == (itinerary_id, "authorized")
    assert len(rail.executions) == 1


@pytest.mark.parametrize("refusal", ["payment_assurance_required", "payment_contract_not_pinned",
                                     "payment_prerequisite_missing"])
def test_a_rail_that_cannot_pay_keeps_the_approval_and_settles_the_step(client, refusal):
    itinerary_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(refuse=refusal))
    _agree()
    _refused(_confirm(itinerary_id, confirmation_id), refusal)
    assert _bookings() == []
    assert asyncio.run(store.read("confirmations", confirmation_id, USER)) is not None
    started, settled = outcome.commitment_steps("turn-yes", USER)
    assert started and settled, "a refusal before the redeem wrote nothing and must read as settled"


def test_an_unknown_payment_writes_no_booking_and_reads_as_unknown(client):
    itinerary_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(status="unknown"))
    _agree()
    result = _confirm(itinerary_id, confirmation_id)
    _refused(result, "payment_unknown")
    assert result["payment_exposure"] == "POSSIBLE"
    assert _bookings() == []
    assert asyncio.run(store.read("confirmations", confirmation_id, USER)) is None
    state, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes"))
    assert state["state"] == "unknown"


def test_a_ledger_record_with_no_booking_reads_as_unknown_whatever_the_turn_shows(client):
    itinerary_id, _, _ = _quote(client)
    asyncio.run(store.upsert("payments", {
        "id": "pay-" + booking.booking_document_id(itinerary_id), "userId": USER, "kind": "purchase",
        "state": "unknown", "exposure": "POSSIBLE", "provider": "visa_sandbox", "attempt": 1,
    }))
    state, row = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="a-later-turn"))
    assert (state["state"], row) == ("unknown", None)
    assert "reconciled, not repeated" in state["note"]
    restored = asyncio.run(outcome.session_commerce(SESSION, USER))
    assert restored["payment"]["state"] == "unknown"


def test_a_declined_payment_books_nothing_and_settles_the_step(client):
    itinerary_id, confirmation_id, _ = _quote(client)
    provider.set_provider(FakeRail(status="declined"))
    _agree()
    _refused(_confirm(itinerary_id, confirmation_id), "payment_declined")
    assert _bookings() == []
    state, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes"))
    assert state["state"] == "not_committed"


async def _failed_sweep(itinerary_id: str) -> int:
    """``_retire_open_holds``'s own answer when the store cannot be swept: nothing retired."""
    return 0


def test_a_declined_payment_does_not_bring_back_the_quote_a_failed_sweep_left_behind(client, monkeypatch):
    """This round's code review, where nothing is booked: the payment is declined after the redeem.
    The redeemed re-quote is gone, and without a record of that redemption the first quote — left
    stored and unexpired by the re-quote's failed sweep — was the newest record for the trip again:
    restored on a reload as the approval waiting, and what a bare "yes" would have booked. The
    redemption's closing record keeps it closed; asking again quotes afresh, and that quote is
    approved as any other."""
    from travel_concierge.payments import hold_reference

    itinerary_id, first, _ = _quote(client)
    monkeypatch.setattr(booking, "_retire_open_holds", _failed_sweep)
    assert _chat(client, "book it")["pending_confirmation"]["awaiting_user_confirmation"] is True
    [second] = [h["id"] for h in asyncio.run(store.query("confirmations", USER, limit=10))
                if h.get("status") == "pending" and h["id"] != first]
    provider.set_provider(FakeRail(status="declined"))
    _agree()
    _refused(_confirm(itinerary_id, second), "payment_declined")
    assert _bookings() == [] and asyncio.run(store.read("confirmations", first, USER)) is not None

    head = {CLIENT_USER_HEADER: USER}
    assert client.get(f"/api/session/{SESSION}", headers=head).json()["pending_confirmation"] is None
    _agree("turn-yes-2")
    _refused(_confirm(itinerary_id, first), "confirmation_superseded")
    assert asyncio.run(store.read("confirmations", first, USER)) is not None, "a refusal spends nothing"
    bare = _chat(client, "yes")
    assert not [t for t in bare["tool_calls"] if t["name"] == "confirm_booking"] and _bookings() == []

    fresh = _chat(client, "book it")["pending_confirmation"]
    assert fresh["hold_reference"] not in {hold_reference(first), hold_reference(second)}
    assert client.get(f"/api/session/{SESSION}", headers=head).json()["pending_confirmation"]["hold_reference"] \
        == fresh["hold_reference"]
    [third] = [h["id"] for h in asyncio.run(store.query("confirmations", USER, limit=10))
               if h.get("status") == "pending" and hold_reference(h["id"]) == fresh["hold_reference"]]
    provider.set_provider(FakeRail())
    _agree("turn-yes-3")
    assert _confirm(itinerary_id, third).get("booking_status") == "confirmed"
    assert len(_bookings()) == 1


def test_no_booking_tool_argument_can_choose_who_pays_or_with_what():
    forbidden = ("org", "tenant", "consumer", "card", "token", "key", "credential", "provider", "payment", "user")
    for tool in (booking.request_booking, booking.confirm_booking, booking.get_booking):
        for name in inspect.signature(tool).parameters:
            assert not any(word in name for word in forbidden), (tool.__name__, name)


def test_a_same_turn_void_never_deletes_a_booking_a_real_provider_paid(clean_store):
    store.set_current_user(USER)
    booking_id = booking.booking_document_id("itn-paid")
    asyncio.run(store.upsert("bookings", {
        "id": booking_id, "userId": USER, "itineraryId": "itn-paid", "bookingReference": "TC-PAID",
        "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"},
    }))
    problem = asyncio.run(planner._void_booking("itn-paid", "TC-PAID"))
    assert "real payment provider" in problem
    assert asyncio.run(store.read("bookings", booking_id, USER)) is not None


def test_the_ui_config_reports_the_rail_and_its_prerequisites_without_values(client):
    rail = client.get("/api/config").json()["payments"]
    assert (rail["provider"], rail["simulated"]) == ("simulated", True)
    visa = rail["visa_sandbox"]
    assert visa["implemented"] is True and visa["selected"] is False and visa["ready"] is False
    names = {item["name"] for item in visa["prerequisites"]}
    assert {"verified_sign_in", "signer_registration", "consumer_authentication", "vic_to_smartpay"} <= names
    assert {"credential_reader", "ceremony_verifier", "reversal_reporting", "owed_report_delivery"} <= names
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


# --------------------------------------------------------------------------------
# An authorized payment and its booking: written together, or recovered without paying again
# --------------------------------------------------------------------------------

def _visa_ready(rail, hold_id: str, total: float) -> principal.PaymentPrincipal:
    """The Visa rail, wired to fakes, with an active instruction for exactly this approval."""
    payer = rail.bind(user=USER, session=SESSION)
    asyncio.run(rail.instruct(payer, hold=hold_id, amount=provider.Purchase.money(total)))
    provider.set_provider(rail.provider)
    return payer


def _booking_store_fails(monkeypatch, failures: int, *, lands: bool = False) -> dict[str, int]:
    """The next ``failures`` booking inserts raise; with ``lands``, each is written first."""
    real = store.create
    seen = {"n": 0}

    async def create(container, doc):
        if container == "bookings" and seen["n"] < failures:
            seen["n"] += 1
            if lands:
                await real(container, doc)
            raise RuntimeError("offline injected booking store outage")
        return await real(container, doc)

    monkeypatch.setattr(store, "create", create)
    return seen


def _unrecorded(client, rail, monkeypatch) -> tuple[str, str, dict]:
    """Authorize, then let every in-turn booking insert fail. Returns (itinerary_id, hold_id, result)."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _booking_store_fails(monkeypatch, booking.BOOKING_INSERT_ATTEMPTS)
    _agree()
    return itinerary_id, hold_id, _confirm(itinerary_id, hold_id)


def test_a_booking_insert_that_fails_once_is_written_in_the_same_turn(client, rail, monkeypatch):
    """Codex's reproduction, at the booking: one insert failure after the authorization left
    the payment held with no booking. The insert is retried within a bound."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    seen = _booking_store_fails(monkeypatch, 1)
    _agree()
    booked = _confirm(itinerary_id, hold_id)
    assert booked.get("booking_status") == "confirmed", booked
    assert seen["n"] == 1
    (row,) = _bookings()
    assert (row["payment"]["status"], row["payment"]["simulated"]) == ("authorized", False)
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


def test_a_booking_write_that_landed_although_the_store_raised_is_not_written_twice(client, rail, monkeypatch):
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _booking_store_fails(monkeypatch, 1, lands=True)
    _agree()
    booked = _confirm(itinerary_id, hold_id)
    assert booked.get("booking_status") == "confirmed", booked
    (row,) = _bookings()
    assert row["confirmationId"] == hold_id and row["bookingReference"] == booked["booking_reference"]


def test_an_authorized_payment_whose_booking_cannot_be_written_is_recovered_without_paying_again(
    client, rail, monkeypatch,
):
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    assert (result["payment_status"], result["payment_exposure"], result["payment_new_attempt"]) == (
        "authorized", "HELD", True)
    assert "not to confirm again" in result["remedy"] and "nothing is held" not in result["remedy"]
    assert result["payment_references"]["processorTransactionId"] == "txn-1"
    assert _bookings() == []
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["state"], record["exposure"]) == ("authorized", "HELD")
    assert (record["recovery"]["id"], record["recovery"]["itineraryId"], record["recovery"]["confirmationId"]) == (
        business_ref, itinerary_id, hold_id)
    state, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes"))
    assert state["state"] == "unknown"
    sent = (len(rail.processor.requests), len(rail.mcp.posts))

    _agree("turn-yes-again")
    again = _confirm(itinerary_id, hold_id)
    _refused(again, "payment_previous_attempt_authorized")
    assert (again["payment_exposure"], again["payment_new_attempt"]) == ("HELD", False)

    rail.bind(user="someone-else", session=SESSION)
    assert asyncio.run(booking.recover_booking(itinerary_id))["state"] == "refused"
    assert _bookings() == []

    rail.bind(user=USER, session=SESSION)
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (True, "committed")
    # Described from the payment's own record as it stands now, beside what the row recorded.
    assert recovered["booking"]["payment"] == {"provider": "visa_sandbox", "simulated": False, "status": "authorized",
                                               "exposure": "HELD", "recorded_status": "authorized"}
    assert "authorized in the Visa and Cybersource sandbox and not captured" in recovered["booking"]["disclaimer"]
    (row,) = _bookings()
    assert (row["confirmationId"], row["itineraryId"], row["payment"]["status"]) == (hold_id, itinerary_id, "authorized")
    assert row["payment"]["references"]["processorTransactionId"] == "txn-1" and row["recoveredAt"]
    assert row["consentRecord"] == record["recovery"]["consentRecord"]
    assert (len(rail.processor.requests), len(rail.mcp.posts)) == sent
    assert asyncio.run(store.read("confirmations", hold_id, USER)) is None
    repeat = asyncio.run(booking.recover_booking(itinerary_id))
    assert (repeat["recovered"], repeat["state"]) == (False, "committed") and len(_bookings()) == 1
    state, row = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes"))
    assert state["state"] == "committed" and row is not None


def test_recovery_needs_nothing_the_process_that_paid_kept_in_memory(client, rail, keys, monkeypatch):
    itinerary_id, _, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    restarted = Rail(keys)
    provider.set_provider(restarted.provider)
    rail.bind(user=USER, session=SESSION)
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (True, "committed")
    assert restarted.processor.requests == [] and restarted.mcp.posts == []
    assert len(_bookings()) == 1


def test_a_recovery_that_meets_the_store_still_failing_stays_unknown(client, rail, monkeypatch):
    itinerary_id, _, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    _booking_store_fails(monkeypatch, 10)
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (False, "unknown")
    assert _bookings() == []


def test_recovery_leaves_an_unknown_payment_unknown_and_writes_nothing(client, rail):
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    rail.processor.mode = "timeout"
    _agree()
    _refused(_confirm(itinerary_id, hold_id), "payment_unknown")
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"], recovered["exposure"]) == (False, "unknown", "POSSIBLE")
    assert _bookings() == []
    _agree("turn-yes-again")
    again = _confirm(itinerary_id, hold_id)
    _refused(again, "payment_previous_attempt_unresolved")
    assert (again["payment_exposure"], again["payment_new_attempt"]) == ("POSSIBLE", False)
    assert "may be holding money" in again["remedy"]
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


@pytest.mark.parametrize(("status", "exposure", "code"), [
    ("unknown", "POSSIBLE", "payment_previous_attempt_unresolved"),
    ("unknown", "HELD", "payment_previous_attempt_unresolved"),
    ("authorized", "HELD", "payment_previous_attempt_authorized"),
], ids=["unknown-possible", "unknown-held", "authorized"])
def test_a_refused_repeat_never_tells_the_traveller_nothing_is_held(status, exposure, code):
    refused = provider.PaymentOutcome(
        "visa_sandbox", False, status, exposure, "An earlier attempt.", code="payment_outcome_unknown",
        references={"ledger": "pay-x", "attempt": "1", "newAttempt": "not_sent", "processorTransactionId": "txn-1"},
        new_attempt=False)
    error = booking._unpaid_error(refused).to_result()
    assert error["error_code"] == code
    words = json.dumps(error).lower()
    assert "nothing is held" not in words and "new booking request is needed" not in words
    assert re.search(r"not (to )?confirm again", error["remedy"])
    assert error["payment_new_attempt"] is False and error["payment_references"]["processorTransactionId"] == "txn-1"
    assert "newAttempt" not in error["payment_references"]


def test_only_an_outcome_that_proves_nothing_is_held_says_so():
    nothing = provider.PaymentOutcome("visa_sandbox", False, "not_sent", "NONE", "Not sent.", code="credential_not_issued")
    assert "nothing is held" in booking._unpaid_error(nothing).to_result()["remedy"]
    unknown = provider.PaymentOutcome("visa_sandbox", False, "unknown", "NONE", "Unknown.", code="credential_outcome_unknown")
    assert "nothing is held" not in booking._unpaid_error(unknown).to_result()["remedy"]


def test_the_recovery_and_report_routes_write_nothing_for_a_caller_who_cannot_pay(client, monkeypatch):
    _quote(client)
    for rail_name in ("simulated", "visa_sandbox"):
        monkeypatch.setenv("AC_PAYMENT_PROVIDER", rail_name)
        provider.reset_provider()
        for path in ("/api/payments/recover", "/api/payments/report"):
            response = client.post(path, json={"session_id": SESSION}, headers={CLIENT_USER_HEADER: USER})
            assert response.status_code == 409, (rail_name, path, response.text)
            body = response.json()
            assert body.get("recovered", body.get("delivered")) is False
    assert _bookings() == [] and asyncio.run(store.query("payments", USER, limit=10)) == []
    assert client.post("/api/payments/recover", json={"session_id": ""},
                       headers={CLIENT_USER_HEADER: USER}).status_code == 422


# --------------------------------------------------------------------------------
# A held payment's money is described whatever can be rebuilt; the booking and the release
# of its authorization never both happen
# --------------------------------------------------------------------------------

def test_a_held_payment_with_no_recovery_record_never_invites_a_fresh_approval(client, rail, monkeypatch):
    """The review's legacy case: an authorized, held payment whose record carries no recovery
    payload was answered as a spent approval — "request booking again"."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    record.pop("recovery")
    asyncio.run(store.upsert("payments", {k: v for k, v in record.items() if not k.startswith("_")}))
    before = len(rail.processor.requests)
    _agree("turn-yes-again")
    again = _confirm(itinerary_id, hold_id)
    _refused(again, "payment_previous_attempt_authorized")
    assert (again["payment_exposure"], again["payment_recoverable"], again["payment_new_attempt"]) == ("HELD", False, False)
    assert again["payment_references"]["processorTransactionId"] == "txn-1"
    words = (again["message"] + " " + again["remedy"]).lower()
    assert "not to confirm again, approve again or request a new booking" in words
    assert "again to get a fresh" not in words and "request booking again" not in words
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"], recovered["reason"]) == (False, "unrecoverable", "no_recovery_record")
    assert recovered["payment"]["exposure"] == "HELD"
    assert _bookings() == [] and len(rail.processor.requests) == before


def test_a_written_booking_keeps_its_authorization_from_being_reversed(client, rail):
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _agree()
    assert _confirm(itinerary_id, hold_id).get("booking_status") == "confirmed"
    business_ref = booking.booking_document_id(itinerary_id)
    held = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert (held["state"], held["attempt"], held["by"]) == ("recorded", 1, "booking")
    rail.bind(user=USER, session=SESSION)
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_recorded"}
    assert (asyncio.run(ledger.read(business_ref, USER))["state"], len(_bookings())) == ("authorized", 1)


def test_a_booking_read_absent_after_failed_inserts_keeps_its_authorization_held(client, rail, monkeypatch):
    """The 20:56Z review: a read that finds no booking after inserts that raised is not proof
    the booking is absent — the store may still apply one of those writes. The claim stays
    uncertain, so the authorization is not released, and a write that lands late is the
    booking the payment paid for: recovery recognises it, writes nothing twice, and the money
    stays held for it."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["state"], record["finalization"]["state"]) == ("authorized", "uncertain")
    rail.bind(user=USER, session=SESSION)
    sent = len(rail.processor.requests)
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    # One of the writes that raised is applied late, exactly as it was sent.
    late = {**record["recovery"], "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    assert asyncio.run(store.create("bookings", late)) is True
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (False, "committed")
    # The claim stays uncertain over a booking now on file: the reversal is still refused.
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert len(_bookings()) == 1 and len(rail.processor.requests) == sent
    assert asyncio.run(ledger.read(business_ref, USER))["state"] == "authorized"


def test_a_recovery_whose_inserts_fail_never_releases_the_authorization(client, rail, monkeypatch):
    """The same rule on the manual path: a recovery whose every insert raised, then read no
    booking, leaves the claim uncertain; a later recovery writes the booking."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = booking.booking_document_id(itinerary_id)
    seen = _booking_store_fails(monkeypatch, booking.BOOKING_INSERT_ATTEMPTS)
    rail.bind(user=USER, session=SESSION)
    failed = asyncio.run(booking.recover_booking(itinerary_id))
    assert (failed["recovered"], failed["state"], seen["n"]) == (False, "unknown", booking.BOOKING_INSERT_ATTEMPTS)
    held = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert (held["state"], held["by"]) == ("uncertain", "recovery")
    assert asyncio.run(rail.provider.reverse(business_ref))["reason"] == "order_being_recorded"
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (True, "committed") and len(_bookings()) == 1


def test_a_legacy_booking_without_finalization_keeps_its_authorization_from_being_reversed(client, rail):
    """The 20:56Z review's P1: a booking written before finalization claims existed has none,
    and the reversal used to release its authorization. The booking row itself is read first.
    The record is shaped as such a build wrote it: no claim, and no stamp on its attempt."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _agree()
    assert _confirm(itinerary_id, hold_id).get("booking_status") == "confirmed"
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    asyncio.run(store.upsert("payments", {k: v for k, v in record.items()
                                          if not k.startswith("_") and k not in ("finalization", ledger.WRITER_FENCE)}))
    rail.bind(user=USER, session=SESSION)
    sent = len(rail.processor.requests)
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_recorded"}
    assert len(rail.processor.requests) == sent
    assert asyncio.run(ledger.read(business_ref, USER))["state"] == "authorized"
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["state"], recovered["booking"]["payment"]["status"]) == ("committed", "authorized")


def test_a_booking_row_that_cannot_be_read_keeps_its_authorization(client, rail, monkeypatch):
    """With no finalization to go on, a booking that cannot be read is not a booking known to
    be absent: the reversal is refused rather than sent."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _agree()
    assert _confirm(itinerary_id, hold_id).get("booking_status") == "confirmed"
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    asyncio.run(store.upsert("payments", {k: v for k, v in record.items()
                                          if not k.startswith("_") and k not in ("finalization", ledger.WRITER_FENCE)}))
    real_read = store.read

    async def unreadable(container, item_id, user_id=None):
        if container == "bookings":
            raise RuntimeError("offline: the booking store cannot be read")
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", unreadable)
    rail.bind(user=USER, session=SESSION)
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "business_record_unverified"}


def test_a_legacy_payment_whose_booking_lands_after_an_absent_read_keeps_its_authorization(client, rail, monkeypatch):
    """The 05:07Z review, in travel: a payment made by a build from before booking writers took
    claims — its attempt unstamped, its booking not yet on file when the reversal looked. That
    build's writer never claims, so the booking can land after the read; here it does. The
    reversal is refused before the processor's credentials are read or anything is sent, the
    payment record is untouched, and the booking that landed is the one the held payment paid
    for: recovery finds it and writes nothing twice."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    asyncio.run(store.upsert("payments", {k: v for k, v in record.items()
                                          if not k.startswith("_") and k not in ("finalization", ledger.WRITER_FENCE)}))
    before = asyncio.run(ledger.read(business_ref, USER))
    late = {**record["recovery"], "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    real_read = store.read
    landed: dict = {}

    async def old_writer_lands_after_the_read(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == "bookings" and item_id == business_ref and not landed:
            landed["created"] = await store.create("bookings", late)
        return row

    reads: list[int] = []
    real_credentials = rail.provider._processor_credentials

    async def counted():
        reads.append(1)
        return await real_credentials()

    monkeypatch.setattr(store, "read", old_writer_lands_after_the_read)
    monkeypatch.setattr(rail.provider, "_processor_credentials", counted)
    rail.bind(user=USER, session=SESSION)
    sent = len(rail.processor.requests)
    assert asyncio.run(rail.provider.reverse(business_ref)) == {
        "reversed": False, "reason": "legacy_writer_unfenced", "unfenced": "current_attempt"}
    assert landed == {"created": True} and reads == [] and len(rail.processor.requests) == sent
    after = asyncio.run(ledger.read(business_ref, USER))
    assert after["_etag"] == before["_etag"] and (after["state"], after["exposure"]) == ("authorized", "HELD")
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (False, "committed")
    assert recovered["booking"]["payment"]["status"] == "authorized"
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_recorded"}
    assert len(_bookings()) == 1 and len(rail.processor.requests) == sent and reads == []


@pytest.mark.parametrize(("ledger_state", "steps", "status", "state"), [
    ("reversed", [], "reversed", "payment_reversed"),
    ("authorized", [{"op": "reverse", "state": "unknown"}], "unknown", "payment_unresolved"),
    ("unknown", [], "unknown", "payment_unresolved"),
], ids=["reversed-before-the-fix", "reversal-unresolved", "outcome-unknown"])
def test_a_booking_on_file_is_never_reported_paid_over_its_payment_records_word(
    client, rail, ledger_state, steps, status, state,
):
    """The 20:56Z review's P1, second half: an existing booking row was returned as committed
    and paid while its payment's record said the authorization was reversed. The payment's own
    record is read before an existing receipt is returned, and neither record is rewritten to
    agree with the other."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _agree()
    assert _confirm(itinerary_id, hold_id).get("booking_status") == "confirmed"
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    record.update(state=ledger_state, exposure="NONE" if ledger_state == "reversed" else "HELD")
    record["steps"] = record["steps"] + [{**s, "clientReference": business_ref + "-a1"} for s in steps]
    asyncio.run(store.upsert("payments", {k: v for k, v in record.items() if not k.startswith("_")}))
    rail.bind(user=USER, session=SESSION)
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"], recovered["payment"]["status"]) == (False, state, status)
    assert "nothing was charged a second time" not in recovered["booking"]["message"]
    assert recovered["booking"]["payment_follow_up"] is True
    # Neither record was rewritten to agree with the other.
    (row,) = _bookings()
    assert row["payment"]["status"] == "authorized"
    assert asyncio.run(ledger.read(business_ref, USER))["state"] == ledger_state
    # The confirm path's resume answers the same way, and so does a reloaded page.
    _agree("turn-yes-again")
    resumed = _confirm(itinerary_id, hold_id)
    assert resumed["payment"]["status"] == status and resumed.get("payment_follow_up") is True
    restored = asyncio.run(outcome.session_commerce(SESSION, USER))
    assert restored["booking"]["payment"]["status"] == status


def test_a_reconciliation_that_settles_the_payment_is_what_the_receipt_then_says(client, rail):
    """A lifecycle change made by reconciliation is read the same way: a booking on file whose
    payment was unknown is reported unresolved, and authorized once reconciliation settles it."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _agree()
    assert _confirm(itinerary_id, hold_id).get("booking_status") == "confirmed"
    business_ref = booking.booking_document_id(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    authorized = copy.deepcopy(record)
    record.update(state="unknown", exposure="HELD")
    asyncio.run(store.upsert("payments", {k: v for k, v in record.items() if not k.startswith("_")}))
    rail.bind(user=USER, session=SESSION)
    assert asyncio.run(booking.recover_booking(itinerary_id))["state"] == "payment_unresolved"
    asyncio.run(store.upsert("payments", {k: v for k, v in authorized.items() if not k.startswith("_")}))
    settled = asyncio.run(booking.recover_booking(itinerary_id))
    assert (settled["state"], settled["booking"]["payment"]["status"]) == ("committed", "authorized")


@pytest.mark.parametrize("read", ["missing", "exception"])
def test_a_spent_approval_whose_payment_record_is_not_found_is_never_offered_again(client, rail, monkeypatch, read):
    """The 20:56Z review's P2: the payment record read back as absent and the spent approval was
    answered "Request booking again". Absence is not proof nothing was sent: the itinerary
    records, before the redeem, that the approval was used on a rail that keeps payment records."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = booking.booking_document_id(itinerary_id)
    trip = asyncio.run(store.read("itineraries", itinerary_id, USER))
    assert [(a["holdId"], a["ledger"], a["rail"]) for a in trip["paymentAttempts"]] == [
        (hold_id, business_ref, "visa_sandbox")]
    real_read = ledger.read

    async def gone(ref, user_id=None):
        if ref == business_ref:
            if read == "exception":
                raise RuntimeError("offline: the payment record cannot be read")
            return None
        return await real_read(ref, user_id)

    monkeypatch.setattr(ledger, "read", gone)
    rail.bind(user=USER, session=SESSION)
    sent = rail.sent()
    _agree("turn-yes-again")
    again = _confirm(itinerary_id, hold_id)
    _refused(again, "payment_previous_attempt_unresolved")
    assert (again["payment_exposure"], again["payment_new_attempt"]) == ("POSSIBLE", False)
    assert "not to confirm again" in again["remedy"] and "fresh confirmation" not in again["remedy"]
    assert rail.sent() == sent
    state, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes-again"))
    assert state["state"] == "unknown"


def test_an_approval_that_was_never_used_for_a_payment_is_still_refused_as_expired(client, rail):
    """The other side of the same rule: an itinerary with no recorded payment attempt and no
    payment record is an approval that simply lapsed, and the traveller is told to book again."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    asyncio.run(store.delete("confirmations", hold_id, USER))
    _agree()
    refused = _confirm(itinerary_id, hold_id)
    _refused(refused, "unknown_confirmation")
    assert "paymentAttempts" not in asyncio.run(store.read("itineraries", itinerary_id, USER))


def test_a_payment_attempt_that_cannot_be_recorded_spends_nothing(client, rail, monkeypatch):
    """The itinerary records the attempt before the redeem; if it cannot, the approval is not
    spent and nothing is sent."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    real_upsert = store.upsert

    async def trips_fail(container, doc, **kwargs):
        if container == "itineraries" and doc.get("paymentAttempts"):
            raise RuntimeError("offline: the itinerary cannot be written")
        return await real_upsert(container, doc, **kwargs)

    monkeypatch.setattr(store, "upsert", trips_fail)
    sent = rail.sent()
    _agree()
    _refused(_confirm(itinerary_id, hold_id), "payment_not_started")
    assert asyncio.run(store.read("confirmations", hold_id, USER)) is not None
    assert rail.sent() == sent and _bookings() == []


def test_a_booking_whose_fate_is_unknown_keeps_its_authorization_and_recovery_finishes_it(client, rail, monkeypatch):
    """Every insert failed and the booking could not be read either: whether it exists is not
    known, so the claim stays, the reversal stays refused, and recovery writes the booking."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    real_create, real_read = store.create, store.read
    broken = {"on": False}

    async def create(container, doc):
        if container == "bookings" and broken.get("armed", True):
            broken["on"] = True
            raise RuntimeError("offline: the booking store is failing")
        return await real_create(container, doc)

    async def read(container, item_id, user_id=None):
        if container == "bookings" and broken["on"]:
            raise RuntimeError("offline: the booking store cannot be read either")
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "create", create)
    monkeypatch.setattr(store, "read", read)
    _agree()
    _refused(_confirm(itinerary_id, hold_id), "booking_record_unknown")
    broken.update(on=False, armed=False)
    business_ref = booking.booking_document_id(itinerary_id)
    assert asyncio.run(ledger.read(business_ref, USER))["finalization"]["state"] == "uncertain"
    rail.bind(user=USER, session=SESSION)
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (True, "committed")
    held = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert (held["state"], held["by"], held["tookOver"]["state"]) == ("recorded", "recovery", "uncertain")
    assert len(_bookings()) == 1 and [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


def test_a_reversal_that_lands_before_the_booking_is_claimed_leaves_no_booking(client, rail, monkeypatch):
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    real = booking.payments.claim_finalization

    async def reversal_first(business_ref, **kwargs):
        assert (await rail.provider.reverse(business_ref))["reversed"] is True
        return await real(business_ref, **kwargs)

    monkeypatch.setattr(booking.payments, "claim_finalization", reversal_first)
    _agree()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "payment_reversed")
    assert (result["payment_exposure"], result["payment_status"]) == ("NONE", "authorized")
    assert "new booking request is needed" in result["remedy"]
    assert _bookings() == []


def test_a_claim_the_payment_record_cannot_answer_is_never_described_as_a_release(client, rail, monkeypatch):
    """A refused claim is not always a reversal. When the payment's record cannot answer the
    claim, the money may be held and nothing began releasing it; recovery writes the booking
    once the record answers, without another authorization."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    real = rail.provider.claim_finalization
    broken = {"on": True}

    async def unavailable(business_ref, **kwargs):
        if broken["on"]:
            raise RuntimeError("offline: the payment record cannot be read")
        return await real(business_ref, **kwargs)

    monkeypatch.setattr(rail.provider, "claim_finalization", unavailable)
    _agree()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "payment_lifecycle_unresolved")
    assert (result["payment_exposure"], result["payment_status"]) == ("POSSIBLE", "authorized")
    words = (result["message"] + " " + result["remedy"]).lower()
    assert "funds may be held" in words and "release was begun" not in words
    assert "not to confirm again, approve again or request a new booking" in words
    assert _bookings() == []
    broken["on"] = False
    rail.bind(user=USER, session=SESSION)
    recovered = asyncio.run(booking.recover_booking(itinerary_id))
    assert (recovered["recovered"], recovered["state"]) == (True, "committed")
    assert len(_bookings()) == 1 and [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


# --------------------------------------------------------------------------------
# What a page reads of the reports a booking owes Visa: whatever the money did, whether
# or not the booking exists, for its owner only, and never what a report is built from
# --------------------------------------------------------------------------------

def _reports_never_leave(rail) -> None:
    """Visa's confirmations refuses at authentication: every report provably never left."""
    rail.mcp.handlers["confirmations"] = lambda request, body: httpx.Response(401)


def _not_shown(record: dict, shown: dict) -> None:
    text = json.dumps(shown)
    inputs = record["reportInputs"]
    for value in (inputs["instructionId"], inputs["transactionReferenceId"], inputs.get("authorizationCode", "-"),
                  record.get("processorTransactionId") or "-"):
        if value != "-":
            assert value not in text, value
    assert "reportInputs" not in text and "steps" not in text


def test_an_ordinary_paid_booking_shows_the_report_it_still_owes_visa(client, rail):
    """The 22:34Z review's F3: a paid booking's receipt gave the page no way to learn that its
    report to Visa was still owed."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _reports_never_leave(rail)
    _agree()
    assert _confirm(itinerary_id, hold_id).get("booking_status") == "confirmed"
    paid = asyncio.run(outcome.session_commerce(SESSION, USER))["booking"]["payment"]
    assert (paid["status"], paid["exposure"], paid["reference"]) == ("authorized", "HELD", itinerary_id)
    assert (paid["report"], paid["reports_owed"]) == ("pending", 1)
    assert paid["reports"] == [{"attempt": 1, "current": True, "status": "pending"}]
    # The same through the route a page reads; another traveller reading the same ids sees nothing.
    mine = client.get(f"/api/session/{SESSION}", headers={CLIENT_USER_HEADER: USER}).json()
    assert mine["booking"]["payment"]["report"] == "pending"
    _not_shown(asyncio.run(ledger.read(booking.booking_document_id(itinerary_id), USER)), mine["booking"]["payment"])
    theirs = client.get(f"/api/session/{SESSION}", headers={CLIENT_USER_HEADER: "someone-else"}).json()
    assert theirs.get("booking") is None and "payment" not in theirs


def test_a_declined_booking_shows_the_report_it_owes_visa_and_holds_nothing(client, rail):
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    rail.processor.mode = "decline"
    _reports_never_leave(rail)
    _agree()
    _refused(_confirm(itinerary_id, hold_id), "payment_declined")
    restored = asyncio.run(outcome.session_commerce(SESSION, USER))
    payment = restored["payment"]
    assert restored["booking"] is None
    assert (payment["state"], payment["reference"], payment["report"], payment["reports_owed"]) == (
        "declined", itinerary_id, "pending", 1)
    _not_shown(asyncio.run(ledger.read(booking.booking_document_id(itinerary_id), USER)), payment)
    assert "payment" not in asyncio.run(outcome.session_commerce(SESSION, "someone-else"))
    store.set_current_user("someone-else")
    assert asyncio.run(outcome.payment_state(itinerary_id)) is None


def test_a_booking_after_a_declined_attempt_still_shows_that_attempts_owed_report(client, rail):
    """Historical debt: the decline's report is carried across the retry and stays visible
    beside the paid attempt's own, each named by attempt."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    received = rail.mcp.handlers["confirmations"]
    rail.processor.mode = "decline"
    _reports_never_leave(rail)
    _agree()
    _refused(_confirm(itinerary_id, hold_id), "payment_declined")
    rail.processor.mode = "approve"
    rail.mcp.handlers["confirmations"] = received
    assert _chat(client, "book it")["pending_confirmation"]["awaiting_user_confirmation"] is True
    (again,) = [h for h in asyncio.run(store.query("confirmations", USER, limit=10)) if h.get("status") == "pending"]
    _visa_ready(rail, again["id"], total)
    _agree("turn-yes-2")
    assert _confirm(itinerary_id, again["id"]).get("booking_status") == "confirmed"
    paid = asyncio.run(outcome.session_commerce(SESSION, USER))["booking"]["payment"]
    assert paid["status"] == "authorized"
    assert paid["reports"] == [{"attempt": 1, "current": False, "status": "pending"},
                               {"attempt": 2, "current": True, "status": "reported"}]
    assert (paid["report"], paid["reports_owed"]) == ("pending", 1)
