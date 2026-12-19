"""The fence producer: closes one purchase's order or booking key for good, under the exact
finalization claim it holds, and derives a release proof from what the store returns.

docs/13 (not published), "Releasing an authorization after an ambiguous write", steps 1 to 3, and the readback
step 4 relies on. In this build it is offline-only and reachable from nowhere in the
application: no route, planner, tool, provider flow or scheduler imports it, no setting turns it
on, and it refuses to run against a durable store (:data:`OFFLINE_ONLY`). It never sends
anything to Visa or to the processor, never gives a claim back and never reverses. Giving a claim
back is the provider's (``VisaSandboxProvider.finish_finalization``): a claim, taken over or not, is
given back only on a proof of a kind ``provider.RELEASE_PROOFS`` accepts — empty in this build —
borne out by the stored fence it names.

A call is bounded. :func:`start` takes the claim — fresh, or by taking over exactly the claim its
caller names — and records the stage it is about to reach in that same conditional write. It
then sends one insert-if-absent create of the fence, reads the key once, and records what it
found. :func:`resume` continues under the token an earlier call took, after a lost reply or a
restart: it sends the same create again, which can never write a second fence, and decides the
same way, or checks a proven fence again. It decides only from what the store says about the key:

- its own fence, read back with its full provenance — container, key, owner, attempt and claim
  token — at a version and never expiring: ``proven``, with the proof recorded;
- this payment's own order or booking — a genuine, confirmed one at exactly this key, bound to
  this payment record and attempt by every binding in :func:`_binding`, each present on both
  sides and equal: ``purchase_on_file``, recorded as such, so the money stays held and the
  reversal is refused for good;
- a genuine purchase that is not so bound — it names something else, or does not name enough —
  a row that is not a genuine purchase at all, a fence with other provenance or a malformed one,
  or a fence that vanished after this producer created it: a finished stage that refuses, and the
  money stays held. Nothing not so bound is ever recorded as this payment's purchase, and no
  receipt is made from it;
- nothing at the key after a create that may still land, or a read or a write whose outcome is
  unknown: ``uncertain``, with the claim and the stage kept for a later call. Absence is never
  proof — not after time, a restart or any number of reads.

Nothing is decided on authority the producer no longer has. After every await — the create, the
key's read — the payment record is read again, and the producer goes on only while that record is
still one it may act on and the claim is still its own: the same token, still inserting, for the
same attempt and key, at the stage this call began from. A stage is then recorded by a write
conditional on the version read, so a claim taken over, or a stage another call moved on, records
nothing. A proven fence that is checked again is reported only after that read. It writes nothing
and needs no write: a claim's token is never reused, so the same token still inserting means the
claim was this producer's throughout. An unknown outcome hands back its token only while the
claim is still the producer's.

Every attempt it compares is read exactly (``fence.attempt_number``): the attempt its caller names,
the payment record's current attempt, a claim's, and the attempt its own fence and proof name. One
that names no attempt — 1.5, say, or nothing — is never rounded into the attempt it is compared
with. The caller's is refused before anything is read (``attempt_invalid``); a record's or a claim's
is refused before anything is written (``record_attempt_invalid``, ``claim_attempt_invalid``), and
one found after an await ends the call as a record, or a claim, it may no longer act on.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from .. import store
from . import fence, ledger
from .principal import PaymentPrincipal, same_owner
from .provider import PaymentRefusal, VisaSandboxProvider

logger = logging.getLogger(__name__)

#: Refuse to run against a durable store. Running this producer against Cosmos DB is a reviewed
#: code change, never a setting.
OFFLINE_ONLY = True
#: Who a claim this producer takes says took it.
BY = "fence"
#: The stages recorded in the claim's ``fence`` record.
CREATING = "creating"
PROVEN = "proven"
PURCHASE_ON_FILE = "purchase_on_file"
PURCHASE_CONFLICT = "purchase_conflict"
OCCUPANT_UNRECOGNIZED = "occupant_unrecognized"
FENCE_MISMATCH = "fence_mismatch"
FENCE_VANISHED = "fence_vanished"
#: Stages after which the producer does nothing more for the attempt.
FINISHED = frozenset({PURCHASE_ON_FILE, PURCHASE_CONFLICT, OCCUPANT_UNRECOGNIZED, FENCE_MISMATCH, FENCE_VANISHED})
#: A row that is not a fence was found at the key; which finished stage it is depends on the row
#: and on the payment's record as it is when the stage is written.
_OCCUPIED = "occupied"
#: How many times one call decides again after its conditional write lost to another write.
_ROUNDS = 3
#: What a genuine order or booking names, by container: its reference, and the cart or trip it was
#: bought for. The writers put both on every row, with ``status`` "confirmed".
PURCHASE_FIELDS = {"orders": ("orderReference", "cartId"), "bookings": ("bookingReference", "itineraryId")}

Where = tuple[str, str, str]


def _refused(reason: str, **extra: Any) -> dict[str, Any]:
    return {"stage": "refused", "reason": reason, **extra}


def _uncertain(reason: str, token: str, **extra: Any) -> dict[str, Any]:
    return {"stage": "uncertain", "reason": reason, "token": token, **extra}


def _offline_refusal() -> dict[str, Any] | None:
    if OFFLINE_ONLY and getattr(store.backend(), "durable", True):
        return _refused("offline_only")
    return None


def _caller(rail: Any) -> tuple[PaymentPrincipal | None, dict[str, Any] | None]:
    if not isinstance(rail, VisaSandboxProvider):
        return None, _refused("rail_not_visa")
    try:
        return rail._principal(), None
    except PaymentRefusal as refusal:
        return None, _refused(refusal.code)


def _held(doc: dict[str, Any] | None) -> dict[str, Any]:
    raw = (doc or {}).get("finalization")
    return raw if isinstance(raw, dict) else {}


def _staged(doc: dict[str, Any] | None) -> dict[str, Any]:
    raw = _held(doc).get("fence")
    return raw if isinstance(raw, dict) else {}


def _record_refusal(
    rail: VisaSandboxProvider, doc: dict[str, Any] | None, principal: PaymentPrincipal, attempt: int,
) -> dict[str, Any] | None:
    """Why this payment record is not one this producer may act on now, or ``None``."""
    if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
        return _refused("not_found")
    current = fence.attempt_number(doc.get("attempt"))
    if current is None:
        return _refused("record_attempt_invalid")
    if current != attempt:
        return _refused("attempt_changed", attempt=current)
    if doc.get("state") != ledger.AUTHORIZED:
        return _refused("not_authorized", ledgerState=doc.get("state"))
    if rail._reversal_unsettled(doc):
        return _refused("reversal_unresolved")
    where = rail._business_key(doc)
    if where is None or where[2] != principal.user_id:
        return _refused("business_key_unknown")
    return None


def _holds(doc: dict[str, Any] | None, principal: PaymentPrincipal, *, attempt: int, token: str) -> bool:
    """Whether this producer still holds the attempt's claim under ``token``."""
    held = _held(doc)
    return (
        bool(doc) and bool(token) and same_owner(doc.get("owner"), principal, same_session=False)
        and held.get("token") == token and held.get("by") == BY and held.get("state") == "inserting"
        and fence.attempt_number(held.get("attempt")) == attempt
        and fence.attempt_number(doc.get("attempt")) == attempt
    )


