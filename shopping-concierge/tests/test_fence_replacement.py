"""The offline replacement of an earlier attempt's fence by a later attempt's exact purchase: real
replacement, producer and provider code against the in-memory store and the Visa rail wired to fakes, with
every connection off this machine refused.

docs/13 (not published), "Releasing an authorization after an ambiguous write", (c), and the 12:56Z review. A later attempt
can follow a fenced one only one way, and the setup takes it: attempt 1 authorized, its writer's insert left
uncertain, the producer's fence made and proved, the claim given back on that proof and the authorization
reversed on the fake processor — with the release gate opened for the setup only, and production's empty
``RELEASE_PROOFS`` restored before anything is measured — then attempt 2 authorized for the same purchase,
its writer's own insert refused by the fence, and its claim left uncertain. What is measured starts there:
the replacement under attempt 2's claim, against every answer the store and the record can give — the exact
purchase or one that is not, the released fence or one that is not, lineage, authority that moves during
each await, replies that are lost, a restart. It never reads a credential or sends anything; the attempt-2
authorization stays authorized and held; no attempt is made or advanced, no claim taken or given back and
nothing reversed; and the key is never empty, so every delayed insert of either attempt is refused before,
during and after.
"""

from __future__ import annotations

import copy
import socket
import time

import pytest

from shopping_concierge import store
from shopping_concierge.payments import fence, fence_producer, fence_replacement, ledger, provider
from test_fence_producer import (
    CONTAINER, KEPT, PAID, REFERENCE, _ABSENT, _authorized_for, _bare, _credential_reads, _give_back, _held_money,
    _key, _open_gate, _order, _put, _uncertain_writer,
)
from test_payments import BUSINESS_REF, DOMAIN, USER, Rail, keys, rail, tenant_env  # noqa: F401 - the Visa rail, wired to fakes

#: The other application's container: a fence naming it is foreign here.
FOREIGN = "bookings" if CONTAINER == "orders" else "orders"
#: Stands for "the purchase attempt 2 paid for", so ``None`` can be passed as a purchase.
_MINE = object()


@pytest.fixture(autouse=True)
def _no_external_connections(monkeypatch):
    """Every connection off this machine is refused: the replacement is offline, and so are its fakes."""
    real = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise OSError(f"external connection refused in an offline test: {address!r}")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


def _kept(n: int) -> dict:
    """What attempt ``n``'s checkout or booking keeps with the payment, before anything is sent, to write its
    order or booking from: for a later attempt, a basket and a quantity besides, so every field kept counts."""
    return {**KEPT, "confirmationId": f"cnf-{n}", REFERENCE: f"REF-LATE{n}", "basket": [f"sku-{n}"], "quantity": 1}


def _paid(n: int = 2, **changes) -> dict:
    """The order or booking attempt ``n``'s writer inserts: what it kept, confirmed, paid on the Visa rail by
    this payment record's attempt ``n``."""
    row = {**_kept(n), "status": "confirmed",
           "payment": {**copy.deepcopy(PAID), "references": {"ledger": ledger.purchase_doc_id(BUSINESS_REF),
                                                              "attempt": str(n)}}}
    row.update(changes)
    return row


def _paid_by(n: int = 2, **references) -> dict:
    """:func:`_paid`, its payment described with ``references`` changed — or left out, for :data:`_ABSENT`."""
    row = _paid(n)
    for name, value in references.items():
        _put(row["payment"]["references"] if name in ("ledger", "attempt") else row["payment"], name, value)
    return row


def _close_gate(monkeypatch) -> None:
    """Production's release gate again: empty. Nothing the replacement does reads it."""
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset())


async def _record() -> dict:
    return await ledger.read(BUSINESS_REF, USER)


async def _pay(rail, n: int, *, insert: bool = True) -> str:
    """Attempt ``n`` authorized for the same purchase, keeping :func:`_kept`, and its writer's claim left
    uncertain, as the checkout leaves it — after its own insert was refused at the key, unless ``insert`` is
    false. The writer's token."""
    payer = rail.bind()
    await rail.instruct(payer, hold=f"cnf-{n}")
    purchase = provider.Purchase(domain=DOMAIN, business_ref=BUSINESS_REF, hold_id=f"cnf-{n}", amount="120.00",
                                 currency="USD", description="1 item(s)", recovery=_kept(n))
    assert (await rail.provider.execute(purchase)).status == "authorized"
    assert (await _record())["attempt"] == n
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=n, by="checkout")
    assert claim["state"] == "claimed"
    if insert:
        assert await store.create(CONTAINER, _paid(n)) is False, "the fence refuses the attempt's own insert"
    ended = await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="uncertain", attempt=n)
    assert ended["state"] == "uncertain"
    return claim["token"]


async def _fenced_then_paid_again(rail, monkeypatch) -> tuple[str, dict]:
    """The one way a later attempt follows a fenced one: attempt 1's claim given back on the producer's own
    proof and its authorization reversed, the gate opened for this only; then attempt 2 authorized, its
    writer's insert refused by the fence. Production's empty gate is restored. Attempt 2's writer's token,
    and the fence as stored."""
    _open_gate(monkeypatch)
    await _authorized_for(rail, KEPT)
    writer = await _uncertain_writer(rail)
    made = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=1, take_over=writer)
    assert made["stage"] == "proven"
    assert await _give_back(rail, made) == {"state": "released"}
    assert (await rail.provider.reverse(BUSINESS_REF))["reversed"] is True
    fenced = await _key()
    token = await _pay(rail, 2)
    _close_gate(monkeypatch)
    assert await _key() == fenced
    return token, fenced


def _entry(fenced: dict, token: str, attempt: int = 2) -> dict:
    """The lineage entry a replacement keeps for ``fenced``: its provenance, the version replaced, and the
    attempt and claim it was replaced under."""
    return {"fence": copy.deepcopy(fenced[fence.FENCE]), "etag": fenced["_etag"],
            "replacedBy": {"attempt": attempt, "token": token}}


def _as_planned(lineage: list, n: int = 2) -> dict:
    return {**_paid(n), "ttl": fence.NEVER_EXPIRES, fence.LINEAGE: lineage}


def _replaced(row: dict, lineage: list, n: int = 2) -> dict:
    return {"stage": "replaced", "purchase": {"confirmationId": f"cnf-{n}", "reference": f"REF-LATE{n}"},
            "lineage": lineage, "rowEtag": row["_etag"]}


async def _replace(rail, token, *, attempt=2, purchase=_MINE, via=None) -> dict:
    return await fence_replacement.replace((via or rail).provider, BUSINESS_REF, attempt=attempt, token=token,
                                           purchase=_paid() if purchase is _MINE else purchase)


async def _late_inserts_refused() -> None:
    """Every delayed insert-if-absent — attempt 1's writer's, attempt 2's own — still finds the key taken."""
    assert await store.create(CONTAINER, _order()) is False
    assert await store.create(CONTAINER, _paid()) is False


def _refenced(fenced: dict, **provenance) -> dict:
    """The fence as a test writes it again in its own place, its provenance changed."""
    row = _bare(fenced)
    row[fence.FENCE] = {**row[fence.FENCE], **provenance}
    return row


