"""Fence compatibility in the shop: a fence at a cart's order key is never an order.

docs/13 (not published), "Releasing an authorization after an ambiguous write". Nothing in the application creates
a fence: only the offline producer does, when a test calls it, and ``provider.RELEASE_PROOFS`` is
empty. So most fences here are planted by the test, the way the producer creates them; the rest are
made by the producer itself, and one test opens the release gate, for that test only, to give the
producer's claim back on its proof. What is under test is everything else meeting one: each projection that
reads orders leaves it out; a writer that meets one, late or for a later attempt, reports that
nothing was written and never a receipt or a sale; a payment on the Visa rail proceeds only on an
order key the store answers is empty, and is refused before anything is spent, read or sent
otherwise; nothing deletes the fence or an order that replaced one, and nothing lets it expire.
Offline throughout: the in-memory store, and the Visa rail wired to fakes.
"""

from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path

import pytest

from shopping_concierge import outcome, planner, store, telemetry
from shopping_concierge.payments import fence, fence_producer, fence_replacement, ledger, provider
from shopping_concierge.tools import cart as cart_tools
from shopping_concierge.tools import checkout
from test_payment_checkout import (  # noqa: F401 - the shop's payment fixtures and helpers
    SESSION, USER, _agree, _confirm, _orders, _quote, _refused, _unrecorded, _visa_ready, client,
)
from test_payments import Rail, keys, rail, tenant_env  # noqa: F401 - the Visa rail, wired to fakes

SOURCE = Path(checkout.__file__).parents[1]


def _key(cart_id: str) -> str:
    return checkout.order_document_id(cart_id)


def _fence_for(cart_id: str, *, attempt: int = 1, token: str = "tok-release", owner: str = USER) -> dict:
    return fence.fence_document(container="orders", purchase=_key(cart_id), owner=owner, attempt=attempt,
                                token=token, created_at=time.time())


def _plant(cart_id: str, **kw) -> dict:
    """A fence at the cart's order key, created insert-if-absent as the producer would. Returns it as stored."""
    assert asyncio.run(store.create("orders", _fence_for(cart_id, **kw)))
    return _row(cart_id)


def _row(cart_id: str, owner: str = USER) -> dict | None:
    return asyncio.run(store.read("orders", _key(cart_id), owner))


def _sales() -> list[dict]:
    return [e for e in telemetry._recent if e.get("kind") == "business" and e.get("name") == "order_placed"]


def _look(turn: str = "turn-look") -> None:
    store.set_current_user(USER)
    telemetry.bind_session(SESSION, USER, turn)


def _earlier_attempt_reversed(rail, cart_id: str) -> None:
    """Attempt 1 of this cart's purchase, authorized and then reversed while its order was absent
    and its attempt stamped — which this build allows — so that a later approval is attempt 2."""
    payer = rail.bind(user=USER, session=SESSION)
    asyncio.run(rail.instruct(payer, hold="cnf-earlier", amount="10.00"))
    provider.set_provider(rail.provider)
    business_ref = _key(cart_id)
    purchase = provider.Purchase(
        domain="order", business_ref=business_ref, hold_id="cnf-earlier", amount="10.00", currency="USD",
        description="1 item(s)", recovery={"id": business_ref, "userId": USER, "cartId": cart_id,
                                           "confirmationId": "cnf-earlier"})
    assert asyncio.run(rail.provider.execute(purchase)).status == "authorized"
    assert asyncio.run(rail.provider.reverse(business_ref))["reversed"] is True


# --------------------------------------------------------------------------------
# No projection shows, counts or resumes a fence as an order
# --------------------------------------------------------------------------------

def test_no_projection_shows_counts_or_resumes_a_fence_as_an_order(client):
    """The order lookup the model uses, the shopper's history, the turn's outcome, a reloaded
    page, the cart's edit guard and the resume path all read the cart's order key. A fence there
    is no order in any of them, nothing is counted as a sale, and an order elsewhere is still
    found and counted alone."""
    cart_id, hold_id, _ = _quote(client)
    planted = _plant(cart_id)
    _look()
    telemetry._recent.clear()
    assert asyncio.run(checkout.get_order())["found"] is False
    _refused(asyncio.run(checkout.get_order(order_reference="ORD-NONE")), "order_not_found")
    assert asyncio.run(checkout._derive_history([], None, None)) == []
    assert asyncio.run(outcome.durable_order(cart_id)) is None
    state, row = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-look"))
    assert row is None and state["state"] == "not_committed"
    assert asyncio.run(outcome.session_commerce(SESSION, USER))["order"] is None
    cart = asyncio.run(store.read("carts", cart_id, USER))
    assert asyncio.run(cart_tools._refuse_if_ordered(cart)) == cart, "still a draft, editable"
    assert asyncio.run(checkout._resume_committed_order(cart, hold_id)) is None
    assert _sales() == [] and _row(cart_id) == planted

    elsewhere = {"id": _key("cart-elsewhere"), "userId": USER, "cartId": "cart-elsewhere",
                 "orderReference": "ORD-ELSE1", "placedAt": "2026-10-24T00:00:00+00:00", "orderTotalUsd": 12.0,
                 "lines": [{"title": "a thing"}], "status": "confirmed"}
    assert asyncio.run(store.create("orders", elsewhere))
    found = asyncio.run(checkout.get_order())
    assert (found["order_reference"], found["orders_placed"]) == ("ORD-ELSE1", 1)
    assert [e["order_reference"] for e in asyncio.run(checkout._derive_history([], None, None))] == ["ORD-ELSE1"]