def _authority_refusal(
    rail: VisaSandboxProvider, doc: dict[str, Any] | None, principal: PaymentPrincipal, where: Where, *,
    attempt: int, token: str, stage: str, proof: Any = None,
) -> dict[str, Any] | None:
    """Why this producer may not act now on what it found, or ``None``. Asked of the payment
    record read after the await that found it: the record must still be one this producer may act
    on, the claim still its own under ``token``, for the same key, at ``stage`` — and, at
    ``proven``, with the same proof."""
    refused = _record_refusal(rail, doc, principal, attempt)
    if refused:
        return refused
    if not _holds(doc, principal, attempt=attempt, token=token):
        return _refused("claim_changed")
    staged = _staged(doc)
    if rail._business_key(doc) != where or (
        staged.get("container"), staged.get("id"), staged.get("owner"), staged.get("token")
    ) != (*where, token):
        return _refused("stage_mismatch")
    if staged.get("stage") != stage or (stage == PROVEN and staged.get("proof") != proof):
        return _refused("stage_changed", current=str(staged.get("stage") or ""))
    return None


def _purchase_identity(row: Any, where: Where) -> dict[str, Any] | None:
    """What the row at the key names, when it is a genuine order or booking: confirmed, at exactly
    this key and owner, naming the approval that bought it, its reference and the cart or trip it
    was bought for — and, as found, how it says it was paid. ``None`` for anything else: a row
    that cannot be read as a purchase is never taken for one."""
    container, record_id, owner = where
    fields = PURCHASE_FIELDS.get(container)
    if fields is None or not isinstance(row, dict) or fence.is_fence(row):
        return None
    if row.get("id") != record_id or row.get("userId") != owner or row.get("status") != "confirmed":
        return None
    reference_field, bought_field = fields
    named = {"confirmationId": row.get("confirmationId"), "reference": row.get(reference_field),
             "bought": row.get(bought_field)}
    if not all(isinstance(value, str) and value for value in named.values()):
        return None
    paid = row.get("payment") if isinstance(row.get("payment"), dict) else {}
    refs = paid.get("references") if isinstance(paid.get("references"), dict) else {}
    return {**named, "payment": {"provider": paid.get("provider"), "simulated": paid.get("simulated"),
                                 "status": paid.get("status"), "ledger": refs.get("ledger"),
                                 "attempt": refs.get("attempt")}}