async def _tamper(change) -> dict:
    """Test-only: the payment record written again with ``change`` applied to a copy of it, as no application
    path writes it. The record as stored."""
    doc = await _record()
    draft = copy.deepcopy(doc)
    change(draft)
    await store.upsert(ledger.CONTAINER, {k: v for k, v in draft.items() if not k.startswith("_")},
                       if_match=doc["_etag"])
    return await _record()


def _before(monkeypatch, name: str, container: str, act, *, nth: int = 1) -> None:
    """``act`` run once, just before the ``nth`` call of ``store.<name>`` on ``container`` from here on: the
    await it races. Calls ``act`` makes itself are not counted."""
    real = getattr(store, name)
    seen = {"calls": 0, "acting": False}

    async def wrapped(target, *args, **kwargs):
        if target == container and not seen["acting"]:
            seen["calls"] += 1
            if seen["calls"] == nth:
                seen["acting"] = True
                try:
                    await act()
                finally:
                    seen["acting"] = False
        return await real(target, *args, **kwargs)

    monkeypatch.setattr(store, name, wrapped)


def _lost(monkeypatch, container: str, *, nth: int = 1, lands: bool) -> None:
    """The ``nth`` write to ``container`` from here on loses its reply: having landed, or never landing."""
    real = store.upsert
    seen = {"calls": 0}

    async def upsert(target, doc, *args, **kwargs):
        if target == container:
            seen["calls"] += 1
            if seen["calls"] == nth:
                if lands:
                    await real(target, doc, *args, **kwargs)
                raise RuntimeError("offline: the store's reply was lost")
        return await real(target, doc, *args, **kwargs)

    monkeypatch.setattr(store, "upsert", upsert)


def _unreadable(monkeypatch, container: str, *, nth: int = 1) -> None:
    """The ``nth`` read of ``container`` from here on fails."""
    real = store.read
    seen = {"calls": 0}

    async def read(target, *args, **kwargs):
        if target == container:
            seen["calls"] += 1
            if seen["calls"] == nth:
                raise RuntimeError("offline: the store did not answer")
        return await real(target, *args, **kwargs)

    monkeypatch.setattr(store, "read", read)


# --------------------------------------------------------------------------------
# The replacement
# --------------------------------------------------------------------------------

async def test_a_later_attempt_replaces_the_released_fence_with_its_exact_purchase_under_its_own_claim(
    rail, monkeypatch,
):
    """The ordinary case. Attempt 2's claim, left uncertain when its writer's insert met the fence, replaces
    the fence with exactly the order or booking attempt 2 paid for: never expiring, carrying the fence's
    complete provenance and the version replaced as its lineage, written conditional on that version. The
    claim is recorded by it. Nothing is read from the vault or sent, no attempt or step is added, and the
    attempt-2 authorization stays authorized and held; the delayed inserts of both attempts find the key
    taken before, during and after the write; the reversal, the producer and the writer's own ending are all
    refused for the order on file; and calling again reads the same replacement back from the record,
    writing nothing. The row never expires."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _record()
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    await _late_inserts_refused()
    during: list = []
    real_upsert = store.upsert

    async def upsert(container, doc, *args, **kwargs):
        if container == CONTAINER:
            during.extend([await store.create(CONTAINER, _order()), await store.create(CONTAINER, _paid())])
        return await real_upsert(container, doc, *args, **kwargs)

    monkeypatch.setattr(store, "upsert", upsert)
    done = await _replace(rail, token)
    monkeypatch.setattr(store, "upsert", real_upsert)
    row = await _key()
    lineage = [_entry(fenced, token)]
    assert done == _replaced(row, lineage)
    assert during == [False, False], "the key held the fence until it held the purchase"
    assert _bare(row) == _as_planned(lineage)
    assert fence.protects_key(row) and not fence.is_fence(row)
    record = await _record()
    held = record["finalization"]
    assert (held["state"], held["recordedBy"], held["token"], held["by"]) == ("recorded", token, token, "checkout")
    assert {k: v for k, v in held.items() if k not in ("state", "recordedAt", "recordedBy", "replacement")} == {
        k: v for k, v in before["finalization"].items() if k != "state"}
    staged = held["replacement"]
    assert (staged["stage"], staged["fence"], staged["fenceEtag"], staged["lineage"], staged["rowEtag"],
            staged["sent"], staged["attempt"], staged["token"]) == (
        "replaced", fence.provenance(fenced), fenced["_etag"], lineage, row["_etag"], "answered", 2, token)
    assert (record["attempt"], record["steps"], record["history"]) == (2, before["steps"], before["history"])
    _held_money(record)
    await _late_inserts_refused()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_recorded"}
    assert await fence_producer.start(rail.provider, BUSINESS_REF, attempt=2) == {
        "stage": "refused", "reason": "order_recorded"}
    assert await rail.provider.finish_finalization(BUSINESS_REF, token, outcome="absent", attempt=2) == {
        "state": "superseded"}
    assert await _replace(rail, token) == done, "read back from the record: nothing read or written again"
    assert await _replace(rail, token, purchase=_paid(note="another")) == {
        "stage": "refused", "reason": "purchase_changed"}
    assert await _record() == record and await _key() == row
    later = time.time() + 10 * 365 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert await _key() == row, "it never expires"
    assert reads == [] and rail.sent() == sent


@pytest.mark.parametrize("attempt", [2, 2.0, "2"], ids=["int", "whole-float", "text"])
async def test_the_attempt_is_named_by_the_contract_every_other_rule_reads_it_by(rail, monkeypatch, attempt):
    """The attempt is read as every other rule reads it (``fence.attempt_number``): 2, 2.0 and "2" each name
    attempt 2, and the lineage names the attempt as that number."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    done = await _replace(rail, token, attempt=attempt)
    assert done == _replaced(await _key(), [_entry(fenced, token)])
    assert type(done["lineage"][0]["replacedBy"]["attempt"]) is int


# --------------------------------------------------------------------------------
# Lineage a fence already carries
# --------------------------------------------------------------------------------

def _earlier(**changes) -> dict:
    """A complete lineage entry: a fence of attempt 1, replaced at its version under attempt 2's claim. No
    fence carries one in this build — a fence is inserted only where the key is empty — so it is planted.
    ``changes`` name a field of the entry, or of its ``fence`` or ``replacedBy`` as ``fence.<name>`` or
    ``by.<name>``; :data:`_ABSENT` leaves it out."""
    entry = {"fence": {"container": CONTAINER, "purchase": BUSINESS_REF, "owner": USER, "attempt": 1,
                       "token": "tok-earlier", "createdAt": 0.5},
             "etag": '"etag-earlier"', "replacedBy": {"attempt": 2, "token": "tok-earlier-replaced"}}
    for name, value in changes.items():
        part, _, field = name.rpartition(".")
        _put(entry[{"fence": "fence", "by": "replacedBy"}[part]] if part else entry, field, value)
    return entry