def test_on_the_simulated_rail_a_fenced_key_takes_no_order_and_charges_nothing(client):
    """The simulated rail keeps no payment record, so nothing is asked before the redeem; its
    insert meets the fence and says so. Never "already ordered", never a receipt or a sale."""
    cart_id, hold_id, _ = _quote(client)
    planted = _plant(cart_id)
    _agree()
    telemetry._recent.clear()
    result = _confirm(cart_id, hold_id)
    _refused(result, "order_fenced")
    assert "takes no payment" in result["message"] and "start a new cart" in result["remedy"]
    assert _orders() == [planted] and _sales() == []
    assert asyncio.run(store.read("carts", cart_id, USER)).get("status") != "ordered"


# --------------------------------------------------------------------------------
# A writer that meets a fence: never success, never a receipt
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "after-a-restart"])
def test_a_late_writer_of_the_fenced_attempt_never_reports_an_order(client, rail, keys, monkeypatch, restart):
    """An authorized payment whose order insert kept failing, then fenced the way the producer
    would: it takes the attempt's finalization claim over and creates the fence under it. After
    that the old writer's delayed insert cannot land; the same insert again reports "fenced";
    the spent approval is told the money is held and needs follow-up; the recovery claims and
    writes nothing; and the reversal still refuses, with the money held and nothing sent. After a
    restart too: what is recognised is the stored fence, not anything a process remembers."""
    cart_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "order_record_unknown")
    business_ref = _key(cart_id)
    rail.bind(user=USER, session=SESSION)
    taken = asyncio.run(rail.provider.claim_finalization(business_ref, attempt=1, by="release"))
    assert taken["state"] == "claimed"
    planted = _plant(cart_id, attempt=1, token=taken["token"])
    rails = [rail]
    if restart:
        rails.append(Rail(keys))
        provider.set_provider(rails[-1].provider)
        rail.bind(user=USER, session=SESSION)
    reversing = provider.get_provider()
    before = asyncio.run(ledger.read(business_ref, USER))
    sent = [r.sent() for r in rails]
    telemetry._recent.clear()

    late = {**before["recovery"], "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    assert asyncio.run(store.create("orders", late)) is False, "the delayed insert cannot land"
    assert asyncio.run(checkout._insert_order(late)) == ("fenced", None)

    _agree("turn-again")
    again = _confirm(cart_id, hold_id)
    _refused(again, "payment_previous_attempt_authorized")
    assert again["payment_recoverable"] is False and "closed for good" in again["message"]
    assert asyncio.run(checkout.recover_order(cart_id)) == {
        "recovered": False, "state": "refused", "reason": "order_fenced"}
    assert asyncio.run(reversing.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}

    after = asyncio.run(ledger.read(business_ref, USER))
    assert after["_etag"] == before["_etag"] and (after["state"], after["exposure"]) == ("authorized", "HELD")
    assert [r.sent() for r in rails] == sent and _sales() == []
    assert _row(cart_id) == planted and asyncio.run(checkout.get_order())["found"] is False


def test_a_checkout_whose_insert_meets_a_fence_reports_nothing_placed(client, rail, monkeypatch):
    """The fence lands between the checkout's first insert, which raised, and its retry: the retry
    is refused by the store and finds the fence. The turn says no order was placed and funds may
    be held; no receipt, no sale, the cart is not ordered, the claim stays uncertain and the money
    stays held."""
    cart_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    real_create = store.create
    planted: dict = {}

    async def fenced_between_tries(container, doc):
        if container == "orders" and not planted:
            planted["created"] = await real_create("orders", _fence_for(cart_id))
            raise RuntimeError("offline injected order store outage")
        return await real_create(container, doc)

    monkeypatch.setattr(store, "create", fenced_between_tries)
    _agree()
    telemetry._recent.clear()
    result = _confirm(cart_id, hold_id)
    _refused(result, "order_fenced")
    assert planted == {"created": True}
    assert (result["payment_status"], result["payment_exposure"]) == ("authorized", "HELD")
    assert "not to confirm again" in result["remedy"]
    assert [fence.is_fence(r) for r in _orders()] == [True] and _sales() == []
    assert asyncio.run(store.read("carts", cart_id, USER)).get("status") != "ordered"
    business_ref = _key(cart_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["state"], record["exposure"], record["finalization"]["state"]) == ("authorized", "HELD", "uncertain")
    sent = rail.sent()
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert asyncio.run(checkout.recover_order(cart_id))["reason"] == "order_fenced"
    assert rail.sent() == sent


# --------------------------------------------------------------------------------
# A later attempt: refused before it pays, and never replaces the fence
# --------------------------------------------------------------------------------

def test_a_later_attempt_is_refused_before_it_pays_when_its_key_holds_a_fence(client, rail):
    """Attempt 1 was reversed and its key fenced. A new approval for the same cart reuses the same
    order key, so its order could never be written there: it is refused before the redeem, with
    the approval kept, nothing recorded on the cart, no payment attempt and nothing sent."""
    cart_id, hold_id, total = _quote(client)
    _earlier_attempt_reversed(rail, cart_id)
    planted = _plant(cart_id, attempt=1, token="tok-earlier-release")
    _visa_ready(rail, hold_id, total)
    before = asyncio.run(ledger.read(_key(cart_id), USER))
    _agree()
    sent = rail.sent()
    result = _confirm(cart_id, hold_id)
    _refused(result, "order_place_fenced")
    assert rail.sent() == sent
    assert asyncio.run(store.read("confirmations", hold_id, USER)) is not None, "the approval was not used"
    assert checkout._real_rail_attempts(asyncio.run(store.read("carts", cart_id, USER))) == []
    assert asyncio.run(ledger.read(_key(cart_id), USER))["_etag"] == before["_etag"]
    assert outcome.commitment_steps("turn-yes", USER) == (True, True), "refused before the redeem: settled"
    assert _row(cart_id) == planted


def test_a_later_attempt_that_meets_a_fence_after_paying_keeps_its_money_held_and_writes_nothing(
    client, rail, monkeypatch,
):
    """The fence appears after the check before paying — the backstop. Attempt 2 is authorized,
    its insert meets attempt 1's fence, and replacing a fence is not built: nothing is written,
    attempt 2's claim stays uncertain and its money held, the recovery refuses and the reversal
    refuses. The fence is exactly as it was."""
    cart_id, hold_id, total = _quote(client)
    _earlier_attempt_reversed(rail, cart_id)
    _visa_ready(rail, hold_id, total)
    real_execute = rail.provider.execute
    planted: dict = {}

    async def fenced_while_paying(purchase):
        paid = await real_execute(purchase)
        assert await store.create("orders", _fence_for(cart_id, attempt=1, token="tok-earlier-release"))
        planted["row"] = await store.read("orders", _key(cart_id), USER)
        return paid

    monkeypatch.setattr(rail.provider, "execute", fenced_while_paying)
    _agree()
    telemetry._recent.clear()
    result = _confirm(cart_id, hold_id)
    _refused(result, "order_fenced")
    business_ref = _key(cart_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["attempt"], record["state"], record["exposure"]) == (2, "authorized", "HELD")
    assert (record["finalization"]["attempt"], record["finalization"]["state"]) == (2, "uncertain")
    sent = rail.sent()
    assert asyncio.run(checkout.recover_order(cart_id))["reason"] == "order_fenced"
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and _sales() == []
    assert _row(cart_id) == planted["row"] and fence.provenance(_row(cart_id))["attempt"] == 1


# --------------------------------------------------------------------------------
# Nothing deletes a fenced key, and nothing lets it expire
# --------------------------------------------------------------------------------

def test_no_void_deletes_a_fence_or_an_order_that_replaced_one_whichever_rail_paid(clean_store):
    """The consent guardrail's void reads the order at the cart's key and, on the simulated rail,
    deleted what it found unless it named another order — a fence names none. Now a fence is no
    order to delete and stays; an order carrying fence lineage holds its key for good and stays,
    simulated, paid or neither; and an ordinary simulated order is deleted as before."""
    store.set_current_user(USER)
    planted = _plant("cart-fenced")
    asyncio.run(planner._void_order("cart-fenced", "ORD-ANY"))
    assert _row("cart-fenced") == planted
    for paid in ({"provider": "simulated", "simulated": True, "status": "authorized"},
                 {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}, None):
        asyncio.run(store.delete("orders", _key("cart-heir"), USER))
        heir = {"id": _key("cart-heir"), "userId": USER, "cartId": "cart-heir", "orderReference": "ORD-HEIR",
                fence.LINEAGE: [fence.provenance(planted)]}
        if paid:
            heir["payment"] = paid
        assert asyncio.run(store.create("orders", heir))
        assert asyncio.run(planner._void_order("cart-heir", "ORD-HEIR")) == "the order holds a fenced key, so it is not deleted"
        assert _row("cart-heir")["orderReference"] == "ORD-HEIR"
    assert asyncio.run(store.create("orders", {"id": _key("cart-plain"), "userId": USER, "cartId": "cart-plain",
                                               "orderReference": "ORD-PLAIN", "payment": {"simulated": True}}))
    asyncio.run(planner._void_order("cart-plain", "ORD-PLAIN"))
    assert _row("cart-plain") is None


def test_a_void_never_deletes_a_fence_that_took_the_orders_place_after_its_read(clean_store, monkeypatch):
    """Between the void's read of an ordinary order and its delete, the order goes and the key is
    fenced. The delete is conditional on the version read, so the fence is not removed on that
    older read; the void says nothing was deleted."""
    store.set_current_user(USER)
    key = _key("cart-race")
    assert asyncio.run(store.create("orders", {"id": key, "userId": USER, "cartId": "cart-race",
                                               "orderReference": "ORD-RACE", "payment": {"simulated": True}}))
    real_read = store.read
    swapped: dict = {}

    async def fenced_after_the_read(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == "orders" and item_id == key and not swapped:
            await store.delete("orders", key, USER)
            swapped["created"] = await store.create("orders", _fence_for("cart-race"))
        return row

    monkeypatch.setattr(store, "read", fenced_after_the_read)
    problem = asyncio.run(planner._void_order("cart-race", "ORD-RACE"))
    monkeypatch.setattr(store, "read", real_read)
    assert swapped == {"created": True}
    assert problem == "the order changed while it was being reversed, so nothing was deleted"
    assert fence.is_fence(_row("cart-race"))


@pytest.mark.parametrize("heir", [False, True], ids=["ordinary-order", "order-carrying-fence-lineage"])
def test_the_checkout_cleanup_of_a_reversed_order_never_frees_a_fenced_key(client, monkeypatch, heir):
    """A reversal that raced the checkout makes it remove the order row it just wrote, when the row
    names this order. An ordinary row goes, as before; a row that holds its key for good — one
    carrying fence lineage — stays, and the shopper is still told the order was reversed."""
    cart_id, hold_id, _ = _quote(client)
    real_reversed = checkout.order_was_reversed

    async def reversed_after_the_write(cart, reference, placed_at=None):
        row = await store.read("orders", _key(cart_id), USER)
        if heir and row and str(row.get("orderReference") or "") == reference and fence.LINEAGE not in row:
            await store.upsert("orders", {**{k: v for k, v in row.items() if not k.startswith("_")},
                                          fence.LINEAGE: [{"attempt": 1, "token": "tok-earlier-release"}]})
        return True

    _agree()
    monkeypatch.setattr(checkout, "order_was_reversed", reversed_after_the_write)
    result = _confirm(cart_id, hold_id)
    monkeypatch.setattr(checkout, "order_was_reversed", real_reversed)
    _refused(result, "order_reversed")
    row = _row(cart_id)
    if heir:
        assert row is not None and fence.LINEAGE in row
    else:
        assert row is None


def test_a_fence_never_expires_so_its_key_never_reopens(clean_store, monkeypatch):
    """A fence carries ``ttl`` -1, which never expires whatever the container's default. Ten
    years on it is still there and the key still refuses a create. The contrast is why: a fence
    that could expire would let the delayed create it stopped land after all."""
    store.set_current_user(USER)
    planted = _plant("cart-old")
    mortal = {**_fence_for("cart-mortal"), "ttl": 1}
    assert asyncio.run(store.create("orders", mortal))
    later = time.time() + 10 * 365 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert _row("cart-old") == planted
    assert asyncio.run(store.create("orders", {"id": _key("cart-old"), "userId": USER, "orderReference": "ORD-LATE"})) is False
    assert _row("cart-mortal") is None
    assert asyncio.run(store.create("orders", {"id": _key("cart-mortal"), "userId": USER, "orderReference": "ORD-LATE"}))


# --------------------------------------------------------------------------------
# A key that cannot be read is never taken as "no fence, no order"
# --------------------------------------------------------------------------------

def _credential_reads(rail, monkeypatch, into: list | None = None) -> list:
    """Every read of the organization's Visa credentials or of the processor's, in order, from here on."""
    reads = [] if into is None else into
    real_bundle, real_processor = rail.provider.bundle, rail.provider._processor_credentials

    async def bundle():
        reads.append("visa credentials")
        return await real_bundle()

    async def processor():
        reads.append("processor credentials")
        return await real_processor()

    monkeypatch.setattr(rail.provider, "bundle", bundle)
    monkeypatch.setattr(rail.provider, "_processor_credentials", processor)
    return reads


#: What the cart's order key holds, or how its read ends, before a payment — and the refusal for it.
_BEFORE_PAYING = {
    "unreadable, empty": "order_place_unverified",
    "unreadable, fenced": "order_place_unverified",
    "not a record": "order_place_unverified",
    "a fence": "order_place_fenced",
    "an order": "order_place_occupied",
    "an unrecognized record": "order_place_occupied",
}


@pytest.mark.parametrize("case", list(_BEFORE_PAYING))
def test_a_payment_is_refused_before_anything_is_spent_read_or_sent_unless_its_order_key_is_known_empty(
    client, rail, monkeypatch, case,
):
    """The 08:20Z review: the check before paying was best effort, and a key it could not read let the
    payment go ahead. On the Visa rail a payment now proceeds only when the store answers that the
    cart's order key is empty. A read that fails or returns no record, a fence, an order, or any other
    record: refused before the approval is redeemed, before anything is recorded on the cart or a payment
    record, before any credential is read and before anything is sent. The key is read once, and not
    again; the step is settled, the approval stays open, the key is left as it was, and the reply says
    nothing about whether an order or a payment exists."""
    cart_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    key = _key(cart_id)
    if case in ("unreadable, fenced", "a fence"):
        _plant(cart_id, token="tok-earlier-release")
    elif case == "an order":
        assert asyncio.run(store.create("orders", {"id": key, "userId": USER, "cartId": cart_id, "status": "confirmed",
                                                   "orderReference": "ORD-ON-FILE", "confirmationId": "cnf-on-file"}))
    elif case == "an unrecognized record":
        assert asyncio.run(store.create("orders", {"id": key, "userId": USER, "confirmationId": hold_id}))
    before = _row(cart_id)
    real_read = store.read
    reads: list = []

    async def read(container, item_id, user_id=None):
        if container == "orders":
            reads.append(item_id)
            if case.startswith("unreadable"):
                raise RuntimeError("offline injected store outage")
            if case == "not a record":
                return ["not", "a", "record"]
        return await real_read(container, item_id, user_id)

    credentials = _credential_reads(rail, monkeypatch)
    monkeypatch.setattr(store, "read", read)
    _agree()
    sent = rail.sent()
    telemetry._recent.clear()
    result = _confirm(cart_id, hold_id)
    monkeypatch.setattr(store, "read", real_read)
    _refused(result, _BEFORE_PAYING[case])
    assert reads == [key], "read once before paying, and not again"
    assert rail.sent() == sent and credentials == []
    assert asyncio.run(store.read("confirmations", hold_id, USER)) is not None, "the approval was not used"
    assert checkout._real_rail_attempts(asyncio.run(store.read("carts", cart_id, USER))) == []
    assert asyncio.run(ledger.read(key, USER)) is None, "no payment record was made"
    assert outcome.commitment_steps("turn-yes", USER) == (True, True), "refused before the redeem: settled"
    assert _row(cart_id) == before and _sales() == []
    words = (result["message"] + " " + result["remedy"]).lower()
    assert "nothing was charged" not in words and "was released" not in words


def test_a_payment_proceeds_on_an_order_key_the_store_answers_is_empty_and_reads_it_before_any_credential(
    client, rail, monkeypatch,
):
    """The ordinary case is unchanged: the store answers that the key is empty, and the payment and its
    order go ahead — one authorization, one order. The key is read before the rail reads any credential."""
    cart_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    events = _credential_reads(rail, monkeypatch)
    real_read = store.read

    async def read(container, item_id, user_id=None):
        if container == "orders":
            events.append("order key")
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", read)
    _agree()
    placed = _confirm(cart_id, hold_id)
    assert placed.get("order_status") == "confirmed", placed
    assert events[0] == "order key" and "visa credentials" in events, events
    (order,) = _orders()
    assert (order["payment"]["status"], order["payment"]["simulated"]) == ("authorized", False)
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


@pytest.mark.parametrize("earlier", ["held", "unknown"])
def test_a_refusal_before_paying_leaves_an_earlier_payment_held_or_unknown_exactly_as_it_was(
    client, rail, monkeypatch, earlier,
):
    """An earlier payment for the cart is held with its order unwritten, or has no known outcome. A new
    approval for the same cart then meets an order key that cannot be read: refused before anything is
    spent, recorded, read or sent. The earlier payment's record is untouched, and the outcome still reads
    unresolved, never as nothing ordered or nothing held. Once the key can be read, the same approval is
    refused for the earlier payment, as before — nothing is sent either time."""
    if earlier == "held":
        cart_id, hold_id, first = _unrecorded(client, rail, monkeypatch)
        _refused(first, "order_record_unknown")
    else:
        cart_id, hold_id, total = _quote(client)
        _visa_ready(rail, hold_id, total)
        rail.processor.mode = "timeout"
        _agree()
        _refused(_confirm(cart_id, hold_id), "payment_unknown")
    store.set_current_user(USER)
    telemetry.bind_session(SESSION, USER, "turn-quote-again")
    quoted = asyncio.run(checkout.request_checkout(cart_id=cart_id))
    again_hold = quoted["confirmation_id"]
    _visa_ready(rail, again_hold, quoted["order_total_usd"])
    business_ref = _key(cart_id)
    before = asyncio.run(ledger.read(business_ref, USER))
    attempts = checkout._real_rail_attempts(asyncio.run(store.read("carts", cart_id, USER)))
    real_read = store.read
    failed: dict = {}

    async def first_key_read_fails(container, item_id, user_id=None):
        if container == "orders" and not failed:
            failed["once"] = True
            raise RuntimeError("offline injected store outage")
        return await real_read(container, item_id, user_id)

    credentials = _credential_reads(rail, monkeypatch)
    monkeypatch.setattr(store, "read", first_key_read_fails)
    _agree("turn-yes-again")
    sent = rail.sent()
    refused = _confirm(cart_id, again_hold)
    monkeypatch.setattr(store, "read", real_read)
    _refused(refused, "order_place_unverified")
    assert rail.sent() == sent and credentials == []
    assert asyncio.run(ledger.read(business_ref, USER))["_etag"] == before["_etag"]
    assert asyncio.run(store.read("confirmations", again_hold, USER)) is not None
    assert checkout._real_rail_attempts(asyncio.run(store.read("carts", cart_id, USER))) == attempts
    assert outcome.commitment_steps("turn-yes-again", USER) == (True, True)
    found, _ = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-yes-again"))
    assert found["state"] == "unknown", found
    _agree("turn-yes-once-more")
    _refused(_confirm(cart_id, again_hold),
             "payment_already_authorized" if earlier == "held" else "payment_outcome_unknown")
    assert rail.sent() == sent


def test_on_the_simulated_rail_nothing_reads_the_order_key_before_the_order_is_written(client, monkeypatch):
    """The simulated rail takes no payment and keeps no payment record, so it has no check before paying:
    its first touch of the order key is still the order's own insert, which meets a fence as before."""
    cart_id, hold_id, _ = _quote(client)
    calls: list[str] = []
    real_read, real_create = store.read, store.create

    async def read(container, item_id, user_id=None):
        if container == "orders":
            calls.append("read")
        return await real_read(container, item_id, user_id)

    async def create(container, doc):
        if container == "orders":
            calls.append("create")
        return await real_create(container, doc)

    monkeypatch.setattr(store, "read", read)
    monkeypatch.setattr(store, "create", create)
    _agree()
    placed = _confirm(cart_id, hold_id)
    assert placed.get("order_status") == "confirmed", placed
    assert calls and calls[0] == "create", calls


def test_an_insert_whose_key_cannot_be_read_is_unrecorded_not_fenced_absent_or_ordered(clean_store, monkeypatch):
    """When the store refuses the create and every read of the key fails, what is there is not
    known: ``unrecorded``, never ``fenced``, ``absent`` or ``exists``."""
    store.set_current_user(USER)

    async def refused(container, doc):
        return False

    async def unreadable(container, item_id, user_id=None):
        raise RuntimeError("offline injected store outage")

    monkeypatch.setattr(store, "create", refused)
    monkeypatch.setattr(store, "read", unreadable)
    order = {"id": _key("cart-dark"), "userId": USER, "confirmationId": "cnf-dark"}
    assert asyncio.run(checkout._insert_order(order)) == ("unrecorded", None)


# --------------------------------------------------------------------------------
# The inventory: every reader and deleter of orders tells a fence from an order
# --------------------------------------------------------------------------------

#: Each function in this application that reads, writes or deletes the orders container by name.
#: A new one fails the test below until it has been made to tell a fence from an order.
_REVIEWED = {
    "outcome.py": {"durable_order"},
    "planner.py": {"_void_order"},
    "tools/cart.py": {"_refuse_if_ordered"},
    "tools/checkout.py": {"_insert_order", "_order_key_fenced", "_order_key_before_payment", "_resume_committed_order",
                          "recover_order", "confirm_checkout", "get_order", "_derive_history"},
}


def _order_store_calls() -> dict[str, dict[str, str]]:
    """{module: {function: source}} for each innermost function calling ``store.<op>("orders", ...)``."""
    found: dict[str, dict[str, str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        stack: list[ast.AST] = []

        class Visit(ast.NodeVisitor):
            def _function(self, node):
                stack.append(node)
                self.generic_visit(node)
                stack.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = _function

            def visit_Call(self, node):
                target = node.func
                if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                        and target.value.id == "store" and node.args and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == "orders" and stack):
                    fn = stack[-1]
                    found.setdefault(path.relative_to(SOURCE).as_posix(), {})[fn.name] = ast.get_source_segment(text, fn)
                self.generic_visit(node)

        Visit().visit(ast.parse(text))
    return found


def test_every_function_that_reads_or_deletes_orders_tells_a_fence_from_an_order():
    """The orders container is read, written or deleted by name in exactly the reviewed functions,
    and each of them consults the fence module. (The payment provider reads it through
    ``BUSINESS_RECORDS``; its fence handling is tested in test_payments.py.)"""
    found = _order_store_calls()
    assert {module: set(functions) for module, functions in found.items()} == _REVIEWED
    unaware = [f"{module}:{name}" for module, functions in found.items() for name, source in functions.items()
               if "fence." not in source]
    assert unaware == []


#: The offline modules: built and tested, and reachable from nowhere in the application.
OFFLINE = ("payments/fence_producer.py", "payments/fence_replacement.py")


def _reaches(text: str, module: str) -> bool:
    """Whether a module imports ``module``, or names it in any string but a docstring."""
    tree = ast.parse(text)
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(alias.name for alias in node.names)]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            names = [node.value] if module in node.value else []
        else:
            continue
        if any(name.split(".")[-1] == module or module in name for name in names):
            return True
    return False


def test_no_application_path_reaches_the_producer_or_the_replacement_or_opens_the_release_gate():
    """The producer and the fence replacement are built, offline only, and reachable from nowhere in the
    application: only the producer and the fence module build a fence document; no module but the
    replacement — which shares the producer's rule for a purchase — imports or names the producer outside a
    docstring, and none imports or names the replacement; only the replacement writes fence lineage; and no
    release proof kind is accepted."""
    assert provider.RELEASE_PROOFS == frozenset()
    assert fence_producer.OFFLINE_ONLY is True and fence_replacement.OFFLINE_ONLY is True
    texts = {path.relative_to(SOURCE).as_posix(): path.read_text(encoding="utf-8") for path in SOURCE.rglob("*.py")}
    assert sorted(name for name, text in texts.items() if "fence_document(" in text) == [
        "payments/fence.py", "payments/fence_producer.py"]
    assert [name for name, text in texts.items() if name not in OFFLINE and _reaches(text, "fence_producer")] == []
    assert [name for name, text in texts.items()
            if name != "payments/fence_replacement.py" and _reaches(text, "fence_replacement")] == []
    assert [name for name, text in texts.items() if "fence.LINEAGE" in text] == ["payments/fence_replacement.py"]


def test_a_row_rewritten_never_to_expire_keeps_no_earlier_deadline(clean_store, monkeypatch):
    """Cosmos DB reads an item's ttl afresh on every write, and the in-memory store now does too. A row
    first written to expire and then rewritten with ttl -1 — as a replacement of a fence would have to
    be — no longer expires on the old deadline."""
    store.set_current_user(USER)
    key = _key("cart-ttl")
    asyncio.run(store.upsert("orders", {"id": key, "userId": USER, "ttl": 1}))
    asyncio.run(store.upsert("orders", {"id": key, "userId": USER, "ttl": fence.NEVER_EXPIRES}))
    later = time.time() + 10 * 365 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert _row("cart-ttl") is not None


def test_a_fence_the_producer_made_stops_the_real_writer_the_recovery_and_the_void(client, rail, monkeypatch):
    """The offline producer, run on a payment the real checkout left held with its order unwritten:
    it takes over exactly the writer's uncertain claim and fences the key. Then the checkout's own
    insert reports "fenced", the recovery refuses, the consent guardrail's void leaves the fence, the
    lookup shows no order, and the reversal stays refused — nothing sent beyond the authorization."""
    cart_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "order_record_unknown")
    business_ref = _key(cart_id)
    rail.bind(user=USER, session=SESSION)
    writer = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert writer["state"] == "uncertain"
    sent = rail.sent()
    telemetry._recent.clear()
    made = asyncio.run(fence_producer.start(rail.provider, business_ref, attempt=1, take_over=writer["token"]))
    assert made["stage"] == "proven"
    row = _row(cart_id)
    assert fence.provenance(row)["token"] == made["token"] and row["ttl"] == fence.NEVER_EXPIRES
    late = {**asyncio.run(ledger.read(business_ref, USER))["recovery"],
            "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    assert asyncio.run(checkout._insert_order(late)) == ("fenced", None)
    assert asyncio.run(checkout.recover_order(cart_id)) == {"recovered": False, "state": "refused", "reason": "order_fenced"}
    asyncio.run(planner._void_order(cart_id, "ORD-ANY"))
    assert _row(cart_id) == row
    _look()
    assert asyncio.run(checkout.get_order())["found"] is False
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and _sales() == []


def test_a_claim_the_producer_took_from_the_real_checkout_is_given_back_on_its_proof_and_the_money_stays_held(
    client, rail, monkeypatch,
):
    """docs/13 (not published) step 4 on the shop's own path, with the gate opened for this test only. The real checkout's
    insert failed and left its claim uncertain, the money held; the offline producer takes over exactly that
    claim, fences the key and proves it; and the claim is given back on that proof through the payments
    module. That is a local record, not money: the payment record still says authorized and held, and keeps
    the release on the claim with the takeover's record and the proof. The checkout's late insert reports
    "fenced", the recovery refuses before claiming and leaves the release as it was, no order is shown, and
    nothing is reversed, read from the vault or sent."""
    cart_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "order_record_unknown")
    business_ref = _key(cart_id)
    rail.bind(user=USER, session=SESSION)
    writer = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert writer["state"] == "uncertain"
    made = asyncio.run(fence_producer.start(rail.provider, business_ref, attempt=1, take_over=writer["token"]))
    assert made["stage"] == "proven"
    fenced = _row(cart_id)
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    telemetry._recent.clear()
    claim = {"state": "claimed", "token": made["token"], "attempt": 1}
    assert asyncio.run(provider.finish_finalization(business_ref, claim, outcome="absent", proof=made["proof"])) == {
        "state": "released"}
    record = asyncio.run(ledger.read(business_ref, USER))
    held = record["finalization"]
    assert (held["state"], held["releaseProof"], held["tookOver"]["token"]) == (
        "released", made["proof"], writer["token"])
    assert (record["state"], record["exposure"]) == ("authorized", "HELD")
    found = asyncio.run(rail.provider.committed_purchase(business_ref))
    assert (found["state"], found["exposure"], found["finalization"]) == ("authorized", "HELD", "released")
    late = {**record["recovery"], "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    assert asyncio.run(checkout._insert_order(late)) == ("fenced", None)
    assert asyncio.run(checkout.recover_order(cart_id)) == {"recovered": False, "state": "refused", "reason": "order_fenced"}
    assert asyncio.run(ledger.read(business_ref, USER))["finalization"] == held
    assert _row(cart_id) == fenced
    _look()
    assert asyncio.run(checkout.get_order())["found"] is False
    assert reads == [] and rail.sent() == sent and _sales() == []


def _lost_inserts(monkeypatch, container: str) -> dict:
    """From here on, the first insert of a row into ``container`` lands and every insert's reply is lost, and
    once one has landed the key cannot be read — until ``healed`` is set. A fence's insert is left alone."""
    real_create, real_read = store.create, store.read
    state = {"landed": False, "healed": False}

    async def create(name, doc):
        if name == container and not fence.is_fence(doc) and not state["healed"]:
            if not state["landed"]:
                state["landed"] = True
                await real_create(name, doc)
            raise RuntimeError("offline: the store's reply was lost")
        return await real_create(name, doc)

    async def read(name, item_id, user_id=None):
        if name == container and state["landed"] and not state["healed"]:
            raise RuntimeError("offline: the store cannot be read")
        return await real_read(name, item_id, user_id)

    monkeypatch.setattr(store, "create", create)
    monkeypatch.setattr(store, "read", read)
    return state


@pytest.mark.parametrize("writer", ["checkout", "recovery"])
def test_the_producer_records_the_order_the_applications_own_writer_wrote_as_this_payments(
    client, rail, monkeypatch, writer,
):
    """The binding, checked against the row this application's own writers produce. The checkout's insert —
    or the recovery's — lands and every reply is lost, and the key then cannot be read: the writer's claim
    is left uncertain, with the money held. The producer, taking over exactly that claim, finds the order
    the writer wrote, bound to this payment record and attempt by everything the writer put on it, and
    records it on file. The reversal is then refused for good, the money stays held, the order is as the
    writer left it, and nothing is sent."""
    if writer == "checkout":
        cart_id, hold_id, total = _quote(client)
        _visa_ready(rail, hold_id, total)
        lost = _lost_inserts(monkeypatch, "orders")
        _agree()
        _refused(_confirm(cart_id, hold_id), "order_record_unknown")
    else:
        cart_id, hold_id, first = _unrecorded(client, rail, monkeypatch)
        _refused(first, "order_record_unknown")
        lost = _lost_inserts(monkeypatch, "orders")
        rail.bind(user=USER, session=SESSION)
        assert asyncio.run(checkout.recover_order(cart_id))["state"] == "unknown"
    lost["healed"] = True
    business_ref = _key(cart_id)
    rail.bind(user=USER, session=SESSION)
    held = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert (held["state"], held["by"]) == ("uncertain", writer)
    written = _row(cart_id)
    assert written["payment"]["references"] == {**written["payment"]["references"], "attempt": "1",
                                                "ledger": ledger.purchase_doc_id(business_ref)}
    sent = rail.sent()
    result = asyncio.run(fence_producer.start(rail.provider, business_ref, attempt=1, take_over=held["token"]))
    assert result == {"stage": "purchase_on_file",
                      "purchase": {"confirmationId": hold_id, "reference": written["orderReference"]}}
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["finalization"]["state"], record["state"], record["exposure"]) == ("recorded", "authorized", "HELD")
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_recorded"}
    assert _row(cart_id) == written and rail.sent() == sent


def test_ordinary_checkout_recovery_and_reversal_never_produce_a_fence(client, rail, monkeypatch):
    """Nothing in the application reaches the producer: a checkout whose insert failed, its
    recovery, and the reversal's refusal leave no fence at the key and no producer stage on the
    payment record."""
    cart_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "order_record_unknown")
    rail.bind(user=USER, session=SESSION)
    assert asyncio.run(checkout.recover_order(cart_id))["state"] == "committed"
    business_ref = _key(cart_id)
    assert asyncio.run(rail.provider.reverse(business_ref))["reason"] == "order_recorded"
    rows = asyncio.run(store.query("orders", USER, limit=50))
    assert rows and [fence.is_fence(r) for r in rows] == [False] * len(rows)
    assert "fence" not in asyncio.run(ledger.read(business_ref, USER))["finalization"]


