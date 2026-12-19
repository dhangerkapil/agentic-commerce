"""The offline fence producer: real producer code against the in-memory store and the Visa rail
wired to fakes, with every connection off this machine refused.

docs/13 (not published), "Releasing an authorization after an ambiguous write". The producer runs only when a
test calls it: no application module imports it, and it refuses a durable store. These tests drive
it through each answer the store can give at the key — its own fence created, or landed after a
lost reply; nothing there; this payment's own order or booking, bound to its payment record and
attempt by every binding, a genuine one that is not so bound, or a row that is not a genuine purchase
at all; another fence, or a malformed one; a store that does not answer —
and through claims that change under it, before, during and after every await, a restart in
between, and late writers before and after the fence. Production's ``RELEASE_PROOFS`` stays empty.
Where a test opens it, for that test only, it is to give the producer's claim back on its own proof
— docs/13 (not published) step 4, whether or not the claim took another over — and to show everything that gives
nothing back: no proof, another kind, a proof naming anything else, a fence gone, changed, able to
expire, someone else's or unreadable, a claim or record that changed while the fence was read, and a
write whose reply was lost. A claim given back is a local record: the authorization stays held, and
nothing is reversed, read from the vault or sent. Every attempt is named exactly (the 11:21Z review):
an int or its canonical decimal text, never a rounded or leniently read value, wherever a proof, a
fence, a claim, a record or a caller names one — and a reversal invoked after a release, here only to
show it refused, reads each exactly too.
"""

from __future__ import annotations

import copy
import decimal
import fractions
import socket
import sys

import pytest

from shopping_concierge import store
from shopping_concierge.payments import fence, fence_producer, ledger, provider
from test_payments import (  # noqa: F401 - the Visa rail, wired to fakes, and its helpers
    BUSINESS_REF, DOMAIN, USER, Rail, _authorized, _count_credentials, _without_stamp, keys, rail, tenant_env,
)

CONTAINER = provider.BUSINESS_RECORDS[DOMAIN]
REFERENCE = "orderReference" if DOMAIN == "order" else "bookingReference"
BOUGHT = "cartId" if DOMAIN == "order" else "itineraryId"
#: How a writer records the payment on the row it inserts: the rail, and the payment record and
#: attempt that paid — never a credential.
PAID = {"provider": provider.VISA_SANDBOX, "simulated": False, "status": "authorized", "exposure": "HELD",
        "code": "", "references": {"ledger": ledger.purchase_doc_id(BUSINESS_REF), "attempt": "1"}}
#: What a real checkout or booking keeps with the payment, before anything is sent, to write its order or
#: booking from: the row :func:`_order` builds names the same approval, reference and cart or trip.
KEPT = {"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1", REFERENCE: "REF-LATE1",
        BOUGHT: "bought-for-the-test"}


@pytest.fixture(autouse=True)
def _no_external_connections(monkeypatch):
    """Every connection off this machine is refused: the producer is offline, and so are its fakes."""
    real = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise OSError(f"external connection refused in an offline test: {address!r}")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


async def _key() -> dict | None:
    return await store.read(CONTAINER, BUSINESS_REF, USER)


async def _held() -> dict:
    return (await ledger.read(BUSINESS_REF, USER))["finalization"]


async def _uncertain_writer(rail) -> str:
    """A writer's claim left uncertain by an ambiguous insert, as the checkout leaves it. Its token."""
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    assert (await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="uncertain"))[
        "state"] == "uncertain"
    return claim["token"]


def _order(confirmation: str = "cnf-1", reference: str = "REF-LATE1", **changes) -> dict:
    """The order or booking a writer inserts for the payment, in the shape the writers give it:
    confirmed, naming its reference, the cart or trip it was bought for, the approval that bought
    it, and the payment record and attempt that paid."""
    row = {"id": BUSINESS_REF, "userId": USER, "status": "confirmed", "confirmationId": confirmation,
           REFERENCE: reference, BOUGHT: "bought-for-the-test", "payment": copy.deepcopy(PAID)}
    row.update(changes)
    return row


async def _authorized_for(rail, recovery: dict) -> None:
    """Authorized as :func:`_authorized` is, keeping ``recovery`` — what a real checkout or booking
    keeps with the payment to write its order or booking from."""
    payer = rail.bind()
    await rail.instruct(payer)
    purchase = provider.Purchase(domain=DOMAIN, business_ref=BUSINESS_REF, hold_id="cnf-1", amount="120.00",
                                 currency="USD", description="1 item(s)", recovery=recovery)
    assert (await rail.provider.execute(purchase)).status == "authorized"


def _fence(*, attempt: int = 1, token: str, owner: str = USER, **provenance) -> dict:
    doc = fence.fence_document(container=CONTAINER, purchase=BUSINESS_REF, owner=owner, attempt=attempt,
                               token=token, created_at=1.0)
    doc[fence.FENCE].update(provenance)
    return doc


def _held_money(record: dict) -> None:
    assert (record["state"], record["exposure"]) == ("authorized", "HELD")
    assert not [s for s in record["steps"] if s.get("op") == "reverse"]


# --------------------------------------------------------------------------------
# The fence, made and proved from what the store returns
# --------------------------------------------------------------------------------

async def test_the_producer_fences_the_key_under_the_claim_it_took_over_and_proves_it_by_readback(
    rail, monkeypatch,
):
    """The ordinary case: an insert whose outcome is unknown left the writer's claim uncertain. The
    producer takes over exactly that claim, creates its fence at the key with ttl -1, and derives
    the proof from the row read back: container, key, owner, attempt, its own token and version.
    Nothing is released, reversed or sent; the money stays held. The writer it took over can never
    land its insert now, and its ending changes nothing."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result["stage"] == "proven"
    row = await _key()
    assert fence.provenance(row) == {"container": CONTAINER, "purchase": BUSINESS_REF, "owner": USER,
                                     "attempt": 1, "token": result["token"]}
    assert row["ttl"] == fence.NEVER_EXPIRES and result["proof"] == fence.release_proof(row)
    assert fence.proves_release(result["proof"], row, container=CONTAINER, purchase=BUSINESS_REF, owner=USER,
                                attempt=1, token=result["token"])
    held = await _held()
    assert (held["state"], held["by"], held["token"], held["tookOver"]["token"]) == (
        "inserting", "fence", result["token"], writer)
    assert (held["fence"]["stage"], held["fence"]["proof"]) == ("proven", result["proof"])
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    assert await store.create(CONTAINER, _order()) is False, "the late insert cannot land"
    assert (await rail.provider.finish_finalization(BUSINESS_REF, writer, outcome="uncertain"))["state"] == "superseded"
    assert rail.sent() == sent and credentials == []


async def test_a_payment_no_writer_claimed_is_fenced_under_a_fresh_claim(rail):
    """A writer that stopped after the payment, before claiming: no claim to take over, so the
    producer takes a fresh one — with no takeover recorded — and proves its fence the same way."""
    await _authorized(rail)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    held = await _held()
    assert (result["stage"], held["by"], "tookOver" in held) == ("proven", "fence", False)
    assert fence.provenance(await _key())["token"] == result["token"]


async def test_a_create_whose_reply_was_lost_after_landing_is_found_by_its_full_provenance(rail, monkeypatch):
    """The fence lands and the reply is lost. That is not absence: the key is read, the fence there
    carries this producer's full provenance, and it is proven."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    real_create = store.create

    async def landed_then_lost(container, doc):
        if container == CONTAINER and fence.is_fence(doc):
            await real_create(container, doc)
            raise TimeoutError("offline: the reply was lost after the fence landed")
        return await real_create(container, doc)

    monkeypatch.setattr(store, "create", landed_then_lost)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result["stage"] == "proven" and fence.provenance(await _key())["token"] == result["token"]


async def test_a_lost_create_with_nothing_landed_stays_uncertain_however_often_it_is_read_and_resumes_after_a_restart(
    rail, keys, monkeypatch,
):
    """The create does not answer and nothing landed. Absence is not proof: the call is uncertain,
    and the claim and its stage are kept on the payment record. Reading absence again, twice, proves
    nothing either. After a restart — a new provider, nothing kept in memory — the token is taken
    from the record and the same fence is created again; now it lands and is proven. Nothing was
    paid, reversed or reported on the way."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    real_create = store.create
    lost = {"n": 0}

    async def lost_without_landing(container, doc):
        if container == CONTAINER and fence.is_fence(doc) and lost["n"] < 3:
            lost["n"] += 1
            raise TimeoutError("offline: no answer, and nothing was written")
        return await real_create(container, doc)

    monkeypatch.setattr(store, "create", lost_without_landing)
    sent = rail.sent()
    first = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert (first["stage"], first["reason"], first["created"]) == ("uncertain", "key_absent", None)
    held = await _held()
    assert (held["fence"]["stage"], held["token"], held["state"]) == ("creating", first["token"], "inserting")
    for _ in range(2):
        again = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"])
        assert (again["stage"], again["reason"]) == ("uncertain", "key_absent")
    assert (await _held())["fence"]["stage"] == "creating" and await _key() is None
    restarted = Rail(keys)
    rail.bind()
    token = (await _held())["fence"]["token"]
    resumed = await fence_producer.resume(restarted.provider, BUSINESS_REF, attempt=1, token=token)
    assert resumed["stage"] == "proven" and lost["n"] == 3
    assert (rail.sent(), restarted.sent()) == (sent, (0, 0))
    _held_money(await ledger.read(BUSINESS_REF, USER))


# --------------------------------------------------------------------------------
# What else the key can hold
# --------------------------------------------------------------------------------

async def test_a_late_insert_that_lands_before_the_fence_is_the_order_on_file_and_the_money_stays_held(
    rail, monkeypatch,
):
    """The old writer's delayed insert lands between the producer's claim and its create. The create
    is refused, the key holds this payment's own order or booking, and that is recorded: the
    reversal is refused for good, and the money stays held. No fence is made. The payment keeps what
    a real checkout or booking keeps, so every binding can be checked."""
    await _authorized_for(rail, KEPT)
    writer = await _uncertain_writer(rail)
    real_create = store.create

    async def old_insert_lands_first(container, doc):
        if container == CONTAINER and fence.is_fence(doc):
            assert await real_create(CONTAINER, _order())
        return await real_create(container, doc)

    monkeypatch.setattr(store, "create", old_insert_lands_first)
    sent = rail.sent()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result == {"stage": "purchase_on_file", "purchase": {"confirmationId": "cnf-1", "reference": "REF-LATE1"}}
    held = await _held()
    assert (held["state"], held["fence"]["stage"]) == ("recorded", "purchase_on_file")
    assert not fence.is_fence(await _key())
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_recorded"}
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert rail.sent() == sent
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=held["token"]) == {
        "stage": "refused", "reason": "order_recorded"}


async def test_another_purchase_at_the_key_is_a_conflict_that_keeps_the_money_held(rail):
    """A purchase naming another confirmation sits at the key. It is not this payment's order, so
    nothing is recorded as written; the producer stops, its claim keeps the reversal refused, and
    the purchase is left exactly as it was."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    assert await store.create(CONTAINER, _order(confirmation="cnf-other", reference="REF-OTHER"))
    before = await _key()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result == {"stage": "purchase_conflict", "purchase": {"confirmationId": "cnf-other", "reference": "REF-OTHER"}}
    held = await _held()
    assert (held["state"], held["fence"]["stage"]) == ("inserting", "purchase_conflict")
    assert await _key() == before
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=held["token"]) == {
        "stage": "refused", "reason": "finished", "finished": "purchase_conflict"}