async def _fenced_with_lineage(rail, monkeypatch, lineage) -> tuple[str, dict]:
    """Attempt 1 reversed with its key empty; attempt 2's claim, taken over by the producer, fenced and the
    fence made to carry ``lineage`` — planted before the claim is given back, on a proof read from the fence as
    planted; attempt 2 reversed; then attempt 3 authorized, its writer's insert refused. The gate is opened
    for this only. Attempt 3's writer's token, and the fence as stored."""
    _open_gate(monkeypatch)
    await _authorized_for(rail, KEPT)
    assert (await rail.provider.reverse(BUSINESS_REF))["reversed"] is True
    writer = await _pay(rail, 2, insert=False)
    made = await fence_producer.start(rail.provider, BUSINESS_REF, attempt=2, take_over=writer)
    assert made["stage"] == "proven"
    fenced = await _key()
    await store.upsert(CONTAINER, {**_bare(fenced), fence.LINEAGE: lineage}, if_match=fenced["_etag"])
    planted = await _key()
    assert await rail.provider.finish_finalization(BUSINESS_REF, made["token"], outcome="absent", attempt=2,
                                                   proof=fence.release_proof(planted)) == {"state": "released"}
    assert (await rail.provider.reverse(BUSINESS_REF))["reversed"] is True
    token = await _pay(rail, 3)
    _close_gate(monkeypatch)
    assert await _key() == planted
    return token, planted


async def test_lineage_a_fence_already_carries_is_kept_whole_before_the_replaced_fences_own_entry(
    rail, monkeypatch,
):
    """Complete lineage on the fence replaced is carried as it is, the fence's own entry after it: nothing
    earlier is dropped or rewritten."""
    token, planted = await _fenced_with_lineage(rail, monkeypatch, [_earlier()])
    done = await _replace(rail, token, attempt=3, purchase=_paid(3))
    row = await _key()
    lineage = [_earlier(), _entry(planted, token, attempt=3)]
    assert done == _replaced(row, lineage, n=3)
    assert _bare(row) == _as_planned(lineage, n=3)
    _held_money(await _record())


_MALFORMED_LINEAGE = [
    ("not a list", {"0": _earlier()}),
    ("empty", []),
    ("an entry that is not one", ["entry"]),
    ("another owner's fence", [_earlier(**{"fence.owner": "user-2"})]),
    ("another container's fence", [_earlier(**{"fence.container": FOREIGN})]),
    ("another key's fence", [_earlier(**{"fence.purchase": "ord-another"})]),
    ("a fence naming attempt 1.5", [_earlier(**{"fence.attempt": 1.5})]),
    ("a fence naming no token", [_earlier(**{"fence.token": ""})]),
    ("no version", [_earlier(etag=_ABSENT)]),
    ("no later claim", [_earlier(**{"by.token": _ABSENT})]),
    ("replaced under the attempt it fenced", [_earlier(**{"by.attempt": 1})]),
    ("replaced after the fence that carries it", [_earlier(**{"by.attempt": 3})]),
    ("entries that overlap", [_earlier(), _earlier()]),
    ("a value JSON has no form for", [_earlier(**{"fence.createdAt": float("nan")})]),
]


@pytest.mark.parametrize("lineage", [case for _, case in _MALFORMED_LINEAGE],
                         ids=[name for name, _ in _MALFORMED_LINEAGE])
async def test_lineage_that_is_not_complete_is_never_dropped_so_the_fence_is_not_replaced(
    rail, monkeypatch, lineage,
):
    """Lineage that is not complete — not a list, empty, an entry for another owner, container or key, an
    attempt not named exactly, no version or later claim, out of order, or not plain JSON — is never dropped
    or mended: the fence is not replaced, and nothing is written."""
    token, planted = await _fenced_with_lineage(rail, monkeypatch, lineage)
    before = await _record()
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    assert await _replace(rail, token, attempt=3, purchase=_paid(3)) == {
        "stage": "refused", "reason": "lineage_malformed", "found": fence.provenance(planted)}
    assert await _record() == before and await _key() == planted
    assert reads == [] and rail.sent() == sent


# --------------------------------------------------------------------------------
# Authority: this attempt's own claim, held now
# --------------------------------------------------------------------------------

_CALLER = [
    ("attempt 1.5", {"attempt": 1.5}, {"reason": "attempt_invalid"}),
    ("attempt true", {"attempt": True}, {"reason": "attempt_invalid"}),
    ("attempt 2.0 as text", {"attempt": "2.0"}, {"reason": "attempt_invalid"}),
    ("attempt 02", {"attempt": "02"}, {"reason": "attempt_invalid"}),
    ("no attempt", {"attempt": None}, {"reason": "attempt_invalid"}),
    ("attempt 1, the one fenced", {"attempt": 1}, {"reason": "attempt_changed", "attempt": 2}),
    ("attempt 3, not made", {"attempt": 3}, {"reason": "attempt_changed", "attempt": 2}),
    ("another token", {"token": "tok-another"}, {"reason": "claim_changed"}),
    ("the fence's own token", {"token": "fence"}, {"reason": "claim_changed"}),
    ("no token", {"token": ""}, {"reason": "claim_missing"}),
    ("a token that is not text", {"token": None}, {"reason": "claim_missing"}),
]


@pytest.mark.parametrize("changes,expected", [case[1:] for case in _CALLER], ids=[case[0] for case in _CALLER])
async def test_only_the_current_attempts_own_claim_named_exactly_replaces_anything(
    rail, monkeypatch, changes, expected,
):
    """The attempt is named exactly and must be the record's current one; the token must be the claim's.
    Attempt 1's — the attempt fenced — and the fence's own token are refused like any other. Nothing is
    written, read from the vault or sent."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _record()
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    called = {"token": token, "attempt": 2, **changes}
    if called["token"] == "fence":
        called["token"] = fenced[fence.FENCE]["token"]
    assert await _replace(rail, called["token"], attempt=called["attempt"]) == {"stage": "refused", **expected}
    assert await _record() == before and await _key() == fenced
    assert reads == [] and rail.sent() == sent


_RECORDS = [
    ("the record naming attempt 2.5", lambda d: d.update(attempt=2.5), "record_attempt_invalid", {}),
    ("the record naming attempt true", lambda d: d.update(attempt=True), "record_attempt_invalid", {}),
    ("the claim naming attempt 2.0 as text", lambda d: d["finalization"].update(attempt="2.0"),
     "claim_attempt_invalid", {}),
    ("the claim naming no attempt", lambda d: d["finalization"].pop("attempt"), "claim_attempt_invalid", {}),
    ("the claim for attempt 1", lambda d: d["finalization"].update(attempt=1), "claim_changed", {}),
    ("no claim", lambda d: d.pop("finalization"), "claim_missing", {}),
    ("the claim given back", lambda d: d["finalization"].update(state="released"), "claim_released", {}),
    ("the claim recorded by a writer", lambda d: d["finalization"].update(state="recorded", recordedBy="tok-writer"),
     "order_recorded", {}),
    ("the claim in a state not known", lambda d: d["finalization"].update(state="pending"), "claim_state_unknown", {}),
    ("the claim's state not a word", lambda d: d["finalization"].update(state=["inserting"]),
     "claim_state_unknown", {}),
    ("a stage that is not one", lambda d: d["finalization"].update(replacement="replacing"), "stage_unknown", {}),
    ("a stage not known", lambda d: d["finalization"].update(replacement={"stage": "other"}), "stage_unknown", {}),
    ("a stage that is not a word", lambda d: d["finalization"].update(replacement={"stage": ["replacing"]}),
     "stage_unknown", {}),
    ("the record not authorized", lambda d: d.update(state="unknown"), "not_authorized", {"ledgerState": "unknown"}),
    ("a reversal under way", lambda d: d["steps"].append({"op": "reverse", "state": "dispatching"}),
     "reversal_unresolved", {}),
    ("the key not named", lambda d: d["purchase"].update(domain="other"), "business_key_unknown", {}),
]


@pytest.mark.parametrize("change,reason,extra", [case[1:] for case in _RECORDS], ids=[case[0] for case in _RECORDS])
async def test_a_record_or_claim_that_does_not_name_this_attempts_held_claim_exactly_is_refused(
    rail, monkeypatch, change, reason, extra,
):
    """Read from the record, never assumed: its attempt and its claim's, named exactly; the claim held —
    inserting or uncertain — and not recorded, given back or in a state not known; any stage on it one this
    build wrote; the record authorized, with no reversal under way, naming where its order or booking is
    kept. Anything else is refused, and nothing is written over it."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _tamper(change)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    assert await _replace(rail, token) == {"stage": "refused", "reason": reason, **extra}
    assert await _record() == before and await _key() == fenced
    assert reads == [] and rail.sent() == sent