def test_the_offline_replacement_puts_the_shops_own_later_order_in_the_fences_place_and_every_path_reads_it(
    client, rail, monkeypatch,
):
    """docs/13 (not published) (c) on the shop's own key and rows, offline. Attempt 1: the real checkout's inserts failed, the
    producer fenced the key, its claim was given back on its proof and the authorization reversed — the gate
    opened for that only. Attempt 2: authorized for the same cart through the payments module, since the
    checkout itself refuses a fenced key before paying; the checkout's own writer then meets the fence and
    leaves its claim uncertain. The offline replacement puts in the fence's place the order the checkout's
    own row builder makes from the payment's own record, under that writer's claim. Then the lookup shows
    it; attempt 1's late insert is a conflict and attempt 2's finds it on file; the void leaves it; the
    reversal is refused; and the key, read before any new payment, is occupied. Nothing is read from the
    vault or sent, and nothing counted as a sale, after attempt 2's authorization."""
    cart_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "order_record_unknown")
    business_ref = _key(cart_id)
    rail.bind(user=USER, session=SESSION)
    writer = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    made = asyncio.run(fence_producer.start(rail.provider, business_ref, attempt=1, take_over=writer["token"]))
    assert made["stage"] == "proven"
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    assert asyncio.run(rail.provider.finish_finalization(
        business_ref, made["token"], outcome="absent", attempt=1, proof=made["proof"])) == {"state": "released"}
    assert asyncio.run(rail.provider.reverse(business_ref))["reversed"] is True
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset())
    fenced = _row(cart_id)
    first = asyncio.run(ledger.read(business_ref, USER))
    late = {**first["recovery"], "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    later = {**first["recovery"], "confirmationId": "cnf-later", "orderReference": "ORD-LATER"}
    amount = first["purchase"]["amount"]
    payer = rail.bind(user=USER, session=SESSION)
    asyncio.run(rail.instruct(payer, hold="cnf-later", amount=amount))
    assert asyncio.run(rail.provider.execute(provider.Purchase(
        domain="order", business_ref=business_ref, hold_id="cnf-later", amount=amount, currency="USD",
        description="1 item(s)", recovery=later))).status == "authorized"
    order = checkout._placed_order(later, asyncio.run(rail.provider.committed_purchase(business_ref))["payment"])
    inserted, _, claim = asyncio.run(checkout._finalize_order(business_ref, order, attempt=2, by="checkout"))
    assert inserted == "fenced"
    held = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert (held["state"], held["token"]) == ("uncertain", claim["token"])
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    telemetry._recent.clear()
    done = asyncio.run(fence_replacement.replace(rail.provider, business_ref, attempt=2, token=claim["token"],
                                                 purchase=order))
    row = _row(cart_id)
    lineage = [{"fence": fenced["fence"], "etag": fenced["_etag"],
                "replacedBy": {"attempt": 2, "token": claim["token"]}}]
    assert done == {"stage": "replaced", "purchase": {"confirmationId": "cnf-later", "reference": "ORD-LATER"},
                    "lineage": lineage, "rowEtag": row["_etag"]}
    assert {k: v for k, v in row.items() if not k.startswith("_")} == {
        **order, "ttl": fence.NEVER_EXPIRES, fence.LINEAGE: lineage}
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["finalization"]["state"], record["state"], record["exposure"]) == ("recorded", "authorized", "HELD")
    _look()
    shown = asyncio.run(checkout.get_order())
    assert (shown["found"], shown["order_reference"], shown["order_status"]) == (True, "ORD-LATER", "confirmed")
    assert asyncio.run(checkout._insert_order(late)) == ("conflict", row)
    assert asyncio.run(checkout._insert_order(order)) == ("exists", row)
    asyncio.run(planner._void_order(cart_id, "ORD-LATER"))
    assert _row(cart_id) == row
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_recorded"}
    assert asyncio.run(checkout._order_key_before_payment(business_ref)) == "occupied"
    assert asyncio.run(ledger.read(business_ref, USER)) == record
    assert reads == [] and rail.sent() == sent and _sales() == []