def _binding(doc: dict[str, Any], identity: dict[str, Any], where: Where, attempt: int) -> dict[str, list[str]]:
    """How the purchase at the key binds to this payment: the bindings it lacks (``missing``) and
    those it contradicts (``differs``). It is this payment's purchase when, and only when, both
    are empty.

    Each binding is read from the row and from the payment record — the authority for the
    payment, read after the key — and must be present on both sides and equal:

    - the approval: the row's ``confirmationId``; the record's kept ``confirmationId``, else
      its ``holdId``;
    - the reference, and the cart or trip: the row's; those the record kept for this attempt
      (``recovery``, which every checkout and booking writes before anything is sent);
    - the rail: the row's ``payment.provider``, with ``payment.simulated`` false; the record's
      ``provider``;
    - the payment record: the row's ``payment.references.ledger``; the record's ``id``;
    - the attempt: the row's ``payment.references.attempt``; the attempt the claim is for;
    - the payment's state: the row's ``payment.status``, "authorized" — what every writer here
      writes on an order or booking, and the record's own state, required authorized before
      every stage.

    An absent value binds nothing: it is never a wildcard, on either side. No earlier form is
    accepted — a row whose writer named no record or attempt, or a record that kept no reference
    or cart or trip, does not prove this attempt's purchase. Nor is a row's description of its
    payment reconciled from the record: no writer here describes an order's payment as anything
    but authorized, so a row that does is not provably one of theirs."""
    recovery = doc.get("recovery") if isinstance(doc.get("recovery"), dict) else {}
    reference_field, bought_field = PURCHASE_FIELDS[where[0]]
    paid = identity["payment"]
    pairs = (
        ("approval", identity["confirmationId"],
         recovery.get("confirmationId") or (doc.get("purchase") or {}).get("holdId")),
        ("reference", identity["reference"], recovery.get(reference_field)),
        ("cart or trip", identity["bought"], recovery.get(bought_field)),
        ("rail", paid["provider"], doc.get("provider")),
        ("payment record", paid["ledger"], doc.get("id")),
        ("attempt", paid["attempt"], str(attempt)),
        ("payment state", paid["status"], "authorized"),
    )
    missing: list[str] = []
    differs: list[str] = []
    for name, found, expected in pairs:
        if found in (None, "") or expected in (None, ""):
            missing.append(name)
        elif not isinstance(found, str) or found != str(expected):
            differs.append(name)
    if paid["simulated"] is None:
        missing.append("simulated")
    elif paid["simulated"] is not False:
        differs.append("simulated")
    return {"missing": missing, "differs": differs}