async def test_it_refuses_a_durable_store_any_rail_but_the_visa_rail_and_another_customers_record(
    rail, monkeypatch,
):
    """Offline only: against a store that says it is durable — Cosmos DB — it refuses before reading
    anything. It acts only through the Visa rail, and only on the caller's own record."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _record()
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()

    class Durable:
        durable = True

    real_backend = store.backend
    monkeypatch.setattr(store, "backend", lambda: Durable())
    assert await _replace(rail, token) == {"stage": "refused", "reason": "offline_only"}
    monkeypatch.setattr(store, "backend", real_backend)
    assert await fence_replacement.replace(provider.SimulatedProvider(), BUSINESS_REF, attempt=2, token=token,
                                           purchase=_paid()) == {"stage": "refused", "reason": "rail_not_visa"}
    rail.bind(user="user-2")
    assert await _replace(rail, token) == {"stage": "refused", "reason": "not_found"}
    rail.bind()
    assert await _record() == before and await _key() == fenced
    assert reads == [] and rail.sent() == sent
    assert fence_replacement.OFFLINE_ONLY is True and provider.RELEASE_PROOFS == frozenset()


# --------------------------------------------------------------------------------
# The purchase: exactly the order or booking this attempt paid for
# --------------------------------------------------------------------------------

def _without(name: str) -> dict:
    row = _paid()
    del row[name]
    return row


_PURCHASES = [
    ("none", lambda: None, "purchase_unrecognized"),
    ("text", lambda: "cnf-2", "purchase_unrecognized"),
    ("empty", lambda: {}, "purchase_unrecognized"),
    ("a fence", lambda: fence.fence_document(container=CONTAINER, purchase=BUSINESS_REF, owner=USER, attempt=2,
                                             token="tok-any", created_at=1.0), "purchase_malformed"),
    ("carrying lineage", lambda: _paid(**{fence.LINEAGE: []}), "purchase_malformed"),
    ("carrying a store field", lambda: _paid(_etag='"v"'), "purchase_malformed"),
    ("a value JSON has no form for", lambda: _paid(quantity=float("nan")), "purchase_malformed"),
    ("a tuple for a list", lambda: _paid(basket=("sku-2",)), "purchase_malformed"),
    ("a key that is not text", lambda: {**_paid(), 7: "seven"}, "purchase_malformed"),
    ("another key", lambda: _paid(id="ord-another"), "purchase_unrecognized"),
    ("another owner", lambda: _paid(userId="user-2"), "purchase_unrecognized"),
    ("not confirmed", lambda: _paid(status="pending"), "purchase_unrecognized"),
    ("no reference", lambda: _without(REFERENCE), "purchase_unrecognized"),
    ("attempt 1's order or booking", lambda: _order(), "purchase_unbound"),
    ("another approval", lambda: _paid(confirmationId="cnf-other"), "purchase_unbound"),
    ("paid by attempt 1", lambda: _paid_by(attempt="1"), "purchase_unbound"),
    ("paid by attempt 2.0", lambda: _paid_by(attempt="2.0"), "purchase_unbound"),
    ("paid by an attempt not named", lambda: _paid_by(attempt=_ABSENT), "purchase_unbound"),
    ("paid by no payment record named", lambda: _paid_by(ledger=_ABSENT), "purchase_unbound"),
    ("paid by another payment record", lambda: _paid_by(ledger="pay-another"), "purchase_unbound"),
    ("paid on a simulated rail", lambda: _paid_by(simulated=True), "purchase_unbound"),
    ("paid, not said whether simulated", lambda: _paid_by(simulated=_ABSENT), "purchase_unbound"),
    ("paid on another rail", lambda: _paid_by(provider="simulated"), "purchase_unbound"),
    ("a payment not authorized", lambda: _paid_by(status="pending"), "purchase_unbound"),
    ("a kept field left out", lambda: _without("basket"), "purchase_mismatch"),
    ("a kept field changed", lambda: _paid(basket=["sku-other"]), "purchase_mismatch"),
    ("true for 1", lambda: _paid(quantity=True), "purchase_mismatch"),
    ("1.0 for 1", lambda: _paid(quantity=1.0), "purchase_mismatch"),
]


@pytest.mark.parametrize("make,reason", [case[1:] for case in _PURCHASES], ids=[case[0] for case in _PURCHASES])
async def test_only_the_exact_purchase_this_attempt_paid_for_replaces_the_fence(rail, monkeypatch, make, reason):
    """The purchase must be plain JSON, carry nothing of a fence's or the store's, be a genuine confirmed
    order or booking at exactly this key and owner, be bound to this payment record and attempt by every
    binding the producer requires — no absent value a wildcard — and carry every field the record kept for
    the attempt as the same JSON value. Anything else is refused, and nothing is written."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _record()
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    done = await _replace(rail, token, purchase=make())
    assert (done["stage"], done["reason"]) == ("refused", reason)
    if reason == "purchase_unbound":
        assert done["binding"]["missing"] or done["binding"]["differs"]
    if reason == "purchase_mismatch":
        assert done["fields"] in (["basket"], ["quantity"])
    assert await _record() == before and await _key() == fenced
    _held_money(await _record())
    assert reads == [] and rail.sent() == sent