#: Rows at the key that are not a genuine order or booking, each naming this payment's approval.
_NOT_A_PURCHASE = {
    "the approval alone": lambda: {"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1"},
    "no reference": lambda: {k: v for k, v in _order().items() if k != REFERENCE},
    "an empty reference": lambda: _order(reference=""),
    "a reference that is not text": lambda: {**_order(), REFERENCE: 1234},
    "nothing bought": lambda: {k: v for k, v in _order().items() if k != BOUGHT},
    "not confirmed": lambda: _order(status="held"),
    "no status": lambda: {k: v for k, v in _order().items() if k != "status"},
}


@pytest.mark.parametrize("case", list(_NOT_A_PURCHASE))
async def test_a_row_that_is_not_a_genuine_purchase_is_never_recorded_as_one(rail, case):
    """The 08:20Z review: a row naming only this payment's approval was recorded as its order. Only a
    genuine order or booking is a purchase — confirmed, naming its reference, the cart or trip it was
    bought for, and the approval. Anything less is an unrecognized occupant: no purchase is named,
    nothing is recorded as written, the row is left as it was, the money stays held, and nothing is
    sent."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    assert await store.create(CONTAINER, _NOT_A_PURCHASE[case]())
    before = await _key()
    sent = rail.sent()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result == {"stage": "occupant_unrecognized"}
    held = await _held()
    assert (held["state"], held["by"], held["fence"]["stage"]) == ("inserting", "fence", "occupant_unrecognized")
    assert "purchase" not in held["fence"] and await _key() == before
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert rail.sent() == sent
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=held["token"]) == {
        "stage": "refused", "reason": "finished", "finished": "occupant_unrecognized"}


@pytest.mark.parametrize("field", ["id", "userId"])
async def test_a_row_naming_another_key_or_owner_is_not_a_purchase_at_this_key(rail, monkeypatch, field):
    """What the store returns at the key must name exactly that key and owner: a row naming another
    is not taken for this payment's purchase, and nothing is recorded as written."""
    await _authorized(rail)
    assert await store.create(CONTAINER, _order())
    real_read = store.read

    async def misnamed(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and isinstance(row, dict) and not fence.is_fence(row):
            return {**row, field: "someone-else"}
        return row

    monkeypatch.setattr(store, "read", misnamed)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(store, "read", real_read)
    assert result == {"stage": "occupant_unrecognized"}
    assert (await _held())["state"] == "inserting"
    _held_money(await ledger.read(BUSINESS_REF, USER))


#: Genuine orders or bookings at the key that are not provably this payment's, each naming its approval.
_ANOTHER_PURCHASE = {
    "another approval": lambda: _order(confirmation="cnf-other", reference="REF-OTHER"),
    "paid on the simulated rail": lambda: _order(payment={**PAID, "provider": "simulated", "simulated": True}),
    "no payment named": lambda: {k: v for k, v in _order().items() if k != "payment"},
    "another payment record": lambda: _order(payment={**PAID, "references": {**PAID["references"],
                                                                              "ledger": "pay-another"}}),
    "another attempt": lambda: _order(payment={**PAID, "references": {**PAID["references"], "attempt": "2"}}),
}


@pytest.mark.parametrize("case", list(_ANOTHER_PURCHASE))
async def test_a_genuine_purchase_that_is_not_exactly_this_payments_is_a_conflict(rail, case):
    """A genuine order or booking at the key that is not provably this payment's — another approval,
    paid on another rail, naming no payment, or another payment record or attempt — is a conflict:
    nothing is recorded as written, and the row and the money stay as they were."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    row = _ANOTHER_PURCHASE[case]()
    assert await store.create(CONTAINER, row)
    before = await _key()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result == {"stage": "purchase_conflict",
                      "purchase": {"confirmationId": row["confirmationId"], "reference": row[REFERENCE]}}
    held = await _held()
    assert (held["state"], held["fence"]["stage"]) == ("inserting", "purchase_conflict")
    assert await _key() == before
    _held_money(await ledger.read(BUSINESS_REF, USER))


#: Rows naming exactly this payment's approval, reference and cart or trip whose payment does not bind them to
#: this payment record and attempt — each with the bindings it lacks or contradicts, as kept on the claim.
_UNBOUND = {
    "a payment naming only that it is not simulated": (
        lambda row: row.update(payment={"simulated": False}),
        {"missing": ["rail", "payment record", "attempt", "payment state"], "differs": []}),
    "no payment record named": (
        lambda row: row["payment"]["references"].pop("ledger"), {"missing": ["payment record"], "differs": []}),
    "no attempt named": (
        lambda row: row["payment"]["references"].pop("attempt"), {"missing": ["attempt"], "differs": []}),
    "no rail named": (lambda row: row["payment"].pop("provider"), {"missing": ["rail"], "differs": []}),
    "not said whether simulated": (
        lambda row: row["payment"].pop("simulated"), {"missing": ["simulated"], "differs": []}),
    "references that are not a mapping": (
        lambda row: row["payment"].update(references="pay-ledger-1"),
        {"missing": ["payment record", "attempt"], "differs": []}),
    "no payment named": (
        lambda row: row.pop("payment"),
        {"missing": ["rail", "payment record", "attempt", "payment state", "simulated"], "differs": []}),
    "described as not authorized": (
        lambda row: row["payment"].update(status="unknown", exposure="UNKNOWN"),
        {"missing": [], "differs": ["payment state"]}),
    "another rail named": (
        lambda row: row["payment"].update(provider="unrelated-processor"), {"missing": [], "differs": ["rail"]}),
    "another payment record named": (
        lambda row: row["payment"]["references"].update(ledger="pay-another"),
        {"missing": [], "differs": ["payment record"]}),
    "another attempt named": (
        lambda row: row["payment"]["references"].update(attempt="2"), {"missing": [], "differs": ["attempt"]}),
    "the attempt not as text": (
        lambda row: row["payment"]["references"].update(attempt=1), {"missing": [], "differs": ["attempt"]}),
    "a simulated payment": (
        lambda row: row["payment"].update(simulated=True), {"missing": [], "differs": ["simulated"]}),
}


@pytest.mark.parametrize("case", list(_UNBOUND))
async def test_a_purchase_whose_payment_does_not_bind_it_to_this_record_and_attempt_is_never_recorded(rail, case):
    """The 09:23Z review: a row naming exactly this payment's approval, reference and cart or trip, but
    whose payment said only that it was not simulated, was recorded as this payment's purchase — an absent
    payment record or attempt was read as a match. Every binding must now be present on both sides and
    equal. A row whose payment names no rail, record or attempt, or another, or that it does not describe
    as authorized, is a conflict: nothing is recorded as written, the bindings it lacked or contradicted
    are kept on the claim, the row and the money stay as they were, and nothing is sent."""
    await _authorized_for(rail, KEPT)
    writer = await _uncertain_writer(rail)
    change, binding = _UNBOUND[case]
    row = _order()
    change(row)
    assert await store.create(CONTAINER, row)
    before = await _key()
    sent = rail.sent()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result == {"stage": "purchase_conflict", "purchase": {"confirmationId": "cnf-1", "reference": "REF-LATE1"}}
    held = await _held()
    assert (held["state"], held["fence"]["stage"], held["fence"]["binding"]) == (
        "inserting", "purchase_conflict", binding)
    assert await _key() == before and rail.sent() == sent
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    _held_money(await ledger.read(BUSINESS_REF, USER))


async def test_a_record_that_kept_no_reference_or_cart_or_trip_proves_no_purchase_its_own(rail):
    """The binding has two sides. A payment record that kept no reference or cart or trip for its attempt —
    which no checkout or booking here writes — cannot bind even a complete row at the key to itself: absence
    on the record's side is no wildcard either. A conflict, with the money held."""
    await _authorized(rail)
    kept = (await ledger.read(BUSINESS_REF, USER))["recovery"]
    assert REFERENCE not in kept and BOUGHT not in kept
    assert await store.create(CONTAINER, _order())
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    assert result["stage"] == "purchase_conflict"
    held = await _held()
    assert (held["state"], held["fence"]["binding"]) == (
        "inserting", {"missing": ["reference", "cart or trip"], "differs": []})
    _held_money(await ledger.read(BUSINESS_REF, USER))


@pytest.mark.parametrize("case", ["exactly this purchase", "another reference", "another cart or trip"])
async def test_this_payments_own_purchase_is_on_file_only_with_the_reference_and_purchase_its_record_kept(
    rail, case,
):
    """A real checkout or booking keeps, with the payment, the record it writes from: the reference and
    the cart or trip. A row at the key is this payment's only when it names both as kept; otherwise it is
    another purchase, and nothing is recorded as written. Either way the money stays held."""
    await _authorized_for(rail, {"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1",
                                 REFERENCE: "REF-MINE", BOUGHT: "bought-mine"})
    row = {
        "exactly this purchase": _order(reference="REF-MINE", **{BOUGHT: "bought-mine"}),
        "another reference": _order(reference="REF-ELSE", **{BOUGHT: "bought-mine"}),
        "another cart or trip": _order(reference="REF-MINE", **{BOUGHT: "bought-else"}),
    }[case]
    assert await store.create(CONTAINER, row)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    on_file = case == "exactly this purchase"
    assert result == {"stage": "purchase_on_file" if on_file else "purchase_conflict",
                      "purchase": {"confirmationId": "cnf-1", "reference": row[REFERENCE]}}
    assert (await _held())["state"] == ("recorded" if on_file else "inserting")
    _held_money(await ledger.read(BUSINESS_REF, USER))


@pytest.mark.parametrize("case", ["another attempt", "another token", "a malformed fence", "another owner named",
                                  "a fence that may expire"])
async def test_a_fence_that_is_not_this_producers_own_is_never_its_proof(rail, case):
    """Any fence at the key but this producer's own — for another attempt or claim, malformed, naming
    another owner, or able to expire — is not its proof. It stops; the fence stays exactly as it was,
    and the money stays held."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    planted = {
        "another attempt": _fence(attempt=2, token="tok-2"),
        "another token": _fence(token="tok-someone-else"),
        "a malformed fence": {**_fence(token="tok-x"), fence.FENCE: {"container": CONTAINER}},
        "another owner named": {**_fence(token="tok-x"), fence.FENCE: {**_fence(token="tok-x")[fence.FENCE],
                                                                        "owner": "user-2"}},
        "a fence that may expire": {**_fence(token="tok-x"), "ttl": 3600},
    }[case]
    assert await store.create(CONTAINER, planted)
    before = await _key()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result["stage"] == "fence_mismatch"
    assert result["found"] == (fence.provenance(before) or "malformed")
    assert await _key() == before
    held = await _held()
    assert (held["state"], held["fence"]["stage"]) == ("inserting", "fence_mismatch")
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    _held_money(await ledger.read(BUSINESS_REF, USER))


async def test_a_fence_in_another_owners_partition_is_not_this_key(rail):
    """The same id in another owner's partition is another item: the producer's own key is still
    empty, and its fence is made and proven there."""
    await _authorized(rail)
    assert await store.create(CONTAINER, _fence(token="tok-other", owner="user-2"))
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    assert result["stage"] == "proven" and fence.provenance(await _key())["owner"] == USER


async def test_a_fence_created_then_gone_before_its_readback_is_never_proof(rail, monkeypatch):
    """The create answered that it landed, and the read finds nothing: something removed it. That is
    recorded as such, and finished — the producer does not make another in its place."""
    await _authorized(rail)
    real_read = store.read

    async def removed_before_the_read(container, item_id, user_id=None):
        if container == CONTAINER and item_id == BUSINESS_REF:
            await store.delete(CONTAINER, BUSINESS_REF, USER)
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", removed_before_the_read)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(store, "read", real_read)
    assert result == {"stage": "fence_vanished"}
    assert (await _held())["fence"]["stage"] == "fence_vanished"
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=(await _held())["token"]) == {
        "stage": "refused", "reason": "finished", "finished": "fence_vanished"}


# --------------------------------------------------------------------------------
# The claim it acts under, bound exactly
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["held, not named", "named wrongly", "named, none held", "the producer's own",
                                  "recorded", "another attempt"])
async def test_the_producer_takes_only_the_claim_it_is_told_to_and_nothing_else(rail, case):
    """A writer's claim is taken over only when the caller names its token; a claim another call of
    the producer holds is resumed, never taken; a recorded one means the order is on file; and only
    the record's current attempt is acted on. Each refusal writes nothing and creates nothing."""
    await _authorized(rail)
    take_over, attempt = "", 1
    if case == "held, not named":
        await _uncertain_writer(rail)
    elif case == "named wrongly":
        await _uncertain_writer(rail)
        take_over = "not-the-writers-token"
    elif case == "named, none held":
        take_over = "a-token-from-an-earlier-look"
    elif case == "the producer's own":
        assert (await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1))["stage"] == "proven"
    elif case == "recorded":
        claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
        await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="recorded")
    else:
        attempt = 2
    before = await ledger.read(BUSINESS_REF, USER)
    key_before = await _key()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=attempt, take_over=take_over)
    assert result["stage"] == "refused"
    assert result["reason"] == {
        "held, not named": "claim_held", "named wrongly": "claim_changed", "named, none held": "claim_changed",
        "the producer's own": "fence_in_progress", "recorded": "order_recorded", "another attempt": "attempt_changed",
    }[case]
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    assert await _key() == key_before