async def start(rail: Any, business_ref: str, *, attempt: int, take_over: str = "") -> dict[str, Any]:
    """Begin fencing the order or booking key of ``business_ref`` for ``attempt``, under a claim
    taken now.

    A claim a writer holds for the attempt — inserting, or uncertain after an ambiguous insert —
    is taken over only when ``take_over`` names its token: the caller says which claim it means,
    and one that changed since is refused, not taken. A claim another call of this producer holds
    is continued with :func:`resume`, never taken over; a recorded claim means the order is on
    file. ``attempt`` must name an attempt exactly (``fence.attempt_number``), and so must the
    record's and any claim's; otherwise the call is refused and nothing is written. Returns the
    stage reached and, while it can still go on, the token to resume with.
    """
    refused = _offline_refusal()
    if refused:
        return refused
    principal, refused = _caller(rail)
    if refused:
        return refused
    named = fence.attempt_number(attempt)
    if named is None:
        return _refused("attempt_invalid")
    attempt = named
    for _ in range(_ROUNDS):
        try:
            doc = await ledger.read(business_ref, principal.user_id)
        except Exception:  # noqa: BLE001 - not read, so nothing is decided
            logger.warning("fence producer: the payment record could not be read", exc_info=True)
            return _refused("record_unreadable")
        refused = _record_refusal(rail, doc, principal, attempt)
        if refused:
            return refused
        held = _held(doc)
        took_over: dict[str, Any] | None = None
        claimed = fence.attempt_number(held.get("attempt"))
        if held and claimed is None:
            return _refused("claim_attempt_invalid")
        if held and claimed == attempt:
            state = held.get("state")
            if held.get("by") == BY:
                return _refused("fence_in_progress")
            if state == "recorded":
                return _refused("order_recorded")
            if state in ("inserting", "uncertain"):
                if not take_over:
                    return _refused("claim_held")
                if str(held.get("token") or "") != take_over:
                    return _refused("claim_changed")
                took_over = {k: held.get(k) for k in ("state", "token", "by", "claimedAt")}
            elif state != "released":
                return _refused("claim_state_unknown")
            elif take_over:
                return _refused("claim_changed")
        elif take_over:
            return _refused("claim_changed")
        where = rail._business_key(doc)
        token = uuid.uuid4().hex
        claim: dict[str, Any] = {
            "state": "inserting", "attempt": attempt, "token": token, "by": BY, "claimedAt": rail._clock(),
            "transaction": rail._authorized_transaction(ledger.Claim(doc)),
            "fence": {"stage": CREATING, "container": where[0], "id": where[1], "owner": where[2],
                      "attempt": attempt, "token": token, "at": rail._clock()},
        }
        if took_over:
            claim["tookOver"] = took_over
        try:
            await ledger.transition(doc, finalization=claim)
        except store.PreconditionFailed:
            continue  # the record moved: decide again from what it is now
        except Exception:  # noqa: BLE001 - the claim may or may not be stored, and nothing was created
            logger.warning("fence producer: the claim's write did not answer", exc_info=True)
            return _uncertain("claim_unrecorded", token)
        return await _fence(rail, business_ref, principal, where, attempt=attempt, token=token)
    return _refused("contended")