async def test_extra_fields_the_writer_did_not_keep_are_carried_as_given(rail, monkeypatch):
    """Fields a writer adds besides those it kept — a placement time, a delivery estimate — are its order's or
    booking's own, and are carried exactly as given."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    purchase = _paid(placedAt=1.5, note="kept as given")
    done = await _replace(rail, token, purchase=purchase)
    row = await _key()
    assert done == _replaced(row, [_entry(fenced, token)])
    assert _bare(row) == {**purchase, "ttl": fence.NEVER_EXPIRES, fence.LINEAGE: [_entry(fenced, token)]}


# --------------------------------------------------------------------------------
# The key: the released fence, and nothing else
# --------------------------------------------------------------------------------

_KEYS = [
    ("an empty key", None, "key_absent"),
    ("attempt 2's order or booking", lambda f: _paid(), "key_occupied"),
    ("attempt 1's order or booking", lambda f: _order(), "key_occupied"),
    ("a row that is neither", lambda f: {"id": BUSINESS_REF, "userId": USER, "note": "other"}, "key_occupied"),
    ("a fence naming attempt 1.5", lambda f: _refenced(f, attempt=1.5), "fence_malformed"),
    ("a fence naming attempt true", lambda f: _refenced(f, attempt=True), "fence_malformed"),
    ("a fence naming no token", lambda f: _refenced(f, token=""), "fence_malformed"),
    ("a fence another owner's", lambda f: _refenced(f, owner="user-2"), "fence_malformed"),
    ("a fence with a value JSON has no form for", lambda f: _refenced(f, createdAt=float("nan")),
     "fence_malformed"),
    ("a fence for another container", lambda f: _refenced(f, container=FOREIGN), "fence_foreign"),
    ("a fence that expires", lambda f: {**_bare(f), "ttl": 3600}, "fence_expiring"),
    ("a fence with no ttl", lambda f: {k: v for k, v in _bare(f).items() if k != "ttl"}, "fence_expiring"),
    ("a fence whose ttl is -1.0", lambda f: {**_bare(f), "ttl": -1.0}, "fence_expiring"),
    ("a fence naming attempt 2", lambda f: _refenced(f, attempt=2), "fence_not_older"),
    ("a fence naming attempt 3", lambda f: _refenced(f, attempt=3), "fence_not_older"),
    ("a fence another claim made", lambda f: _refenced(f, token="tok-other"), "fence_unreleased"),
    ("the fence written again", lambda f: _bare(f), "fence_changed"),
]


@pytest.mark.parametrize("put,reason", [case[1:] for case in _KEYS], ids=[case[0] for case in _KEYS])
async def test_only_the_complete_fence_its_attempt_was_given_back_on_is_replaced(rail, monkeypatch, put, reason):
    """The key must hold a complete fence — this container, key and owner, never expiring (ttl exactly -1),
    for an earlier attempt — and exactly the one, at exactly the version, that the record shows attempt 1's
    claim given back on. An empty key is never a place to insert, and nothing but such a fence is written
    over: not a purchase, not a row that is neither, not a fence that is malformed, foreign, expiring, not
    older, another claim's or written again. Nothing is written."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    if put is None:
        assert await store.delete(CONTAINER, BUSINESS_REF, USER)
    else:
        await store.upsert(CONTAINER, put(fenced))
    row = await _key()
    before = await _record()
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    done = await _replace(rail, token)
    assert (done["stage"], done["reason"]) == ("refused", reason)
    assert await _record() == before and await _key() == row
    if put is None:
        assert row is None, "nothing was inserted where the key was empty"
    _held_money(await _record())
    assert reads == [] and rail.sent() == sent


async def test_a_key_that_cannot_be_read_decides_nothing_and_writes_nothing(rail, monkeypatch):
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _record()
    _unreadable(monkeypatch, CONTAINER)
    assert await _replace(rail, token) == {"stage": "refused", "reason": "key_unreadable"}
    assert await _record() == before and await _key() == fenced


async def test_a_record_that_cannot_be_read_decides_nothing_and_writes_nothing(rail, monkeypatch):
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _record()
    _unreadable(monkeypatch, ledger.CONTAINER)
    assert await _replace(rail, token) == {"stage": "refused", "reason": "record_unreadable"}
    assert await _record() == before and await _key() == fenced


def _first(d: dict) -> dict:
    """The history entry of attempt 1, the attempt fenced."""
    return d["history"][0]


_HISTORY = [
    ("no entry for the attempt fenced", lambda d: d["history"].clear(), "fence_unreleased"),
    ("two entries for it", lambda d: d["history"].append(copy.deepcopy(_first(d))), "fence_unreleased"),
    ("its entry naming attempt 1.5", lambda d: _first(d).update(attempt=1.5), "fence_unreleased"),
    ("its claim not given back", lambda d: _first(d)["finalization"].update(state="uncertain"), "fence_unreleased"),
    ("given back by another claim", lambda d: _first(d)["finalization"].update(token="tok-other"),
     "fence_unreleased"),
    ("given back for attempt 1.5", lambda d: _first(d)["finalization"].update(attempt=1.5), "fence_unreleased"),
    ("given back with no proof", lambda d: _first(d)["finalization"].pop("releaseProof"), "fence_unreleased"),
    ("on a proof of another kind", lambda d: _first(d)["finalization"]["releaseProof"].update(kind="other"),
     "fence_unreleased"),
    ("on a proof naming another key", lambda d: _first(d)["finalization"]["releaseProof"].update(id="ord-another"),
     "fence_unreleased"),
    ("on a proof naming attempt 1.5", lambda d: _first(d)["finalization"]["releaseProof"].update(attempt=1.5),
     "fence_unreleased"),
    ("on a proof of another version", lambda d: _first(d)["finalization"]["releaseProof"].update(etag='"other"'),
     "fence_changed"),
    ("its money still held", lambda d: _first(d).update(state="authorized"), "earlier_money_held"),
    ("an authorization in it unknown", lambda d: _first(d).update(
        state="failed_safe", steps=[{"op": "authorize", "state": "unknown"}]), "earlier_money_held"),
    ("a step in it that is not one", lambda d: _first(d).update(state="failed_safe", steps=["authorize"]),
     "earlier_money_held"),
    ("an entry that is not one", lambda d: d["history"].append("attempt"), "earlier_money_held"),
    ("history that is not a list", lambda d: d.update(history={"0": _first(d)}), "history_malformed"),
]