async def test_a_claim_taken_over_between_the_producers_read_and_its_write_is_not_taken(rail, monkeypatch):
    """The writer's claim the caller named is taken over by a recovery after the producer read it and
    before its conditional write: that write loses, the producer reads again, and the claim it was
    told to take is no longer there. It refuses; no fence is made."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    real_transition = ledger.transition
    raced: dict = {}

    async def recovery_first(doc, **changes):
        if not raced and (changes.get("finalization") or {}).get("by") == "fence":
            raced["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
        return await real_transition(doc, **changes)

    monkeypatch.setattr(ledger, "transition", recovery_first)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert raced["claim"]["state"] == "claimed"
    assert result == {"stage": "refused", "reason": "claim_changed"}
    assert await _key() is None and (await _held())["by"] == "recovery"


async def test_a_claim_taken_from_the_producer_after_its_fence_records_nothing(rail, monkeypatch):
    """A recovery takes the producer's claim over after the fence is made and before its stage is
    recorded. The producer no longer holds the claim, so nothing is recorded under it and no proof
    is kept; the fence stays, the recovery's insert is refused by it, and the money stays held."""
    await _authorized(rail)
    real_read = store.read
    taken: dict = {}

    async def taken_after_the_readback(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and item_id == BUSINESS_REF and not taken:
            taken["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
        return row

    monkeypatch.setattr(store, "read", taken_after_the_readback)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(store, "read", real_read)
    assert result == {"stage": "refused", "reason": "claim_changed", "found": "proven"}
    held = await _held()
    assert (held["by"], held["token"], "fence" in held) == ("recovery", taken["claim"]["token"], False)
    assert fence.is_fence(await _key())
    assert await store.create(CONTAINER, _order()) is False
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1,
                                       token=held["tookOver"]["token"]) == {"stage": "refused", "reason": "claim_changed"}
    _held_money(await ledger.read(BUSINESS_REF, USER))


# --------------------------------------------------------------------------------
# Authority, read again after every await
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("when", ["before the key is read", "after the key is read"])
async def test_a_proven_fence_is_not_vouched_for_once_a_recovery_took_the_claim_during_its_recheck(
    rail, monkeypatch, when,
):
    """The 08:20Z review: while a continuation at ``proven`` reads the key, a recovery legitimately
    takes the producer's claim over. The fence still stands, but the claim is no longer the producer's:
    the continuation is refused, never reported proven with its old token. The recovery's claim is left
    exactly as it took it — nothing is written after it — and nothing is sent or read from the vault."""
    await _authorized(rail)
    first = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    assert first["stage"] == "proven"
    fenced = await _key()
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    real_read = store.read
    taken: dict = {}

    async def taken_during_the_read(container, item_id, user_id=None):
        if container != CONTAINER or item_id != BUSINESS_REF or taken:
            return await real_read(container, item_id, user_id)
        if when == "before the key is read":
            taken["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
        row = await real_read(container, item_id, user_id)
        if when == "after the key is read":
            taken["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
        taken["record"] = await ledger.read(BUSINESS_REF, USER)
        return row

    monkeypatch.setattr(store, "read", taken_during_the_read)
    result = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"])
    monkeypatch.setattr(store, "read", real_read)
    assert taken["claim"]["state"] == "claimed"
    assert result == {"stage": "refused", "reason": "claim_changed", "found": "proven"}
    now = await ledger.read(BUSINESS_REF, USER)
    assert now["_etag"] == taken["record"]["_etag"], "nothing is written after the takeover"
    held = now["finalization"]
    assert (held["by"], held["token"], held["state"], held["tookOver"]["token"]) == (
        "recovery", taken["claim"]["token"], "inserting", first["token"])
    assert await _key() == fenced
    assert rail.sent() == sent and credentials == []
    _held_money(now)


async def test_a_stage_write_that_loses_to_a_takeover_is_decided_again_and_records_nothing(rail, monkeypatch):
    """The producer read its claim and is about to record its proof, conditional on that version; a
    recovery takes the claim over in between. The conditional write loses, the record is read again,
    and the claim is no longer the producer's: nothing is recorded, and the fence stays."""
    await _authorized(rail)
    real_transition = ledger.transition
    raced: dict = {}

    async def takeover_first(doc, **changes):
        staged = (changes.get("finalization") or {}).get("fence") or {}
        if not raced and staged.get("stage") == "proven":
            raced["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
        return await real_transition(doc, **changes)

    monkeypatch.setattr(ledger, "transition", takeover_first)
    sent = rail.sent()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(ledger, "transition", real_transition)
    assert raced["claim"]["state"] == "claimed"
    assert result == {"stage": "refused", "reason": "claim_changed", "found": "proven"}
    held = await _held()
    assert (held["by"], held["token"], "fence" in held) == ("recovery", raced["claim"]["token"], False)
    assert fence.is_fence(await _key()) and rail.sent() == sent


async def test_a_stage_write_that_loses_to_an_unrelated_write_is_recorded_on_the_next_round(rail, monkeypatch):
    """Another write to the payment record, not to its claim, lands between the producer's read and its
    conditional write. The write loses, the record is read again, the claim is still the producer's, and
    the stage is recorded on that version — the other write kept."""
    await _authorized(rail)
    real_transition = ledger.transition
    raced: dict = {}

    async def unrelated_first(doc, **changes):
        staged = (changes.get("finalization") or {}).get("fence") or {}
        if not raced and staged.get("stage") == "proven":
            raced["write"] = await real_transition(await ledger.read(BUSINESS_REF, USER), observedBy="a-reader")
        return await real_transition(doc, **changes)

    monkeypatch.setattr(ledger, "transition", unrelated_first)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(ledger, "transition", real_transition)
    assert raced and result["stage"] == "proven"
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["observedBy"], record["finalization"]["fence"]["stage"]) == ("a-reader", "proven")


async def test_a_proven_stage_another_continuation_already_moved_on_is_never_written_over(rail, monkeypatch):
    """Two continuations under the same token: while one reads the key, the other finds the fence gone and
    records it vanished. The first, holding an older read of the fence, neither reports it proven nor writes
    over the finished stage."""
    await _authorized(rail)
    first = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    real_read = store.read
    other: dict = {}

    async def the_other_finishes_first(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and item_id == BUSINESS_REF and not other:
            other["started"] = True
            assert await store.delete(CONTAINER, BUSINESS_REF, USER)
            other["result"] = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1,
                                                          token=first["token"])
        return row

    monkeypatch.setattr(store, "read", the_other_finishes_first)
    result = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"])
    monkeypatch.setattr(store, "read", real_read)
    assert other["result"] == {"stage": "fence_vanished"}
    assert result == {"stage": "refused", "reason": "stage_changed", "current": "fence_vanished", "found": "proven"}
    assert (await _held())["fence"]["stage"] == "fence_vanished"


async def test_two_continuations_of_one_creation_record_its_proof_once(rail, monkeypatch):
    """A create whose reply was lost leaves the stage at ``creating``; two continuations under the
    same token then run at once. One records the fence proven; the other, finding the stage already
    moved on, writes nothing over it. A later continuation reports it proven."""
    await _authorized(rail)
    real_create = store.create
    lost = {"n": 0}

    async def lost_once(container, doc):
        if container == CONTAINER and fence.is_fence(doc) and not lost["n"]:
            lost["n"] = 1
            raise TimeoutError("offline: no answer, and nothing was written")
        return await real_create(container, doc)

    monkeypatch.setattr(store, "create", lost_once)
    first = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    assert (first["stage"], first["reason"]) == ("uncertain", "key_absent")
    real_read = store.read
    other: dict = {}

    async def the_other_continues_first(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and item_id == BUSINESS_REF and not other:
            other["started"] = True
            other["result"] = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1,
                                                          token=first["token"])
        return row

    monkeypatch.setattr(store, "read", the_other_continues_first)
    result = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"])
    monkeypatch.setattr(store, "read", real_read)
    assert other["result"]["stage"] == "proven"
    assert result == {"stage": "refused", "reason": "stage_changed", "current": "proven", "found": "proven"}
    staged = (await _held())["fence"]
    assert (staged["stage"], staged["proof"]) == ("proven", other["result"]["proof"])
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"]) == {
        "stage": "proven", "token": first["token"], "proof": other["result"]["proof"]}


async def test_an_unknown_outcome_hands_back_no_token_for_a_claim_taken_meanwhile(rail, monkeypatch):
    """The key cannot be read, and while it was being read a recovery took the producer's claim. What is
    at the key is still unknown, but the token is no longer the producer's to resume under: refused, not
    uncertain."""
    await _authorized(rail)
    real_read = store.read
    taken: dict = {}

    async def unreadable_while_taken(container, item_id, user_id=None):
        if container == CONTAINER and item_id == BUSINESS_REF:
            if not taken:
                taken["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
            raise TimeoutError("offline: the key could not be read")
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", unreadable_while_taken)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(store, "read", real_read)
    assert taken["claim"]["state"] == "claimed"
    assert result == {"stage": "refused", "reason": "claim_changed", "found": "key_unreadable"}
    assert (await _held())["by"] == "recovery"


async def test_a_record_moved_to_another_attempt_while_the_key_was_read_records_nothing(rail, monkeypatch):
    """Defensive: after the key's read, the payment record is at another attempt — written outside the
    claim protocol, which a held claim otherwise excludes. The producer records only for the attempt it
    claimed: nothing is recorded."""
    await _authorized(rail)
    real_read = store.read
    moved: dict = {}

    async def moved_during_the_read(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and item_id == BUSINESS_REF and not moved:
            moved["record"] = await ledger.transition(await ledger.read(BUSINESS_REF, USER), attempt=2)
        return row

    monkeypatch.setattr(store, "read", moved_during_the_read)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(store, "read", real_read)
    assert result == {"stage": "refused", "reason": "attempt_changed", "attempt": 2, "found": "proven"}
    assert (await _held())["fence"]["stage"] == "creating"


# --------------------------------------------------------------------------------
# A store that does not answer
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("landed", [True, False], ids=["landed", "not-landed"])
async def test_a_claim_write_that_does_not_answer_creates_nothing_and_is_resumed_only_if_it_landed(
    rail, monkeypatch, landed,
):
    """The claim's conditional write does not answer. No fence is created on an unknown claim: the
    call is uncertain and returns the token it tried. If the write landed, resuming under that
    token carries on; if it did not, that token holds nothing and is refused."""
    await _authorized(rail)
    real_transition = ledger.transition

    async def unanswered(doc, **changes):
        if (changes.get("finalization") or {}).get("by") == "fence":
            if landed:
                await real_transition(doc, **changes)
            raise TimeoutError("offline: the claim's write did not answer")
        return await real_transition(doc, **changes)

    monkeypatch.setattr(ledger, "transition", unanswered)
    first = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(ledger, "transition", real_transition)
    assert (first["stage"], first["reason"]) == ("uncertain", "claim_unrecorded") and await _key() is None
    resumed = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"])
    assert resumed["stage"] == ("proven" if landed else "refused")
    if not landed:
        assert resumed["reason"] == "claim_changed" and await _key() is None


@pytest.mark.parametrize("failure", ["create lost, key unreadable", "created, readback unreadable",
                                     "stage write unanswered", "record unreadable at the end"])
async def test_an_unknown_read_or_write_leaves_the_stage_to_be_found_again(rail, monkeypatch, failure):
    """Each of these leaves the outcome unknown. The call is uncertain, nothing is proven on it, and
    a later resume under the same token decides from what the store says then."""
    await _authorized(rail)
    real_create, real_read, real_transition = store.create, store.read, ledger.transition
    faults = {"on": True, "fenced": False}

    async def create(container, doc):
        if not fence.is_fence(doc):
            return await real_create(container, doc)
        if faults["on"] and failure == "create lost, key unreadable":
            raise TimeoutError("offline: the create did not answer, and nothing was written")
        created = await real_create(container, doc)
        faults["fenced"] = True
        return created

    async def read(container, item_id, user_id=None):
        if faults["on"]:
            if container == CONTAINER and failure in ("create lost, key unreadable", "created, readback unreadable"):
                raise TimeoutError("offline: the key could not be read")
            if container == ledger.CONTAINER and failure == "record unreadable at the end" and faults["fenced"]:
                raise TimeoutError("offline: the payment record could not be read")
        return await real_read(container, item_id, user_id)

    async def transition(doc, **changes):
        staged = (changes.get("finalization") or {}).get("fence") or {}
        if faults["on"] and failure == "stage write unanswered" and staged.get("stage") == "proven":
            raise TimeoutError("offline: the stage's write did not answer, and nothing was written")
        return await real_transition(doc, **changes)

    monkeypatch.setattr(store, "create", create)
    monkeypatch.setattr(store, "read", read)
    monkeypatch.setattr(ledger, "transition", transition)
    first = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    assert first["stage"] == "uncertain"
    assert first["reason"] == {
        "create lost, key unreadable": "key_unreadable", "created, readback unreadable": "key_unreadable",
        "stage write unanswered": "record_unrecorded", "record unreadable at the end": "record_unreadable",
    }[failure]
    faults["on"] = False
    assert "proof" not in (await _held())["fence"]
    resumed = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=first["token"])
    assert resumed["stage"] == "proven"
    assert fence.provenance(await _key())["token"] == first["token"]


async def test_a_proven_fence_is_checked_again_and_one_that_no_longer_stands_is_recorded(rail):
    """Resuming at ``proven`` reads the fence back and checks its proof again: unchanged, it is
    still proven and nothing is written; deleted, it is recorded as vanished, and never proven
    again."""
    await _authorized(rail)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    before = await ledger.read(BUSINESS_REF, USER)
    again = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=result["token"])
    assert again == {"stage": "proven", "token": result["token"], "proof": result["proof"]}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    assert await store.delete(CONTAINER, BUSINESS_REF, USER)
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=result["token"]) == {
        "stage": "fence_vanished"}


# --------------------------------------------------------------------------------
# Offline only, and no release
# --------------------------------------------------------------------------------

async def test_the_producer_refuses_a_durable_store_and_any_rail_but_the_visa_rail(rail, monkeypatch):
    """Offline only: against a store that says it is durable — Cosmos DB — it refuses before reading
    anything. And it acts only through the Visa rail."""
    await _authorized(rail)
    before = await ledger.read(BUSINESS_REF, USER)

    class Durable:
        durable = True

    real_backend = store.backend
    monkeypatch.setattr(store, "backend", lambda: Durable())
    assert await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1) == {
        "stage": "refused", "reason": "offline_only"}
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token="any") == {
        "stage": "refused", "reason": "offline_only"}
    monkeypatch.setattr(store, "backend", real_backend)
    assert await fence_producer.start(provider.SimulatedProvider(), BUSINESS_REF, attempt=1) == {
        "stage": "refused", "reason": "rail_not_visa"}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"] and await _key() is None