async def resume(rail: Any, business_ref: str, *, attempt: int, token: str) -> dict[str, Any]:
    """Continue an earlier :func:`start` under the claim it took, by its token.

    Only that exact claim, still held, for the same attempt and key, at the stage it recorded;
    anything else is refused. ``creating``: the same fence is created again — insert-if-absent, so
    a fence that already landed is found, not duplicated — and the key is read and decided as
    before. ``proven``: the fence is read back and checked again, and reported proven only while
    the claim is still this producer's; nothing is written unless it no longer stands as proven. A
    finished stage is reported, not repeated. ``attempt`` must name an attempt exactly
    (``fence.attempt_number``); otherwise the call is refused and nothing is read or written.
    """
    refused = _offline_refusal()
    if refused:
        return refused
    principal, refused = _caller(rail)
    if refused:
        return refused
    named = fence.attempt_number(attempt)
    if named is None:
        return _refused("attempt_invalid")
    attempt = named
    try:
        doc = await ledger.read(business_ref, principal.user_id)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence producer: the payment record could not be read", exc_info=True)
        return _uncertain("record_unreadable", token)
    held = _held(doc)
    staged = _staged(doc)
    if (not token or held.get("token") != token or held.get("by") != BY
            or fence.attempt_number(held.get("attempt")) != attempt):
        return _refused("claim_changed")
    if held.get("state") == "recorded":
        return _refused("order_recorded")
    refused = _record_refusal(rail, doc, principal, attempt)
    if refused:
        return refused
    if not _holds(doc, principal, attempt=attempt, token=token):
        return _refused("claim_changed")
    where = rail._business_key(doc)
    if (staged.get("container"), staged.get("id"), staged.get("owner"), staged.get("token")) != (*where, token):
        return _refused("stage_mismatch")
    stage = staged.get("stage")
    if stage == CREATING:
        return await _fence(rail, business_ref, principal, where, attempt=attempt, token=token)
    if stage == PROVEN:
        return await _check_proven(rail, business_ref, principal, where, attempt=attempt, token=token,
                                   proof=staged.get("proof"))
    if stage in FINISHED:
        return _refused("finished", finished=stage)
    return _refused("stage_unknown")


async def _fence(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *,
    attempt: int, token: str,
) -> dict[str, Any]:
    """Send the fence's create once, read the key, and record what the store says is there."""
    container, record_id, owner = where
    document = fence.fence_document(container=container, purchase=record_id, owner=owner, attempt=attempt,
                                    token=token, created_at=rail._clock())
    created: bool | None
    try:
        created = await store.create(container, document)
    except Exception:  # noqa: BLE001 - the reply is lost: the create may have landed, or may land later
        logger.warning("fence producer: the fence's create did not answer", exc_info=True)
        created = None
    decide = {"where": where, "attempt": attempt, "token": token, "expect": CREATING}
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence producer: the key could not be read", exc_info=True)
        return await _unknown(rail, business_ref, principal, reason="key_unreadable", created=created, **decide)
    if row is None:
        if created is True:
            return await _record(rail, business_ref, principal, stage=FENCE_VANISHED, **decide)
        return await _unknown(rail, business_ref, principal, reason="key_absent", created=created, **decide)
    if fence.is_fence(row):
        proof = fence.release_proof(row)
        if proof is not None and fence.proves_release(proof, row, container=container, purchase=record_id,
                                                      owner=owner, attempt=attempt, token=token):
            return await _record(rail, business_ref, principal, stage=PROVEN, proof=proof, **decide)
        return await _record(rail, business_ref, principal, stage=FENCE_MISMATCH,
                             found=fence.provenance(row) or "malformed", **decide)
    return await _record(rail, business_ref, principal, stage=_OCCUPIED,
                         identity=_purchase_identity(row, where), **decide)


async def _check_proven(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *,
    attempt: int, token: str, proof: Any,
) -> dict[str, Any]:
    """Read a proven fence back and check its proof again: it must still stand as it was, and the
    claim must still be this producer's when that is reported."""
    container, record_id, owner = where
    decide = {"where": where, "attempt": attempt, "token": token, "expect": PROVEN, "expect_proof": proof}
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence producer: the key could not be read", exc_info=True)
        return await _unknown(rail, business_ref, principal, reason="key_unreadable", **decide)
    if not fence.proves_release(proof, row, container=container, purchase=record_id, owner=owner,
                                attempt=attempt, token=token):
        if row is None:
            return await _record(rail, business_ref, principal, stage=FENCE_VANISHED, **decide)
        return await _record(rail, business_ref, principal, stage=FENCE_MISMATCH,
                             found=fence.provenance(row) or "malformed", **decide)
    # The fence stands. Whether this producer may still say so is for the claim as it is now, read
    # after the key: one taken over while the key was read is no longer this producer's, and its
    # proof is not vouched for.
    try:
        doc = await ledger.read(business_ref, principal.user_id)
    except Exception:  # noqa: BLE001 - not read, so nothing is vouched for
        logger.warning("fence producer: the payment record could not be read", exc_info=True)
        return _uncertain("record_unreadable", token, found=PROVEN)
    refused = _authority_refusal(rail, doc, principal, where, attempt=attempt, token=token, stage=PROVEN,
                                 proof=proof)
    if refused:
        return {**refused, "found": PROVEN}
    return {"stage": PROVEN, "token": token, "proof": proof}