@pytest.mark.parametrize("change,reason", [case[1:] for case in _HISTORY], ids=[case[0] for case in _HISTORY])
async def test_the_record_must_show_the_fenced_attempt_given_back_on_this_fence_and_no_earlier_money_held(
    rail, monkeypatch, change, reason,
):
    """The fence is replaced only when the record's history shows attempt 1 — the attempt it fences — once,
    its claim given back by the fence's own claim, for that attempt, on a proof of the registry's kind naming
    exactly this fence at exactly this version; and no earlier attempt holding money, or possibly holding it,
    by the ledger's own rule. A state word does not decide that alone, and an entry the rule cannot read may
    hold money. Anything else is refused, and nothing is written."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    before = await _tamper(change)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    done = await _replace(rail, token)
    assert (done["stage"], done["reason"]) == ("refused", reason)
    assert await _record() == before and await _key() == fenced
    assert reads == [] and rail.sent() == sent


# --------------------------------------------------------------------------------
# Authority that moves during an await
# --------------------------------------------------------------------------------

_MOVES = {
    "taken over": lambda rail, token: rail.provider.claim_finalization(BUSINESS_REF, attempt=2, by="recovery"),
    "recorded by its writer": lambda rail, token: rail.provider.finish_finalization(
        BUSINESS_REF, token, outcome="recorded", attempt=2),
    "no longer authorized": lambda rail, token: _tamper(lambda d: d.update(state="unknown")),
    "moved to another attempt": lambda rail, token: _tamper(lambda d: d.update(attempt=3)),
    "a reversal begun": lambda rail, token: _tamper(
        lambda d: d["steps"].append({"op": "reverse", "state": "dispatching"})),
}
_MOVED = {
    "taken over": {"reason": "claim_changed"},
    "recorded by its writer": {"reason": "order_recorded"},
    "no longer authorized": {"reason": "not_authorized", "ledgerState": "unknown"},
    "moved to another attempt": {"reason": "attempt_changed", "attempt": 3},
    "a reversal begun": {"reason": "reversal_unresolved"},
}


@pytest.mark.parametrize("move", list(_MOVES))
async def test_authority_that_moves_while_the_key_is_read_records_no_intent_and_sends_nothing(
    rail, monkeypatch, move,
):
    """The intent is written conditional on the version of the record read before the key was read. Taken
    over, recorded, no longer authorized, moved to another attempt or a reversal begun while the key is read:
    that write fails, the record is read again, and the call refuses on what it is now. Nothing is written
    over the move, and the key is not touched."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    moved: dict = {}

    async def act():
        await _MOVES[move](rail, token)
        moved["record"] = await _record()

    _before(monkeypatch, "read", CONTAINER, act)
    assert await _replace(rail, token) == {"stage": "refused", **_MOVED[move]}
    assert await _record() == moved["record"] and await _key() == fenced
    assert reads == [] and rail.sent() == sent


async def test_a_write_that_changes_nothing_of_its_authority_is_decided_again_and_the_fence_replaced(
    rail, monkeypatch,
):
    """A write to the record that leaves its authority as it was — here a note — still makes the intent's
    conditional write fail: the call reads the record again, finds its authority unchanged, and replaces."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    _before(monkeypatch, "read", CONTAINER, lambda: _tamper(lambda d: d.update(note="unrelated")))
    done = await _replace(rail, token)
    assert done == _replaced(await _key(), [_entry(fenced, token)])
    record = await _record()
    assert (record["note"], record["finalization"]["state"]) == ("unrelated", "recorded")


async def test_a_claim_taken_over_after_the_intent_lets_the_replacement_land_but_records_nothing_for_it(
    rail, monkeypatch,
):
    """No write covers the record and the key together. A takeover between the intent's write and the
    replacement's cannot stop the replacement, which is conditional on the fence's version alone: it lands.
    The call then finds the claim no longer its own, answers ``unrecorded`` with what it found, and records
    nothing; calling again changes nothing. The key holds the purchase — never empty — and the claim's new
    holder finds the order or booking as its own (its insert finds the key taken by the same approval) and
    records it as any writer does. The money stays held throughout; nothing is read from the vault or sent."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    holder: dict = {}

    async def take_over():
        holder.update(await rail.provider.claim_finalization(BUSINESS_REF, attempt=2, by="recovery"))
        holder["record"] = await _record()

    _before(monkeypatch, "upsert", CONTAINER, take_over)
    done = await _replace(rail, token)
    row = await _key()
    assert done == {"stage": "unrecorded", "reason": "claim_changed", "found": "replaced", "rowEtag": row["_etag"],
                    "sent": "answered"}
    assert _bare(row) == _as_planned([_entry(fenced, token)])
    assert await _record() == holder["record"]
    held = holder["record"]["finalization"]
    assert (held["state"], held["token"], held["tookOver"]["token"], "replacement" in held) == (
        "inserting", holder["token"], token, False)
    assert await _replace(rail, token) == {"stage": "refused", "reason": "claim_changed"}
    assert await _record() == holder["record"] and await _key() == row
    await _late_inserts_refused()
    assert await rail.provider.finish_finalization(BUSINESS_REF, holder["token"], outcome="recorded", attempt=2) == {
        "state": "recorded"}
    record = await _record()
    _held_money(record)
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_recorded"}
    assert reads == [] and rail.sent() == sent


async def test_a_claim_taken_over_after_the_replacement_landed_is_not_recorded_on(rail, monkeypatch):
    """The same, the takeover landing after the replacement was read back as planned and before it was
    recorded: the call records nothing on the new holder's claim."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    holder: dict = {}

    async def take_over():
        holder.update(await rail.provider.claim_finalization(BUSINESS_REF, attempt=2, by="recovery"))
        holder["record"] = await _record()

    _before(monkeypatch, "read", ledger.CONTAINER, take_over, nth=2)
    done = await _replace(rail, token)
    row = await _key()
    assert done == {"stage": "unrecorded", "reason": "claim_changed", "found": "replaced", "rowEtag": row["_etag"],
                    "sent": "answered"}
    assert await _record() == holder["record"] and _bare(row) == _as_planned([_entry(fenced, token)])
    _held_money(await _record())


async def test_a_write_to_the_record_as_the_replacement_is_recorded_is_decided_again(rail, monkeypatch):
    """The replacement is recorded conditional on the version just read. A write landing first makes that
    fail; the record is read again and, the claim and its stage still this call's, the replacement recorded."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    _before(monkeypatch, "upsert", ledger.CONTAINER, lambda: _tamper(lambda d: d.update(note="unrelated")), nth=2)
    done = await _replace(rail, token)
    assert done == _replaced(await _key(), [_entry(fenced, token)])
    record = await _record()
    assert (record["note"], record["finalization"]["state"], record["finalization"]["replacement"]["stage"]) == (
        "unrelated", "recorded", "replaced")


# --------------------------------------------------------------------------------
# The key, changed between the intent and the replacement
# --------------------------------------------------------------------------------

def _rival(fenced: dict) -> dict:
    return _as_planned([_entry(fenced, "tok-rival")])


_RACES = {
    "the fence written again": lambda fenced: store.upsert(CONTAINER, _bare(fenced)),
    "the fence deleted": lambda fenced: store.delete(CONTAINER, BUSINESS_REF, USER),
    "a competing replacement": lambda fenced: store.upsert(CONTAINER, _rival(fenced), if_match=fenced["_etag"]),
}