async def test_the_producers_proof_is_one_the_verifier_accepts_and_its_release_lifts_no_legacy_refusal(
    rail, monkeypatch,
):
    """With the release gate opened for this test only: the proof the producer derived for a fresh
    claim is accepted, and the claim is given back on it — and that release still does not lift the
    refusal for a purchase from before writers claimed, with nothing sent."""
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    await _authorized(rail)
    fresh = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    released = await rail.provider.finish_finalization(BUSINESS_REF, fresh["token"], outcome="absent",
                                                       proof=fresh["proof"])
    assert released == {"state": "released"}
    await store.upsert("payments", _without_stamp(await ledger.read(BUSINESS_REF, USER)))
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {
        "reversed": False, "reason": "legacy_writer_unfenced", "unfenced": "current_attempt"}
    assert rail.sent() == sent and credentials == []


# --------------------------------------------------------------------------------
# Giving the claim back on the producer's own proof (docs/13 (not published) step 4)
# --------------------------------------------------------------------------------

def _open_gate(monkeypatch) -> None:
    """The release gate opened for this test only: production's ``RELEASE_PROOFS`` stays empty."""
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))


def _credential_reads(rail, monkeypatch) -> list[str]:
    """Every read of the organization's Visa credentials or of the processor's, from here on."""
    reads: list[str] = []
    real_bundle, real_processor = rail.provider.bundle, rail.provider._processor_credentials

    async def bundle():
        reads.append("visa credentials")
        return await real_bundle()

    async def processor_credentials():
        reads.append("processor credentials")
        return await real_processor()

    monkeypatch.setattr(rail.provider, "bundle", bundle)
    monkeypatch.setattr(rail.provider, "_processor_credentials", processor_credentials)
    return reads


