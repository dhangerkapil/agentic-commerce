"""The fence producer: closes one purchase's order or booking key for good, under the exact
finalization claim it holds, and derives a release proof from what the store returns.

docs/13, "Releasing an authorization after an ambiguous write", steps 1 to 3, and the readback
step 4 relies on. In this build it is offline-only and reachable from nowhere in the
application: no route, planner, tool, provider flow or scheduler imports it, no setting turns it
on, and it refuses to run against a durable store (:data:`OFFLINE_ONLY`). It never sends
anything to Visa or to the processor, never gives a claim back and never reverses. A release
stays gated by ``provider.RELEASE_PROOFS``, which is empty, and a claim that took over another is
never given back (``VisaSandboxProvider.finish_finalization``).

A call is bounded. :func:`start` takes the claim — fresh, or by taking over exactly the claim its
caller names — and records the stage it is about to reach in that same conditional write. It
then sends one insert-if-absent create of the fence, reads the key once, and records what it
found. :func:`resume` continues under the token an earlier call took, after a lost reply or a
restart: it sends the same create again, which can never write a second fence, and decides the
same way, or checks a proven fence again. It decides only from what the store says about the key:

- its own fence, read back with its full provenance — container, key, owner, attempt and claim
  token — at a version and never expiring: ``proven``, with the proof recorded;
- this payment's order or booking: ``purchase_on_file``, recorded as such, so the money stays
  held and the reversal is refused for good;
- another purchase, a fence with other provenance or a malformed one, or a fence that vanished
  after this producer created it: a finished stage that refuses, and the money stays held;
- nothing at the key after a create that may still land, or a read or a write whose outcome is
  unknown: ``uncertain``, with the claim and the stage kept for a later call. Absence is never
  proof — not after time, a restart or any number of reads.

Every stage is recorded under the producer's own claim, by a write conditional on the version
read; a claim that has changed since — taken over by a writer, or moved to another attempt —
records nothing.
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
FENCE_MISMATCH = "fence_mismatch"
FENCE_VANISHED = "fence_vanished"
#: Stages after which the producer does nothing more for the attempt.
FINISHED = frozenset({PURCHASE_ON_FILE, PURCHASE_CONFLICT, FENCE_MISMATCH, FENCE_VANISHED})
#: A purchase was found at the key; which of the two purchase stages it is depends on the record.
_PURCHASE = "purchase"
#: How many times one call decides again after its conditional write lost to another write.
_ROUNDS = 3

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


def _record_refusal(
    rail: VisaSandboxProvider, doc: dict[str, Any] | None, principal: PaymentPrincipal, attempt: int,
) -> dict[str, Any] | None:
    """Why this payment record is not one this producer may act on now, or ``None``."""
    if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
        return _refused("not_found")
    if int(doc.get("attempt") or 1) != attempt:
        return _refused("attempt_changed", attempt=int(doc.get("attempt") or 1))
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
        and int(held.get("attempt") or 0) == attempt and int(doc.get("attempt") or 1) == attempt
    )


def _paid_for(doc: dict[str, Any], purchase: dict[str, Any]) -> bool:
    """Whether the purchase found at the key is the one this payment paid for: it names the
    confirmation the payment's own record was made for."""
    recovery = doc.get("recovery") if isinstance(doc.get("recovery"), dict) else {}
    expected = str(recovery.get("confirmationId") or (doc.get("purchase") or {}).get("holdId") or "")
    return bool(expected) and purchase.get("confirmationId") == expected