@pytest.mark.parametrize("race", list(_RACES))
async def test_a_key_changed_before_the_replacement_lands_ends_it_with_nothing_more_written(
    rail, monkeypatch, race,
):
    """The replacement is conditional on the fence's version. Rewritten, deleted or replaced by another
    write between the intent and the replacement, the fence is not there at that version, so the replacement
    is refused by the store and never lands. What the key holds is read back and recorded as the end of it —
    ``key_changed`` or ``fence_vanished`` — and nothing more is written to the key: an empty key is never
    filled. The claim stays held and the money with it, and calling again finds it finished."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    _before(monkeypatch, "upsert", CONTAINER, lambda: _RACES[race](fenced))
    done = await _replace(rail, token)
    row = await _key()
    if race == "the fence deleted":
        assert done == {"stage": "fence_vanished", "sent": "refused"}
        assert row is None, "an empty key is never filled"
    else:
        holds = (fence.provenance(fenced) if race == "the fence written again"
                 else {"purchase": "cnf-2", "lineage": True})
        assert done == {"stage": "key_changed", "holds": holds, "sent": "refused"}
        assert row["_etag"] != fenced["_etag"] and _bare(row) == (_bare(fenced) if race == "the fence written again"
                                                                  else _rival(fenced))
    record = await _record()
    held = record["finalization"]
    assert (held["state"], held["token"], held["replacement"]["stage"]) == ("uncertain", token, done["stage"])
    _held_money(record)
    assert await _replace(rail, token) == {"stage": "refused", "reason": "finished", "finished": done["stage"]}
    assert await _record() == record and await _key() == row
    assert reads == [] and rail.sent() == sent


# --------------------------------------------------------------------------------
# Replies lost, and the same call again
# --------------------------------------------------------------------------------

_LOST = {
    "the intent's write, landed": (lambda m: _lost(m, ledger.CONTAINER, lands=True),
                                   {"stage": "uncertain", "reason": "stage_unrecorded"}, "replacing", "fence"),
    "the intent's write, not landed": (lambda m: _lost(m, ledger.CONTAINER, lands=False),
                                       {"stage": "uncertain", "reason": "stage_unrecorded"}, None, "fence"),
    "the replacement, not landed": (lambda m: _lost(m, CONTAINER, lands=False),
                                    {"stage": "uncertain", "reason": "replace_unconfirmed", "sent": "unknown"},
                                    "replacing", "fence"),
    "the replacement, landed, its readback lost": (
        lambda m: (_lost(m, CONTAINER, lands=True), _unreadable(m, CONTAINER, nth=2)),
        {"stage": "uncertain", "reason": "key_unreadable", "sent": "unknown"}, "replacing", "purchase"),
    "the replacement, not landed, its readback lost": (
        lambda m: (_lost(m, CONTAINER, lands=False), _unreadable(m, CONTAINER, nth=2)),
        {"stage": "uncertain", "reason": "key_unreadable", "sent": "unknown"}, "replacing", "fence"),
    "the record's write, landed": (lambda m: _lost(m, ledger.CONTAINER, nth=2, lands=True),
                                   {"stage": "uncertain", "reason": "record_unconfirmed", "found": "replaced",
                                    "sent": "answered"}, "replaced", "purchase"),
    "the record's write, not landed": (lambda m: _lost(m, ledger.CONTAINER, nth=2, lands=False),
                                       {"stage": "uncertain", "reason": "record_unconfirmed", "found": "replaced",
                                        "sent": "answered"}, "replacing", "purchase"),
}


@pytest.mark.parametrize("lost", list(_LOST))
async def test_a_lost_reply_is_uncertain_never_replaced_and_the_same_call_again_finishes_after_a_restart(
    rail, monkeypatch, lost,
):
    """A write whose reply is lost — the intent's, the replacement's, or the replacement's recording, landed or
    not, its readback lost too — is answered ``uncertain``, never ``replaced``, and the record keeps what
    landed: the stage, or nothing. The key is never empty and the money stays held. The same call again, from
    a restarted process, reads what is there: a replacement read back as planned is recorded, the fence
    still there at its version is checked again and replaced by the same conditional write, and a
    replacement already recorded is read back from the record. It never replays anything else: no attempt,
    approval, hold, credential or send."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    arrange, expected, staged, key = _LOST[lost]
    real_upsert, real_read = store.upsert, store.read
    arrange(monkeypatch)
    done = await _replace(rail, token)
    monkeypatch.setattr(store, "upsert", real_upsert)
    monkeypatch.setattr(store, "read", real_read)
    row = await _key()
    if "rowEtag" in done:
        expected = {**expected, "rowEtag": row["_etag"]}
    assert done == expected
    lineage = [_entry(fenced, token)]
    assert row == fenced if key == "fence" else _bare(row) == _as_planned(lineage)
    record = await _record()
    assert record["finalization"].get("replacement", {}).get("stage") == staged
    assert record["finalization"]["state"] == ("recorded" if staged == "replaced" else "uncertain")
    _held_money(record)
    await _late_inserts_refused()
    restarted = Rail(rail.keys)
    restarted_reads = _credential_reads(restarted, monkeypatch)
    writes: list = []

    async def counted(container, doc, *args, **kwargs):
        writes.append(container)
        return await real_upsert(container, doc, *args, **kwargs)

    monkeypatch.setattr(store, "upsert", counted)
    again = await _replace(rail, token, via=restarted)
    row = await _key()
    assert again == _replaced(row, lineage)
    assert _bare(row) == _as_planned(lineage)
    assert writes.count(CONTAINER) == (1 if key == "fence" else 0), "sent again only while the fence was there"
    settled = await _record()
    assert (settled["finalization"]["state"], settled["finalization"]["replacement"]["stage"]) == (
        "recorded", "replaced")
    _held_money(settled)
    await _late_inserts_refused()
    assert await _replace(rail, token) == again
    assert reads == [] and restarted_reads == [] and rail.sent() == sent and restarted.sent() == (0, 0)


async def test_a_lost_replacement_that_landed_is_read_back_and_recorded_by_the_same_call(rail, monkeypatch):
    """The replacement's reply lost after it landed: the call reads the key back, finds the row as planned and
    records it — ``replaced`` — noting the reply was not known."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    _lost(monkeypatch, CONTAINER, lands=True)
    done = await _replace(rail, token)
    row = await _key()
    assert done == _replaced(row, [_entry(fenced, token)])
    assert (await _record())["finalization"]["replacement"]["sent"] == "unknown"


async def test_the_same_call_again_with_another_purchase_continues_nothing(rail, monkeypatch):
    """The intent recorded the row it plans. The same claim calling again with another purchase — one passing
    every check, but not the one recorded — is refused, and nothing is written; with the one recorded, the
    replacement goes on."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    real_upsert = store.upsert
    _lost(monkeypatch, CONTAINER, lands=False)
    assert (await _replace(rail, token))["reason"] == "replace_unconfirmed"
    monkeypatch.setattr(store, "upsert", real_upsert)
    before = await _record()
    assert await _replace(rail, token, purchase=_paid(note="another")) == {
        "stage": "refused", "reason": "purchase_changed"}
    assert await _record() == before and await _key() == fenced
    assert await _replace(rail, token) == _replaced(await _key(), [_entry(fenced, token)])


_RECHECKED = [
    ("its money held again", lambda d: _first(d).update(state="authorized"), "earlier_money_held"),
    ("its release on another version", lambda d: _first(d)["finalization"]["releaseProof"].update(etag='"other"'),
     "fence_changed"),
]