async def _proven(rail, taken_over: str = "uncertain") -> tuple[dict, str]:
    """A payment authorized, and the producer's claim at ``proven``: taken over from a writer's claim
    left ``uncertain`` by an ambiguous insert, as the checkout leaves it — the ordinary case — or from
    one still ``inserting``, or fresh (``""``). The producer's result, and the token it took over."""
    await _authorized(rail)
    writer = ""
    if taken_over == "uncertain":
        writer = await _uncertain_writer(rail)
    elif taken_over == "inserting":
        writer = (await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout"))["token"]
    made = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert made["stage"] == "proven"
    return made, writer


async def _give_back(rail, made: dict, *, token: str = "", **changes) -> dict:
    """The producer's claim given back by its holder, for attempt 1, on the producer's own proof —
    unless the test changes one of them."""
    ending = {"outcome": "absent", "attempt": 1, "proof": made["proof"], **changes}
    return await rail.provider.finish_finalization(BUSINESS_REF, token or made["token"], **ending)


def _bare(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith("_")}


async def _replace_key(row: dict) -> dict:
    """``row`` at the key in place of the producer's fence, as stored. Test-only: nothing in either
    application deletes a fence."""
    assert await store.delete(CONTAINER, BUSINESS_REF, USER)
    assert await store.create(CONTAINER, row)
    return await _key()


@pytest.mark.parametrize("taken_over", ["uncertain", "inserting", ""],
                         ids=["took-over-uncertain", "took-over-inserting", "fresh"])
async def test_a_claim_is_given_back_on_its_own_fences_exact_proof_whether_or_not_it_took_another_over(
    rail, monkeypatch, taken_over,
):
    """docs/13 (not published) step 4, with the gate opened for this test only. The producer's claim — taken over from a
    writer left uncertain by an ambiguous insert, the ordinary case, or from one still inserting, or
    fresh — is given back on the proof the producer derived, borne out now by the fence read at the key.
    The fence stops the writer taken over as it stops any other. The release keeps everything the claim
    held — the takeover's record, the producer's stage — and stores the proof. It is a local record, not
    money: the authorization stays authorized and held with no step added, the fence exactly as it was,
    and nothing is read from the vault or sent. The writer taken over can neither land its insert nor end
    the claim, even with the proof, and the producer neither resumes nor starts again."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail, taken_over)
    before = await ledger.read(BUSINESS_REF, USER)
    fenced = await _key()
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    assert await _give_back(rail, made) == {"state": "released"}
    record = await ledger.read(BUSINESS_REF, USER)
    held = record["finalization"]
    assert {k: v for k, v in held.items() if k not in ("endedAt", "releaseProof")} == {
        **before["finalization"], "state": "released"}
    assert (held["token"], held["by"], held["releaseProof"]) == (made["token"], "fence", made["proof"])
    assert ("tookOver" in held) is bool(writer)
    if writer:
        assert (held["tookOver"]["token"], held["tookOver"]["state"]) == (writer, taken_over)
    assert (record["steps"], record["attempt"]) == (before["steps"], before["attempt"])
    _held_money(record)
    assert await _key() == fenced
    assert await store.create(CONTAINER, _order()) is False, "the late insert still cannot land"
    if writer:
        for ending in ({"outcome": "uncertain"}, {"outcome": "absent", "proof": made["proof"]}):
            assert await rail.provider.finish_finalization(BUSINESS_REF, writer, **ending) == {"state": "superseded"}
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=1, token=made["token"]) == {
        "stage": "refused", "reason": "claim_changed"}
    assert await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1) == {
        "stage": "refused", "reason": "fence_in_progress"}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == record["_etag"]
    assert await _key() == fenced
    assert reads == [] and rail.sent() == sent


async def test_with_the_gate_as_production_has_it_the_exact_proof_gives_nothing_back(rail, monkeypatch):
    """Production's gate is empty, and with it even the producer's exact proof gives nothing back: the
    claim ends uncertain — the takeover's record and the producer's stage kept, no proof stored — and is
    not given back afterwards, not even once the gate is opened. The money stays held; nothing is read
    from the vault or sent."""
    assert provider.RELEASE_PROOFS == frozenset()
    made, writer = await _proven(rail)
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    assert await _give_back(rail, made) == {"state": "uncertain", "reason": "release_unproven"}
    held = await _held()
    assert (held["state"], held["absentKept"], held["fence"]["stage"], held["tookOver"]["token"]) == (
        "uncertain", "release_unproven", "proven", writer)
    assert "releaseProof" not in held
    _open_gate(monkeypatch)
    assert await _give_back(rail, made) == {"state": "superseded"}
    assert (await _held())["state"] == "uncertain"
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert reads == [] and rail.sent() == sent


#: An ``absent`` the fence at the key does not bear out: how the proof, or the key, differs.
_UNPROVEN = [
    "no proof", "no proof, years later", "the kind alone", "another kind", "naming another container",
    "naming another key", "naming another owner", "naming another attempt", "naming the token taken over",
    "naming another version", "the fence gone", "the fence rewritten since", "a fence that may expire",
    "a fence under another token", "a fence for another attempt", "a fence naming another owner",
    "a malformed fence", "an order in the fence's place",
]


@pytest.mark.parametrize("case", _UNPROVEN)
async def test_an_absent_the_fence_at_the_key_does_not_bear_out_gives_nothing_back(rail, monkeypatch, case):
    """With the gate opened, an ``absent`` from the claim's own holder is still not enough without its
    proof: none, however long after; a dict of the right kind alone, or of another kind; one naming any
    container, key, owner, attempt, token or version but the fence's; or the producer's exact proof with
    the fence not there as it says — gone, rewritten, able to expire, someone else's, malformed, or an
    order in its place. Each is recorded as uncertain, the takeover's record and the producer's stage
    kept and no proof stored. The key stays as the test left it, the money held, and nothing is read from
    the vault or sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    fenced = await _key()
    proof = copy.deepcopy(made["proof"])
    if case.startswith("no proof"):
        proof = None
        if case == "no proof, years later":
            rail.offset = 10 * 365 * 86400.0
    elif case == "the kind alone":
        proof = {"kind": fence.PROOF_KIND}
    elif case == "another kind":
        proof["kind"] = "fenced_key_unregistered"
    elif case.startswith("naming "):
        field, value = {
            "naming another container": ("container", ledger.CONTAINER),
            "naming another key": ("id", "another-purchase"),
            "naming another owner": ("owner", "user-2"),
            "naming another attempt": ("attempt", 2),
            "naming the token taken over": ("token", writer),
            "naming another version": ("etag", '"not-the-fences-version"'),
        }[case]
        proof[field] = value
    elif case == "the fence gone":
        assert await store.delete(CONTAINER, BUSINESS_REF, USER)
    elif case == "the fence rewritten since":
        await store.upsert(CONTAINER, _bare(fenced))
        assert (await _key())["_etag"] != fenced["_etag"]
    elif case == "a fence that may expire":
        await store.upsert(CONTAINER, {**_bare(fenced), "ttl": 3600})
        proof["etag"] = (await _key())["_etag"]
    else:
        mine = _fence(token=made["token"])
        row = {
            "a fence under another token": _fence(token="tok-someone-else"),
            "a fence for another attempt": _fence(attempt=2, token=made["token"]),
            "a fence naming another owner": {**mine, fence.FENCE: {**mine[fence.FENCE], "owner": "user-2"}},
            "a malformed fence": {**mine, fence.FENCE: {"container": CONTAINER}},
            "an order in the fence's place": _order(),
        }[case]
        proof["etag"] = (await _replace_key(row))["_etag"]
    key_before = await _key()
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    assert await _give_back(rail, made, proof=proof) == {"state": "uncertain", "reason": "release_unproven"}
    held = await _held()
    assert (held["state"], held["absentKept"], held["token"], held["fence"]["stage"], held["tookOver"]["token"]) == (
        "uncertain", "release_unproven", made["token"], "proven", writer)
    assert "releaseProof" not in held
    assert await _key() == key_before
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert reads == [] and rail.sent() == sent


async def test_a_fence_that_cannot_be_read_decides_nothing_and_the_claim_is_given_back_once_it_is_read(
    rail, monkeypatch,
):
    """The fence is read to bear the proof out, and the store does not answer: nothing is decided, so
    nothing is written — the claim stays the producer's, inserting, at its stage — and ``unchanged`` is
    returned, never released. Read later, the same proof gives the claim back."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    before = await ledger.read(BUSINESS_REF, USER)
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    real_read = store.read

    async def unreadable(container, item_id, user_id=None):
        if container == CONTAINER:
            raise RuntimeError("offline: the store cannot be read")
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", unreadable)
    assert await _give_back(rail, made) == {"state": "unchanged", "reason": "fence_unreadable"}
    monkeypatch.setattr(store, "read", real_read)
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    assert await _give_back(rail, made) == {"state": "released"}
    held = await _held()
    assert (held["releaseProof"], held["tookOver"]["token"]) == (made["proof"], writer)
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert reads == [] and rail.sent() == sent


@pytest.mark.parametrize("case", ["another customer", "another token", "the token taken over", "another attempt"])
async def test_only_the_claims_holder_for_its_attempt_can_give_it_back(rail, monkeypatch, case):
    """The exact proof is of no use to anyone but the claim's holder, for the attempt the claim is for:
    another customer finds no record, another token — the writer's taken over among them — is
    superseded, and another attempt is refused. Nothing is written; the claim stays the producer's."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    before = await ledger.read(BUSINESS_REF, USER)
    if case == "another customer":
        rail.bind(user="user-2")
        result = await _give_back(rail, made)
        rail.bind()
    else:
        result = await _give_back(rail, made, **{
            "another token": {"token": "tok-not-the-claims"},
            "the token taken over": {"token": writer},
            "another attempt": {"attempt": 2},
        }[case])
    assert result == {
        "another customer": {"state": "refused", "reason": "not_found"},
        "another token": {"state": "superseded"},
        "the token taken over": {"state": "superseded"},
        "another attempt": {"state": "attempt_changed", "attempt": 1},
    }[case]
    now = await ledger.read(BUSINESS_REF, USER)
    assert now["_etag"] == before["_etag"] and now["finalization"]["state"] == "inserting"


@pytest.mark.parametrize("case", ["the record no longer authorized", "a reversal under way"])
async def test_a_claim_is_not_given_back_for_a_record_that_could_not_be_released(rail, monkeypatch, case):
    """The exact proof, its fence standing — but the record is no longer authorized, or a reversal step is
    under way: the claim is not given back. It ends uncertain, saying why, and nothing is sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    doc = await ledger.read(BUSINESS_REF, USER)
    if case == "the record no longer authorized":
        await ledger.transition(doc, state=ledger.UNKNOWN)
    else:
        await ledger.transition(doc, steps=[*doc["steps"], {"op": "reverse", "state": "dispatching"}])
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    reason = {"the record no longer authorized": "not_authorized", "a reversal under way": "reversal_unresolved"}[case]
    assert await _give_back(rail, made) == {"state": "uncertain", "reason": reason}
    held = await _held()
    assert (held["state"], held["absentKept"], "releaseProof" in held) == ("uncertain", reason, False)
    assert reads == [] and rail.sent() == sent


@pytest.mark.parametrize("change", ["a recovery takes the claim over", "the record moves to another attempt",
                                    "the record moves to another attempt, the caller naming none",
                                    "the record leaves authorized"])
async def test_a_claim_or_record_that_changes_while_the_fence_is_read_is_decided_again(rail, monkeypatch, change):
    """While the fence is read to bear the proof out, a recovery takes the claim over, or the record moves
    to another attempt or leaves authorized. The release was to be written conditional on the version read
    before, so it is not written; the record is read again and decided afresh: the recovery's claim is left
    exactly as it took it; another attempt is refused with nothing written when the caller names its own,
    and when it names none the claim, made for the earlier attempt, ends uncertain; and a record no longer
    authorized ends the claim uncertain. Nothing is given back, read from the vault or sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    real_read = store.read
    changed: dict = {}

    async def changed_during_the_read(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and not changed:
            changed["read"] = True
            if change == "a recovery takes the claim over":
                changed["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
            else:
                moved = {"attempt": 2} if "another attempt" in change else {"state": ledger.UNKNOWN}
                await ledger.transition(await ledger.read(BUSINESS_REF, USER), **moved)
            changed["record"] = await ledger.read(BUSINESS_REF, USER)
        return row

    monkeypatch.setattr(store, "read", changed_during_the_read)
    result = await _give_back(rail, made, attempt=None if change.endswith("naming none") else 1)
    monkeypatch.setattr(store, "read", real_read)
    now = await ledger.read(BUSINESS_REF, USER)
    if change == "a recovery takes the claim over":
        assert changed["claim"]["state"] == "claimed" and result == {"state": "superseded"}
        assert now["_etag"] == changed["record"]["_etag"], "nothing is written after the takeover"
        held = now["finalization"]
        assert (held["by"], held["token"], held["state"], held["tookOver"]["token"]) == (
            "recovery", changed["claim"]["token"], "inserting", made["token"])
    elif change == "the record moves to another attempt":
        assert result == {"state": "attempt_changed", "attempt": 2}
        assert now["_etag"] == changed["record"]["_etag"]
    elif change.endswith("naming none"):
        assert result == {"state": "uncertain", "reason": "attempt_changed"}
        assert (now["attempt"], now["finalization"]["attempt"], now["finalization"]["absentKept"]) == (
            2, 1, "attempt_changed")
    else:
        assert result == {"state": "uncertain", "reason": "not_authorized"}
        assert (now["finalization"]["state"], now["finalization"]["absentKept"]) == ("uncertain", "not_authorized")
    assert "releaseProof" not in now["finalization"]
    assert reads == [] and rail.sent() == sent


@pytest.mark.parametrize("race", ["an unrelated write", "a takeover"])
async def test_a_release_whose_conditional_write_loses_is_decided_again_from_the_record_as_it_is(
    rail, monkeypatch, race,
):
    """The release is about to be written, conditional on the version read, and another write lands first.
    An unrelated one, not to the claim: the release is decided again, its fence read again, and written on
    the next version, the other write kept. A recovery's takeover: superseded, nothing given back, and the
    recovery's claim left as it took it. Either way the money stays held and nothing is sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    real_transition = ledger.transition
    raced: dict = {}

    async def another_write_first(doc, **changes):
        if not raced and (changes.get("finalization") or {}).get("state") == "released":
            if race == "an unrelated write":
                raced["write"] = await real_transition(await ledger.read(BUSINESS_REF, USER), observedBy="a-reader")
            else:
                raced["claim"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
            raced["record"] = await ledger.read(BUSINESS_REF, USER)
        return await real_transition(doc, **changes)

    monkeypatch.setattr(ledger, "transition", another_write_first)
    result = await _give_back(rail, made)
    monkeypatch.setattr(ledger, "transition", real_transition)
    now = await ledger.read(BUSINESS_REF, USER)
    if race == "an unrelated write":
        assert result == {"state": "released"}
        assert (now["observedBy"], now["finalization"]["state"], now["finalization"]["releaseProof"]) == (
            "a-reader", "released", made["proof"])
    else:
        assert raced["claim"]["state"] == "claimed" and result == {"state": "superseded"}
        assert now["_etag"] == raced["record"]["_etag"]
        assert (now["finalization"]["by"], now["finalization"]["tookOver"]["token"]) == ("recovery", made["token"])
    _held_money(now)
    assert reads == [] and rail.sent() == sent


@pytest.mark.parametrize("landed", [True, False], ids=["landed", "not-landed"])
async def test_a_release_whose_write_does_not_answer_is_unrecorded_and_found_or_made_on_the_next_call(
    rail, monkeypatch, landed,
):
    """The release is written and the store's reply is lost — after it landed, or with nothing written.
    Either way the call reports ``unrecorded``, never released. The next call with the same token and proof
    — after a restart too — finds the release that landed, writing nothing more, or makes it now; a call
    with anything but that proof, or with the gate closed again, is never told it was released. The fence
    stays as it was, the money held, and nothing is read from the vault or sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    fenced = await _key()
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    real_upsert = store.upsert
    lost = {"n": 0}

    async def reply_lost(container, doc, **kw):
        if container == ledger.CONTAINER and (doc.get("finalization") or {}).get("state") == "released" \
                and not lost["n"]:
            lost["n"] = 1
            if landed:
                await real_upsert(container, doc, **kw)
            raise TimeoutError("offline: the store's reply was lost")
        return await real_upsert(container, doc, **kw)

    monkeypatch.setattr(store, "upsert", reply_lost)
    assert await _give_back(rail, made) == {"state": "unrecorded"}
    monkeypatch.setattr(store, "upsert", real_upsert)
    record = await ledger.read(BUSINESS_REF, USER)
    if landed:
        assert (record["finalization"]["state"], record["finalization"]["releaseProof"]) == ("released", made["proof"])
        for other in ({"proof": {**made["proof"], "etag": '"another-version"'}}, {"proof": None},
                      {"token": writer}):
            assert await _give_back(rail, made, **other) == {"state": "superseded"}
        monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset())
        assert await _give_back(rail, made) == {"state": "superseded"}
        _open_gate(monkeypatch)
        assert await _give_back(rail, made) == {"state": "released"}
        assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == record["_etag"], "found, not written again"
    else:
        assert record["finalization"]["state"] == "inserting" and "releaseProof" not in record["finalization"]
        assert await _give_back(rail, made) == {"state": "released"}
    settled = await ledger.read(BUSINESS_REF, USER)
    restarted = Rail(rail.keys)
    restarted_reads = _credential_reads(restarted, monkeypatch)
    assert await restarted.provider.finish_finalization(BUSINESS_REF, made["token"], outcome="absent", attempt=1,
                                                        proof=made["proof"]) == {"state": "released"}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == settled["_etag"]
    assert settled["finalization"]["tookOver"]["token"] == writer
    assert await _key() == fenced
    _held_money(settled)
    assert reads == [] and restarted_reads == [] and rail.sent() == sent and restarted.sent() == (0, 0)


# --------------------------------------------------------------------------------
# An attempt is named exactly (the 11:21Z review)
# --------------------------------------------------------------------------------

#: A field left out altogether.
_ABSENT = type("Absent", (), {"__repr__": lambda self: "<absent>"})()


def _put(container: dict, name: str, value) -> None:
    """``value`` at ``name`` in ``container``, or no ``name`` at all for :data:`_ABSENT`."""
    if value is _ABSENT:
        container.pop(name, None)
    else:
        container[name] = value


def _shown(values) -> list[str]:
    return [ascii(v) for v in values]


#: The contract: what names an attempt, and which. An int (never a bool), a whole and finite float — as
#: a JSON number may come back — or the int's canonical decimal text.
_ATTEMPT_NUMBERS = [(1, 1), (2, 2), (12, 12), (10 ** 20, 10 ** 20), (1.0, 1), (2.0, 2), (1e18, 10 ** 18),
                    ("1", 1), ("2", 2), ("12", 12), ("100000000000000000000", 10 ** 20)]
#: What names none: never rounded, truncated or read leniently into an attempt.
_NO_ATTEMPT = [0, -1, True, False, 1.5, 0.5, 1.0000001, 0.0, -0.0, -1.0, float("nan"), float("inf"),
               float("-inf"), "0", "00", "01", "-1", "+1", " 1", "1 ", "1\n", "1.0", "1.5", "1e0", "1_0", "0x1",
               "\u0661", "\u00b9", "", "one", None, b"1", [1], (1,), {"attempt": 1}, decimal.Decimal(1),
               fractions.Fraction(1), complex(1, 0), _ABSENT]


@pytest.mark.parametrize(("value", "number"), _ATTEMPT_NUMBERS, ids=_shown(v for v, _ in _ATTEMPT_NUMBERS))
def test_an_attempt_is_named_by_an_int_a_whole_float_or_its_canonical_decimal_text(value, number):
    """The supported forms: a positive int; a float whose value is whole and finite, as a JSON number
    may come back — 1.0 is exactly 1; and the int's canonical decimal text, as the payment references
    write it. Each names exactly its own number, as a plain int."""
    found = fence.attempt_number(value)
    assert found == number and type(found) is int


@pytest.mark.parametrize("value", _NO_ATTEMPT, ids=_shown(_NO_ATTEMPT))
def test_anything_else_names_no_attempt_and_is_never_rounded_into_one(value):
    """Everything else names none — and no value makes the rule raise: a bool, a fractional float (1.5
    is never truncated to 1), NaN and infinity, zero and negatives, text that is not canonical decimal
    (a sign, a space, a separator, a leading zero, an exponent, a decimal point, another script's
    digits), None, and every other type."""
    assert fence.attempt_number(value) is None


def test_text_longer_than_the_interpreter_converts_names_no_attempt_rather_than_raising():
    """Canonical text the interpreter refuses to convert — more digits than its limit — names no
    attempt; the rule never raises. Below the limit, it names its number."""
    limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(640)
    try:
        assert fence.attempt_number("9" * 700) is None
        assert fence.attempt_number("9" * 600) == int("9" * 600)
    finally:
        sys.set_int_max_str_digits(limit)


@pytest.mark.parametrize("value", [1.5, float("nan"), True, "1.5", "01", 0, None],
                         ids=_shown([1.5, float("nan"), True, "1.5", "01", 0, None]))
def test_a_fence_is_built_only_for_an_attempt_named_exactly(value):
    """The fence document names its attempt exactly: built for 1 or "1", it names the int 1; asked for
    anything that names no attempt, it is refused rather than rounded into one."""
    shaped = {"container": CONTAINER, "purchase": BUSINESS_REF, "owner": USER, "token": "tok", "created_at": 1.0}
    assert fence.fence_document(attempt="1", **shaped)[fence.FENCE]["attempt"] == 1
    with pytest.raises(ValueError):
        fence.fence_document(attempt=value, **shaped)


#: The attempt a proof, or the stored fence, names for the claim on attempt 1 — and whether it names that one.
_AS_ONE = [(1, True), ("1", True), (1.0, True), (1.5, False), (True, False), ("1.5", False), ("01", False),
           (float("nan"), False), (float("inf"), False), (0, False), (None, False), ("one", False),
           (_ABSENT, False), (2, False)]


@pytest.mark.parametrize(("value", "names_it"), _AS_ONE, ids=_shown(v for v, _ in _AS_ONE))
@pytest.mark.parametrize("where", ["the proof", "the stored fence"])
async def test_a_claim_is_given_back_only_on_a_proof_and_fence_naming_its_attempt_exactly(
    rail, monkeypatch, where, value, names_it,
):
    """The 11:21Z review: a proof naming attempt 1.5 — or the stored fence naming it, with the proof at
    that fence's version — was taken for attempt 1, and the claim was given back. Every attempt is now
    read exactly. Only attempt 1 — as an int, a whole float or its text — gives the claim on attempt 1
    back; anything else, 1.5 and True among them, gives nothing back and ends the claim uncertain. Either
    way the fence stays as it was, the money stays held, and nothing is read from the vault or sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    proof = copy.deepcopy(made["proof"])
    if where == "the proof":
        _put(proof, "attempt", value)
    else:
        row = _bare(await _key())
        _put(row[fence.FENCE], "attempt", value)
        await store.upsert(CONTAINER, row)
        proof["etag"] = (await _key())["_etag"]
    before = await _key()
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    result = await _give_back(rail, made, proof=proof)
    held = await _held()
    if names_it:
        assert result == {"state": "released"}
        assert (held["state"], held["releaseProof"], held["tookOver"]["token"]) == ("released", proof, writer)
    else:
        assert result == {"state": "uncertain", "reason": "release_unproven"}
        assert (held["state"], held["absentKept"], "releaseProof" in held) == ("uncertain", "release_unproven", False)
    assert await _key() == before
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert reads == [] and rail.sent() == sent


#: The record's current attempt, or the claim's own, as written there; and what giving the claim back says.
_FIELD = [("1", "names it"), (1.0, "names it"), (1.5, "none"), (True, "none"), ("1.5", "none"), (float("nan"), "none"),
          (0, "none"), (None, "none"), (_ABSENT, "none"), (2, "another")]


@pytest.mark.parametrize(("value", "names"), _FIELD, ids=_shown(v for v, _ in _FIELD))
@pytest.mark.parametrize("field", ["the record's attempt", "the claim's attempt"])
async def test_a_record_or_claim_whose_attempt_is_not_exactly_the_proofs_gives_nothing_back(
    rail, monkeypatch, field, value, names,
):
    """The exact proof, its fence standing — but the payment record's current attempt, or the claim's own,
    is written otherwise. Neither is rounded into the proof's attempt, nor taken as 1 when it is missing.
    A record naming no attempt is refused before anything is written; a claim naming none is not given
    back, and ends uncertain, saying why. Another attempt is refused as before. Attempt 1's text, or a whole
    float, gives the claim back. The fence stays, the money stays held, and nothing is read from the vault
    or sent."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    doc = await ledger.read(BUSINESS_REF, USER)
    if field == "the record's attempt":
        bare = _bare(doc)
        _put(bare, "attempt", value)
        await store.upsert(ledger.CONTAINER, bare)
    else:
        claim = copy.deepcopy(doc["finalization"])
        _put(claim, "attempt", value)
        await ledger.transition(doc, finalization=claim)
    before = await ledger.read(BUSINESS_REF, USER)
    fenced = await _key()
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    result = await _give_back(rail, made)
    now = await ledger.read(BUSINESS_REF, USER)
    if names == "names it":
        assert result == {"state": "released"}
        assert now["finalization"]["releaseProof"] == made["proof"]
    elif field == "the record's attempt":
        assert result == ({"state": "refused", "reason": "record_attempt_invalid"} if names == "none"
                          else {"state": "attempt_changed", "attempt": 2})
        assert now["_etag"] == before["_etag"], "nothing is written"
    else:
        reason = "claim_attempt_invalid" if names == "none" else "attempt_changed"
        assert result == {"state": "uncertain", "reason": reason}
        assert (now["finalization"]["state"], now["finalization"]["absentKept"], "releaseProof" in now["finalization"]) == (
            "uncertain", reason, False)
    assert await _key() == fenced
    _held_money(now)
    assert reads == [] and rail.sent() == sent


_CALLER = [1.5, True, "1.5", "01", float("nan"), 0, "one"]


@pytest.mark.parametrize("value", _CALLER, ids=_shown(_CALLER))
@pytest.mark.parametrize("outcome", ["absent", "uncertain", "recorded"])
async def test_a_caller_naming_no_attempt_exactly_changes_nothing_whatever_it_reports(rail, monkeypatch, outcome, value):
    """The claim's holder names the attempt it was paid by as something that names none. Whatever it
    reports — absent with the exact proof, uncertain or recorded — nothing is written, and it is told so;
    the value is never rounded into the record's attempt, and the call never raises."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    before = await ledger.read(BUSINESS_REF, USER)
    fenced = await _key()
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    result = await rail.provider.finish_finalization(
        BUSINESS_REF, made["token"], outcome=outcome, attempt=value, proof=made["proof"] if outcome == "absent" else None)
    assert result == {"state": "refused", "reason": "attempt_invalid"}
    now = await ledger.read(BUSINESS_REF, USER)
    assert now["_etag"] == before["_etag"] and now["finalization"]["state"] == "inserting"
    assert await _key() == fenced
    _held_money(now)
    assert reads == [] and rail.sent() == sent


_CLAIMING = [("the caller's attempt", 1.5), ("the caller's attempt", True), ("the caller's attempt", "1.5"),
             ("the caller's attempt", 0), ("the record's attempt", 1.5), ("the record's attempt", True),
             ("the record's attempt", None), ("the record's attempt", _ABSENT), ("a held claim's attempt", 1.5),
             ("a held claim's attempt", True), ("a held claim's attempt", None), ("a held claim's attempt", _ABSENT)]


@pytest.mark.parametrize(("case", "value"), _CLAIMING, ids=[f"{c}-{ascii(v)}" for c, v in _CLAIMING])
async def test_a_claim_is_taken_only_for_an_attempt_named_exactly(rail, case, value):
    """Taking a claim binds it to an attempt: the caller's, the record's current one, and the attempt of
    any claim already held are read exactly. One that names no attempt is refused, and nothing is written —
    a malformed record or claim is never claimed afresh, or taken over, as attempt 1."""
    await _authorized(rail)
    attempt = 1
    if case == "the caller's attempt":
        attempt = value
    elif case == "the record's attempt":
        bare = _bare(await ledger.read(BUSINESS_REF, USER))
        _put(bare, "attempt", value)
        await store.upsert(ledger.CONTAINER, bare)
    else:
        await _uncertain_writer(rail)
        doc = await ledger.read(BUSINESS_REF, USER)
        claim = copy.deepcopy(doc["finalization"])
        _put(claim, "attempt", value)
        await ledger.transition(doc, finalization=claim)
    before = await ledger.read(BUSINESS_REF, USER)
    result = await rail.provider.claim_finalization(BUSINESS_REF, attempt=attempt, by="recovery")
    assert result == {"state": "refused", "reason": {
        "the caller's attempt": "attempt_invalid", "the record's attempt": "record_attempt_invalid",
        "a held claim's attempt": "claim_attempt_invalid"}[case]}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    assert await _key() is None


@pytest.mark.parametrize(("change", "read_back"), [
    ("the proof naming its attempt as True", False), ("the proof naming it as text", False),
    ("the claim's attempt rewritten as 1.5", False), ("the proof naming it as 1.0", True),
])
async def test_a_release_is_read_back_only_on_the_same_proof_naming_its_attempt_exactly(
    rail, monkeypatch, change, read_back,
):
    """Reading back a release whose answer was lost needs the proof it was given on, field for field,
    naming the attempt exactly, and a claim whose attempt is exactly the record's. Equality alone is not
    exact — True equals 1 — so a proof naming the attempt as True, or as text where it was given an int,
    or a claim whose attempt names none, is not that release: it is answered superseded, and nothing is
    written. 1.0 is the same number, and reads it back. The exact proof still reads it back. Readback is
    not a fresh proof, and moves no money."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    assert await _give_back(rail, made) == {"state": "released"}
    proof = copy.deepcopy(made["proof"])
    if change.startswith("the proof"):
        proof["attempt"] = {"the proof naming its attempt as True": True, "the proof naming it as 1.0": 1.0,
                            "the proof naming it as text": "1"}[change]
    else:
        doc = await ledger.read(BUSINESS_REF, USER)
        await ledger.transition(doc, finalization={**doc["finalization"], "attempt": 1.5})
    before = await ledger.read(BUSINESS_REF, USER)
    sent = rail.sent()
    assert await _give_back(rail, made, proof=proof) == ({"state": "released"} if read_back else {"state": "superseded"})
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    if change.startswith("the proof"):
        assert await _give_back(rail, made) == {"state": "released"}
    assert rail.sent() == sent


_PRODUCER_NAMES = [1.5, -1, True, "1.5", "01", float("nan"), 0, None, "one"]


@pytest.mark.parametrize("value", _PRODUCER_NAMES, ids=_shown(_PRODUCER_NAMES))
async def test_the_producer_is_refused_an_attempt_not_named_exactly_before_it_reads_or_writes(rail, monkeypatch, value):
    """Starting or resuming the producer for something that names no attempt is refused before it reads
    the record or the key, takes a claim or creates anything — never rounded into attempt 1."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    before = await ledger.read(BUSINESS_REF, USER)
    real_read = store.read
    reads: list = []

    async def counted(container, item_id, user_id=None):
        reads.append(container)
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", counted)
    started = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=value, take_over=writer)
    resumed = await fence_producer.resume(rail.provider, BUSINESS_REF, attempt=value, token=writer)
    monkeypatch.setattr(store, "read", real_read)
    assert started == resumed == {"stage": "refused", "reason": "attempt_invalid"}
    assert reads == []
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"] and await _key() is None


_PRODUCER_FIELDS = [1.5, True, "1.5", None, _ABSENT]


@pytest.mark.parametrize("value", _PRODUCER_FIELDS, ids=_shown(_PRODUCER_FIELDS))
@pytest.mark.parametrize("field", ["the record's attempt", "the writer's claim's attempt"])
async def test_the_producer_takes_no_claim_on_a_record_or_claim_whose_attempt_is_not_exact(rail, field, value):
    """The producer, told to take over the writer's claim for attempt 1, finds the record's attempt — or
    that claim's — written as something that names no attempt. It refuses, saying which, and takes no
    claim and creates no fence: such a record or claim is not attempt 1's to fence."""
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    doc = await ledger.read(BUSINESS_REF, USER)
    if field == "the record's attempt":
        bare = _bare(doc)
        _put(bare, "attempt", value)
        await store.upsert(ledger.CONTAINER, bare)
    else:
        claim = copy.deepcopy(doc["finalization"])
        _put(claim, "attempt", value)
        await ledger.transition(doc, finalization=claim)
    before = await ledger.read(BUSINESS_REF, USER)
    sent = rail.sent()
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert result == {"stage": "refused", "reason": {
        "the record's attempt": "record_attempt_invalid", "the writer's claim's attempt": "claim_attempt_invalid"}[field]}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"] and await _key() is None
    assert rail.sent() == sent


@pytest.mark.parametrize("change", ["the record's attempt", "the claim's attempt"])
async def test_an_attempt_rewritten_while_the_key_is_read_is_never_vouched_for(rail, monkeypatch, change):
    """While the producer reads its fence back, the record's attempt, or its own claim's, is rewritten as
    1.5. Read again after that await, neither is rounded back into attempt 1: the producer refuses, and
    records nothing after the change. The fence it made stays."""
    await _authorized(rail)
    real_read = store.read
    changed: dict = {}

    async def rewritten_during_the_read(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == CONTAINER and item_id == BUSINESS_REF and not changed:
            doc = await ledger.read(BUSINESS_REF, USER)
            moved = ({"attempt": 1.5} if change == "the record's attempt"
                     else {"finalization": {**doc["finalization"], "attempt": 1.5}})
            changed["record"] = await ledger.transition(doc, **moved)
        return row

    monkeypatch.setattr(store, "read", rewritten_during_the_read)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1)
    monkeypatch.setattr(store, "read", real_read)
    assert result == {"stage": "refused", "found": "proven", "reason": {
        "the record's attempt": "record_attempt_invalid", "the claim's attempt": "claim_changed"}[change]}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == changed["record"]["_etag"]
    assert fence.is_fence(await _key())


_REVERSAL_VALUES = [1.5, True, "1.5"]


@pytest.mark.parametrize("value", _REVERSAL_VALUES, ids=_shown(_REVERSAL_VALUES))
@pytest.mark.parametrize("change", ["the claim's attempt", "the record's attempt", "the kept proof's attempt",
                                    "the fence's attempt, the kept proof at its version"])
async def test_a_reversal_after_a_release_is_refused_when_an_attempt_is_not_exact(rail, monkeypatch, change, value):
    """A claim given back on the producer's exact proof, with the gate opened for this test only; then the
    claim's attempt, the record's, the kept proof's or the fence's is rewritten as something that names no
    attempt. The reversal reads each exactly and refuses before anything is read from the vault, written
    or sent: none is rounded into attempt 1, and the conversion never raises."""
    _open_gate(monkeypatch)
    made, writer = await _proven(rail)
    assert await _give_back(rail, made) == {"state": "released"}
    doc = await ledger.read(BUSINESS_REF, USER)
    held = copy.deepcopy(doc["finalization"])
    if change == "the claim's attempt":
        await ledger.transition(doc, finalization={**held, "attempt": value})
    elif change == "the record's attempt":
        await ledger.transition(doc, attempt=value)
    elif change == "the kept proof's attempt":
        await ledger.transition(doc, finalization={**held, "releaseProof": {**held["releaseProof"], "attempt": value}})
    else:
        row = _bare(await _key())
        row[fence.FENCE]["attempt"] = value
        await store.upsert(CONTAINER, row)
        kept = {**held["releaseProof"], "etag": (await _key())["_etag"]}
        await ledger.transition(doc, finalization={**held, "releaseProof": kept})
    before = await ledger.read(BUSINESS_REF, USER)
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": {
        "the claim's attempt": "claim_attempt_invalid", "the record's attempt": "record_attempt_invalid",
        "the kept proof's attempt": "release_unproven",
        "the fence's attempt, the kept proof at its version": "release_unproven"}[change]}
    now = await ledger.read(BUSINESS_REF, USER)
    assert now["_etag"] == before["_etag"]
    _held_money(now)
    assert reads == [] and rail.sent() == sent