async def _unknown(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, *, where: Where,
    attempt: int, token: str, expect: str, reason: str, expect_proof: Any = None, **extra: Any,
) -> dict[str, Any]:
    """An outcome that is not known, reported with the token to resume under, but only while the
    claim is still this producer's: read again after the await that left it unknown, a claim that
    was taken over or moved is refused instead, so no token is handed back for authority already
    gone. A record that cannot be read leaves the outcome unknown, as it was."""
    try:
        doc = await ledger.read(business_ref, principal.user_id)
    except Exception:  # noqa: BLE001 - not read: still unknown, and nothing is decided on it
        logger.warning("fence producer: the payment record could not be read", exc_info=True)
        return _uncertain(reason, token, **extra)
    refused = _authority_refusal(rail, doc, principal, where, attempt=attempt, token=token, stage=expect,
                                 proof=expect_proof)
    if refused:
        return {**refused, "found": reason}
    return _uncertain(reason, token, **extra)


async def _record(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, *, where: Where,
    attempt: int, token: str, expect: str, stage: str, expect_proof: Any = None, identity: Any = None,
    **found: Any,
) -> dict[str, Any]:
    """Record ``stage`` under this producer's claim, conditional on the version read, and report
    it.

    The payment record is read again first, after the await that found the stage: nothing is
    recorded unless it is still one this producer may act on and the claim is still its own, at
    the stage this call began from (``expect``). A claim that changed records nothing, and a
    stage another call already moved on is never written over. A record that cannot be read or
    written leaves the stage to be found again by a later call.

    A row at the key that is not a fence is decided here, against the record as it is now: this
    payment's own order or booking, bound to this record and attempt by every binding
    (``purchase_on_file``); a genuine one that is not so bound (``purchase_conflict``, with the
    bindings it lacked or contradicted kept on the claim); or a row that is not a genuine purchase
    at all (``occupant_unrecognized``), which is never recorded as a purchase and names none."""
    for _ in range(_ROUNDS):
        try:
            doc = await ledger.read(business_ref, principal.user_id)
        except Exception:  # noqa: BLE001 - not read, so not recorded
            logger.warning("fence producer: the payment record could not be read", exc_info=True)
            return _uncertain("record_unreadable", token, found=stage)
        refused = _authority_refusal(rail, doc, principal, where, attempt=attempt, token=token, stage=expect,
                                     proof=expect_proof)
        if refused:
            return {**refused, "found": stage}
        resolved, detail, kept = stage, dict(found), {}
        if stage == _OCCUPIED:
            if identity is None:
                resolved = OCCUPANT_UNRECOGNIZED
            else:
                binding = _binding(doc, identity, where, attempt)
                bound = not binding["missing"] and not binding["differs"]
                resolved = PURCHASE_ON_FILE if bound else PURCHASE_CONFLICT
                detail["purchase"] = {"confirmationId": identity["confirmationId"], "reference": identity["reference"]}
                if not bound:
                    kept["binding"] = binding  # what a follow-up needs: which bindings were absent or other
        held = _held(doc)
        ended = {**held, "fence": {**_staged(doc), **detail, **kept, "stage": resolved, "at": rail._clock()}}
        if resolved == PURCHASE_ON_FILE:
            ended.update(state="recorded", recordedAt=rail._clock(), recordedBy=token)
        try:
            await ledger.transition(doc, finalization=ended)
        except store.PreconditionFailed:
            continue
        except Exception:  # noqa: BLE001 - the stage may or may not be stored
            logger.warning("fence producer: the stage's write did not answer", exc_info=True)
            return _uncertain("record_unrecorded", token, found=resolved)
        result: dict[str, Any] = {"stage": resolved, **detail}
        if resolved == PROVEN:
            result["token"] = token
        return result
    return _uncertain("contended", token, found=stage)