@pytest.mark.parametrize("change,reason", [case[1:] for case in _RECHECKED], ids=[case[0] for case in _RECHECKED])
async def test_the_same_call_again_checks_the_fence_again_against_the_record_as_it_is_now(
    rail, monkeypatch, change, reason,
):
    """A replacement that has not landed is sent again only once the fence is checked again, as the first call
    checked it, against the record as it is now. A record that no longer shows the fence's attempt given back
    on exactly this fence, with no earlier money held, sends nothing, and the stage stays as it was."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    real_upsert = store.upsert
    _lost(monkeypatch, CONTAINER, lands=False)
    assert (await _replace(rail, token))["reason"] == "replace_unconfirmed"
    monkeypatch.setattr(store, "upsert", real_upsert)
    before = await _tamper(change)
    assert before["finalization"]["replacement"]["stage"] == "replacing"
    done = await _replace(rail, token)
    assert (done["stage"], done["reason"]) == ("refused", reason)
    assert await _record() == before and await _key() == fenced


async def test_a_reply_not_known_once_the_claim_is_taken_over_is_reported_unrecorded(rail, monkeypatch):
    """The replacement's reply lost and the fence still there — then the claim taken over before the record
    is read again: the call does not ask to be called again under a claim it no longer holds. It answers
    ``unrecorded``, and what landed is for the claim's holder to find."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    _lost(monkeypatch, CONTAINER, lands=False)

    async def take_over():
        await rail.provider.claim_finalization(BUSINESS_REF, attempt=2, by="recovery")

    _before(monkeypatch, "read", ledger.CONTAINER, take_over, nth=2)
    assert await _replace(rail, token) == {"stage": "unrecorded", "reason": "claim_changed",
                                           "found": "replace_unconfirmed", "sent": "unknown"}
    assert await _key() == fenced
    _held_money(await _record())


@pytest.mark.parametrize("first", ["reply lost", "landed"])
async def test_two_calls_under_the_same_claim_replace_and_record_once(rail, monkeypatch, first):
    """A second call under the same claim, running while the first awaits — its replacement's reply lost, or
    landed and not yet recorded — sends the same conditional replacement or reads it back, and records it.
    The first then finds it recorded by this very replacement and reports it so: one row, one record."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    if first == "reply lost":
        _lost(monkeypatch, CONTAINER, lands=False)
    second: dict = {}

    async def run_second():
        second.update(await _replace(rail, token))

    _before(monkeypatch, "read", ledger.CONTAINER, run_second, nth=2)
    done = await _replace(rail, token)
    row = await _key()
    assert done == second == _replaced(row, [_entry(fenced, token)])
    assert _bare(row) == _as_planned([_entry(fenced, token)])
    assert (await _record())["finalization"]["state"] == "recorded"


# --------------------------------------------------------------------------------
# The purchase and its binding, held fixed (the 14:02Z review)
# --------------------------------------------------------------------------------

_REBOUND = {
    "the key it names": (lambda d: d["recovery"].update(id="ord-another"), "business_key_changed",
                         "purchase_unrecognized"),
    "the reference it kept": (lambda d: d["recovery"].update({REFERENCE: "REF-OTHER"}), "purchase_unbound",
                              "purchase_unbound"),
    "its rail": (lambda d: d.update(provider="another-rail"), "purchase_unbound", "purchase_unbound"),
    "a value it kept": (lambda d: d["recovery"].update(quantity=100), "purchase_mismatch", "purchase_mismatch"),
}


@pytest.mark.parametrize("change", list(_REBOUND))
async def test_a_record_rebound_while_the_replacement_lands_is_not_recorded_on(rail, monkeypatch, change):
    """Before recording what the key holds, the call reads the record again and checks it as it did before the
    write: the same key, and the purchase bound to it exactly. A record that names another key, another
    reference or rail, or keeps another value, by the time the replacement is read back is not recorded on:
    the call answers ``unrecorded`` with what it found, the row it wrote stays, the record stays exactly as the
    change left it, and calling again is refused on the record as it now is. Nothing makes the two documents
    one write; what is refused is turning a record known to have changed into a recorded result. The money
    stays held, and nothing is read from the vault or sent."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    reads, sent = _credential_reads(rail, monkeypatch), rail.sent()
    change_record, reason, again_reason = _REBOUND[change]
    moved: dict = {}

    async def act():
        moved["record"] = await _tamper(change_record)

    _before(monkeypatch, "read", CONTAINER, act, nth=2)
    done = await _replace(rail, token)
    row = await _key()
    assert (done["stage"], done["reason"], done["found"], done["rowEtag"], done["sent"]) == (
        "unrecorded", reason, "replaced", row["_etag"], "answered")
    assert _bare(row) == _as_planned([_entry(fenced, token)])
    assert await _record() == moved["record"]
    again = await _replace(rail, token)
    assert (again["stage"], again["reason"]) == ("refused", again_reason)
    assert await _record() == moved["record"] and await _key() == row
    _held_money(moved["record"])
    await _late_inserts_refused()
    assert reads == [] and rail.sent() == sent


async def test_a_record_rebound_while_the_replies_outcome_is_unknown_is_reported_unrecorded(rail, monkeypatch):
    """The replacement's reply lost and the fence still there, then the record changed before it is read again:
    the call does not ask to be called again on a record that no longer binds its purchase. It answers
    ``unrecorded``, and writes nothing over the change."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    _lost(monkeypatch, CONTAINER, lands=False)
    moved: dict = {}

    async def act():
        moved["record"] = await _tamper(lambda d: d["recovery"].update(quantity=100))

    _before(monkeypatch, "read", ledger.CONTAINER, act, nth=2)
    done = await _replace(rail, token)
    assert (done["stage"], done["reason"], done["found"], done["sent"]) == (
        "unrecorded", "purchase_mismatch", "replace_unconfirmed", "unknown")
    assert await _record() == moved["record"] and await _key() == fenced


_MUTATIONS = {
    "a kept quantity": lambda p: p.update(quantity=100),
    "the attempt that paid": lambda p: p["payment"]["references"].update(attempt="1"),
}
_AWAITS = {
    "the key's read": (CONTAINER, 1),
    "the readback": (CONTAINER, 2),
    "the record's read before recording": (ledger.CONTAINER, 2),
}


@pytest.mark.parametrize("during", list(_AWAITS))
@pytest.mark.parametrize("mutation", list(_MUTATIONS))
async def test_the_purchase_checked_is_the_purchase_written_whatever_the_caller_does_to_its_own_object(
    rail, monkeypatch, mutation, during,
):
    """The purchase is copied, as plain JSON, before anything is awaited, and only that copy is checked, written
    and compared. A caller changing its own object during any await — a quantity the record kept, or the attempt
    its payment names — changes nothing: the row written, and recorded, is the purchase as it was checked."""
    token, fenced = await _fenced_then_paid_again(rail, monkeypatch)
    purchase = _paid()
    container, nth = _AWAITS[during]

    async def act():
        _MUTATIONS[mutation](purchase)

    _before(monkeypatch, "read", container, act, nth=nth)
    done = await _replace(rail, token, purchase=purchase)
    row = await _key()
    assert done == _replaced(row, [_entry(fenced, token)])
    assert _bare(row) == _as_planned([_entry(fenced, token)])
    assert purchase != _paid(), "the caller's own object did change"
    _held_money(await _record())
