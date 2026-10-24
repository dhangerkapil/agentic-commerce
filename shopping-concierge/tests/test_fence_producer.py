"""The offline fence producer: real producer code against the in-memory store and the Visa rail
wired to fakes, with every connection off this machine refused.

docs/13, "Releasing an authorization after an ambiguous write". The producer runs only when a
test calls it: no application module imports it, and it refuses a durable store. These tests drive
it through each answer the store can give at the key — its own fence created, or landed after a
lost reply; nothing there; a real purchase; another fence, or a malformed one; a store that does
not answer — and through claims that change under it, a restart in between, and late writers
before and after the fence. Nothing is released here: production's ``RELEASE_PROOFS`` stays empty.
Where a test opens it, that is to show the producer's proof is one the verifier accepts, and that a
claim the producer took over is still never given back.
"""

from __future__ import annotations

import socket

import pytest

from shopping_concierge import store
from shopping_concierge.payments import fence, fence_producer, ledger, provider
from test_payments import (  # noqa: F401 - the Visa rail, wired to fakes, and its helpers
    BUSINESS_REF, DOMAIN, USER, Rail, _authorized, _count_credentials, _without_stamp, keys, rail, tenant_env,
)

CONTAINER = provider.BUSINESS_RECORDS[DOMAIN]
REFERENCE = "orderReference" if DOMAIN == "order" else "bookingReference"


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


def _order(confirmation: str = "cnf-1", reference: str = "REF-LATE1") -> dict:
    """The order or booking a writer inserts for the payment, as its row is keyed."""
    return {"id": BUSINESS_REF, "userId": USER, "confirmationId": confirmation, REFERENCE: reference}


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
    reversal is refused for good, and the money stays held. No fence is made."""
    await _authorized(rail)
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


async def test_the_producers_proof_is_one_the_verifier_accepts_and_a_taken_over_claim_is_still_kept(
    rail, monkeypatch,
):
    """With the release gate opened for this test only: the proof the producer derived for a fresh
    claim is accepted, and the claim is given back on it — and that release still does not lift the
    refusal for a purchase from before writers claimed, with nothing sent. A claim the producer took
    over is never given back, proof or not."""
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


async def test_a_claim_the_producer_took_over_is_never_given_back_even_on_its_own_proof(rail, monkeypatch):
    """The takeover guard stays as it was: the writer taken over may have been mid-insert, and this
    build never gives such a claim back — with the gate opened for this test, on a proof the verifier
    accepts, the claim stays uncertain and the money held."""
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    await _authorized(rail)
    writer = await _uncertain_writer(rail)
    result = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    ended = await rail.provider.finish_finalization(BUSINESS_REF, result["token"], outcome="absent",
                                                    proof=result["proof"])
    assert ended == {"state": "uncertain", "reason": "taken_over"}
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    _held_money(await ledger.read(BUSINESS_REF, USER))


async def test_ordinary_payment_flows_never_fence_and_the_release_gate_stays_empty(rail):
    """Authorizing, claiming, recording, ending a claim uncertain and reversing create no fence and
    leave no producer stage; production's release gate is empty and the producer is offline only."""
    assert provider.RELEASE_PROOFS == frozenset() and fence_producer.OFFLINE_ONLY is True
    await _authorized(rail)
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="uncertain")
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    assert await _key() is None and "fence" not in await _held()