async def start(rail: Any, business_ref: str, *, attempt: int, take_over: str = "") -> dict[str, Any]:
    """Begin fencing the order or booking key of ``business_ref`` for ``attempt``, under a claim
    taken now.

    A claim a writer holds for the attempt — inserting, or uncertain after an ambiguous insert —
    is taken over only when ``take_over`` names its token: the caller says which claim it means,
    and one that changed since is refused, not taken. A claim another call of this producer holds
    is continued with :func:`resume`, never taken over; a recorded claim means the order is on
    file. Returns the stage reached and, while it can still go on, the token to resume with.
    """
    refused = _offline_refusal()
    if refused:
        return refused
    principal, refused = _caller(rail)
    if refused:
        return refused
    attempt = int(attempt)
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
        if held and int(held.get("attempt") or 0) == attempt:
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
    before. ``proven``: the fence is read back and checked again; nothing is written unless it no
    longer stands as proven. A finished stage is reported, not repeated.
    """
    refused = _offline_refusal()
    if refused:
        return refused
    principal, refused = _caller(rail)
    if refused:
        return refused
    attempt = int(attempt)
    try:
        doc = await ledger.read(business_ref, principal.user_id)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence producer: the payment record could not be read", exc_info=True)
        return _uncertain("record_unreadable", token)
    held = _held(doc)
    staged = held.get("fence") if isinstance(held.get("fence"), dict) else {}
    if not token or held.get("token") != token or held.get("by") != BY or int(held.get("attempt") or 0) != attempt:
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
    created: bool | None
    try:
        created = await store.create(container, fence.fence_document(
            container=container, purchase=record_id, owner=owner, attempt=attempt, token=token,
            created_at=rail._clock()))
    except Exception:  # noqa: BLE001 - the reply is lost: the create may have landed, or may land later
        logger.warning("fence producer: the fence's create did not answer", exc_info=True)
        created = None
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence producer: the key could not be read", exc_info=True)
        return _uncertain("key_unreadable", token, created=created)
    if row is None:
        if created is True:
            return await _record(rail, business_ref, principal, attempt=attempt, token=token, stage=FENCE_VANISHED)
        return _uncertain("key_absent", token, created=created)
    if fence.is_fence(row):
        proof = fence.release_proof(row)
        if proof is not None and fence.proves_release(proof, row, container=container, purchase=record_id,
                                                      owner=owner, attempt=attempt, token=token):
            return await _record(rail, business_ref, principal, attempt=attempt, token=token, stage=PROVEN,
                                 proof=proof)
        return await _record(rail, business_ref, principal, attempt=attempt, token=token, stage=FENCE_MISMATCH,
                             found=fence.provenance(row) or "malformed")
    return await _record(rail, business_ref, principal, attempt=attempt, token=token, stage=_PURCHASE, purchase={
        "confirmationId": str(row.get("confirmationId") or ""),
        "reference": str(row.get("orderReference") or row.get("bookingReference") or ""),
    })


async def _check_proven(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *,
    attempt: int, token: str, proof: Any,
) -> dict[str, Any]:
    """Read a proven fence back and check its proof again: it must still stand as it was."""
    container, record_id, owner = where
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence producer: the key could not be read", exc_info=True)
        return _uncertain("key_unreadable", token)
    if fence.proves_release(proof, row, container=container, purchase=record_id, owner=owner,
                            attempt=attempt, token=token):
        return {"stage": PROVEN, "token": token, "proof": proof}
    if row is None:
        return await _record(rail, business_ref, principal, attempt=attempt, token=token, stage=FENCE_VANISHED)
    return await _record(rail, business_ref, principal, attempt=attempt, token=token, stage=FENCE_MISMATCH,
                         found=fence.provenance(row) or "malformed")


async def _record(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, *,
    attempt: int, token: str, stage: str, **found: Any,
) -> dict[str, Any]:
    """Record ``stage`` under this producer's claim, conditional on the version read, and report
    it. A claim that changed since records nothing; a record that cannot be read or written leaves
    the stage to be found again by a later call."""
    for _ in range(_ROUNDS):
        try:
            doc = await ledger.read(business_ref, principal.user_id)
        except Exception:  # noqa: BLE001 - not read, so not recorded
            logger.warning("fence producer: the payment record could not be read", exc_info=True)
            return _uncertain("record_unreadable", token, found=stage)
        if not _holds(doc, principal, attempt=attempt, token=token):
            return _refused("claim_changed", found=stage)
        resolved = stage
        if stage == _PURCHASE:
            resolved = PURCHASE_ON_FILE if _paid_for(doc, found["purchase"]) else PURCHASE_CONFLICT
        held = _held(doc)
        ended = {**held, "fence": {**(held.get("fence") or {}), **found, "stage": resolved, "at": rail._clock()}}
        if resolved == PURCHASE_ON_FILE:
            ended.update(state="recorded", recordedAt=rail._clock(), recordedBy=token)
        try:
            await ledger.transition(doc, finalization=ended)
        except store.PreconditionFailed:
            continue
        except Exception:  # noqa: BLE001 - the stage may or may not be stored
            logger.warning("fence producer: the stage's write did not answer", exc_info=True)
            return _uncertain("record_unrecorded", token, found=resolved)
        result: dict[str, Any] = {"stage": resolved, **found}
        if resolved == PROVEN:
            result["token"] = token
        return result
    return _uncertain("contended", token, found=stage)