async def test_an_attempt_written_as_its_text_names_it_wherever_it_is_compared(rail, monkeypatch):
    """The supported text form, end to end: a writer claims naming "1"; the producer, started and resumed
    for "1", takes that claim over and fences attempt 1, its proof naming 1; and the claim is given back
    on a proof naming "1", the caller naming "1". The money stays held; nothing is read or sent."""
    _open_gate(monkeypatch)
    await _authorized(rail)
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt="1", by="checkout")
    assert (claim["state"], claim["attempt"]) == ("claimed", 1)
    assert (await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="uncertain",
                                                    attempt="1"))["state"] == "uncertain"
    made = await fence_producer.start(rail.provider, BUSINESS_REF, attempt="1", take_over=claim["token"])
    assert made["stage"] == "proven"
    assert fence.provenance(await _key())["attempt"] == 1 and made["proof"]["attempt"] == 1
    assert await fence_producer.resume(rail.provider, BUSINESS_REF, attempt="1", token=made["token"]) == {
        "stage": "proven", "token": made["token"], "proof": made["proof"]}
    reads = _credential_reads(rail, monkeypatch)
    sent = rail.sent()
    text_proof = {**made["proof"], "attempt": "1"}
    assert await _give_back(rail, made, attempt="1", proof=text_proof) == {"state": "released"}
    held = await _held()
    assert (held["releaseProof"], held["tookOver"]["token"]) == (text_proof, claim["token"])
    _held_money(await ledger.read(BUSINESS_REF, USER))
    assert reads == [] and rail.sent() == sent


# --------------------------------------------------------------------------------
# Ordinary flows: no fence, and the gate empty
# --------------------------------------------------------------------------------

async def test_ordinary_payment_flows_never_fence_and_the_release_gate_stays_empty(rail):
    """Authorizing, claiming, recording, ending a claim uncertain and reversing create no fence and
    leave no producer stage; production's release gate is empty and the producer is offline only."""
    assert provider.RELEASE_PROOFS == frozenset() and fence_producer.OFFLINE_ONLY is True
    await _authorized(rail)
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="uncertain")
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    assert await _key() is None and "fence" not in await _held()
