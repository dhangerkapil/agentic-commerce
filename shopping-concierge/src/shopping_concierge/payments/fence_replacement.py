"""Replacing an earlier attempt's fence with a later attempt's purchase: offline only, and reachable from
nowhere in the application.

docs/13 (not published), "Releasing an authorization after an ambiguous write", (c). A fence holds its purchase's
order or booking key for good. Once the attempt it fenced was given back on its proof and reversed, the purchase may
be paid for again, and that later attempt's order or booking can then take the key only by replacing the
fence: never by deleting it and inserting, which would leave the key empty and let a delayed insert of the
earlier attempt land.

:func:`replace` does that one thing, under the later attempt's own finalization claim, named by its token,
and nothing else. It takes, takes over and gives back no claim; creates and advances no attempt; redeems no
approval and prepares no hold; reads no credential and sends nothing to Visa or to the processor; and
reverses nothing. Like the producer (``fence_producer``) it refuses a durable store (:data:`OFFLINE_ONLY`),
and no route, planner, tool, provider flow, setting or scheduler reaches it.

It replaces only when all of these hold, each read from the store, never assumed:

- **Authority.** The payment record is the caller's; its current attempt — read exactly
  (``fence.attempt_number``) — is ``attempt``, authorized, with no reversal under way; and its finalization
  claim is held — inserting or uncertain — for that attempt under ``token``.
- **The purchase.** ``purchase`` is the order or booking that attempt's writer would insert: plain JSON, copied
  before anything is awaited — only the copy is checked, written and compared, so a caller changing its own
  object meanwhile changes nothing here; a genuine, confirmed one at exactly this key and owner, bound to this
  payment record and attempt by every binding the producer requires (``fence_producer._binding``); carrying
  every field the record kept for it (``recovery``) as the same JSON value — 1, 1.0 and true are three values
  — and nothing of a fence's or of the store's.
- **The fence.** The row at the key is a complete fence for this container, key and owner, never expiring
  (``ttl`` exactly -1), for an earlier attempt: the one whose claim the record's history shows given back
  on exactly this fence, at this version. No attempt in the history holds money, or may, by the rule that
  let the later attempt open (``ledger.money_may_be_held``). Any lineage the fence already carries is
  complete.

The write is the fence replaced by the purchase, carrying ``fenceLineage`` — the complete provenance of
every earlier fence, the one replaced last — and ``ttl`` -1, conditional on the fence's version (``If-Match``
on its ``_etag``). It is never a delete and a create, never unconditional, never over a purchase, and never
an insert where the key is empty: the key holds the fence until it holds the purchase, so every delayed
insert-if-absent of an earlier attempt still finds it taken. A row carrying lineage is never deleted
(``fence.protects_key``), and it never expires.

The intent — the fence, its version, the lineage and the row — is first recorded on the claim, conditional
on the version of the payment record read before the key was read (stage ``replacing``). The replacement is
then sent once and the key read back. The row exactly as planned — the same JSON, field for field, but the
store's own — is recorded as such, and the claim as recorded (``replaced``). The fence still there at that
version leaves the stage for a later call, which checks the fence again and sends the same conditional
replacement again. An empty key (``fence_vanished``) or anything else (``key_changed``) ends it, with nothing
more written to the key and the money held. A call that does not know how a write ended answers
``uncertain``, never ``replaced``; the same call again — the same attempt, token and purchase — continues
from the stage recorded. After every await the payment record is read again, and nothing is recorded on
authority the call no longer holds: each stage is written conditional on the version read, and only while the
record still names the same key, with the purchase still bound to it exactly as it was checked before the
write — the same checks, against the record as it is now. A record that changed answers ``unrecorded``.

The order or booking and the payment record are separate documents, and no write covers both. The claim may
be taken over between the intent's write and the replacement's, and the replacement can then land while the
claim is someone else's: the call answers ``unrecorded``, with what it found, and records nothing. The
claim's holder finds the order as its own — a writer's insert finds its approval on file — and records it
as any writer does. A takeover drops the stage from the claim (only the claim taken over is kept); the row,
whose lineage names the claim that replaced the fence, says what landed.
"""

from __future__ import annotations

import copy
import json
import logging
from typing import Any

from .. import store
from . import fence, ledger
# The producer's own rule for "this payment's purchase": the same rule, never a copy of it.
from .fence_producer import _binding, _purchase_identity
from .principal import PaymentPrincipal, same_owner
from .provider import PaymentRefusal, VisaSandboxProvider

logger = logging.getLogger(__name__)

#: Refuse to run against a durable store. Running this against Cosmos DB is a reviewed code change,
#: never a setting.
OFFLINE_ONLY = True
#: The stages recorded in the claim's ``replacement`` record.
REPLACING = "replacing"
REPLACED = "replaced"
FENCE_VANISHED = "fence_vanished"
KEY_CHANGED = "key_changed"
#: Stages after which nothing more is done for the attempt.
FINISHED = frozenset({REPLACED, FENCE_VANISHED, KEY_CHANGED})
#: The claim states a replacement acts under: held, neither recorded nor given back.
HELD = frozenset({"inserting", "uncertain"})
#: How many times one call decides again after its conditional write lost to another write.
_ROUNDS = 3

Where = tuple[str, str, str]


def _refused(reason: str, **extra: Any) -> dict[str, Any]:
    """Nothing written by this call: not to the record, not to the key."""
    return {"stage": "refused", "reason": reason, **extra}


def _uncertain(reason: str, **extra: Any) -> dict[str, Any]:
    """A write's outcome not known, the claim and its stage still this call's: the same call again continues."""
    return {"stage": "uncertain", "reason": reason, **extra}


def _unrecorded(refused: dict[str, Any], **found: Any) -> dict[str, Any]:
    """What this call found, not recorded by it: the claim, or its stage, is no longer this call's."""
    return {**refused, "stage": "unrecorded", **found}


def _offline_refusal() -> dict[str, Any] | None:
    if OFFLINE_ONLY and getattr(store.backend(), "durable", True):
        return _refused("offline_only")
    return None


def _held(doc: dict[str, Any] | None) -> dict[str, Any]:
    raw = (doc or {}).get("finalization")
    return raw if isinstance(raw, dict) else {}


def _staged(doc: dict[str, Any] | None) -> dict[str, Any]:
    raw = _held(doc).get("replacement")
    return raw if isinstance(raw, dict) else {}


def _word(record: dict[str, Any], name: str) -> str:
    """A state or stage as written, or "" when what is written is not one."""
    value = record.get(name)
    return value if isinstance(value, str) else ""


#: What :func:`_detached` gives for a value that is not plain JSON.
_UNPLAIN = object()


def _detached(value: Any) -> Any:
    """A copy of ``value`` that nothing outside this call holds, when ``value`` is plain JSON read back as itself;
    otherwise :data:`_UNPLAIN`."""
    try:
        copied = json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        return _UNPLAIN
    return copied if copied == value else _UNPLAIN


def _plain(value: Any) -> bool:
    """Whether ``value`` is plain JSON, read back as itself: keys all text, no NaN or infinity, no tuple."""
    try:
        return json.loads(json.dumps(value, allow_nan=False)) == value
    except (TypeError, ValueError, RecursionError):
        return False


def _digest(value: Any) -> str | None:
    """``value``'s fingerprint as JSON (``ledger.fingerprint``), or ``None`` when it has none."""
    try:
        return ledger.fingerprint(value)
    except (TypeError, ValueError, RecursionError):
        return None


def _same(found: Any, kept: Any) -> bool:
    """Whether two values are the same JSON: 1, 1.0 and true are three values here, not one."""
    digest = _digest(found)
    return digest is not None and digest == _digest(kept)


def _authority_refusal(
    rail: VisaSandboxProvider, doc: dict[str, Any] | None, principal: PaymentPrincipal, *, attempt: int,
    token: str,
) -> dict[str, Any] | None:
    """Why this payment record, and the claim on it, are not ones this call may act under now, or ``None``."""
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
    held = _held(doc)
    if not held:
        return _refused("claim_missing")
    claimed = fence.attempt_number(held.get("attempt"))
    if claimed is None:
        return _refused("claim_attempt_invalid")
    if claimed != attempt or held.get("token") != token:
        return _refused("claim_changed")
    return None


def _purchase_refusal(doc: dict[str, Any], purchase: Any, where: Where, attempt: int) -> dict[str, Any] | None:
    """Why ``purchase`` — the call's own copy (:func:`_detached`) — is not exactly the order or booking this
    attempt paid for, by the record ``doc`` as read, or ``None``."""
    if purchase is _UNPLAIN:
        return _refused("purchase_malformed")
    if not isinstance(purchase, dict) or not purchase:
        return _refused("purchase_unrecognized")
    if fence.is_fence(purchase) or fence.LINEAGE in purchase or any(key.startswith("_") for key in purchase):
        return _refused("purchase_malformed")
    identity = _purchase_identity(purchase, where)
    if identity is None:
        return _refused("purchase_unrecognized")
    binding = _binding(doc, identity, where, attempt)
    if binding["missing"] or binding["differs"]:
        return _refused("purchase_unbound", binding=binding)
    # Bound, so the record kept a reference and a cart or trip for this attempt: never an empty ``recovery``.
    kept = doc.get("recovery") if isinstance(doc.get("recovery"), dict) else {}
    differs = sorted(str(k) for k, v in kept.items() if k not in purchase or not _same(purchase[k], v))
    if differs:
        return _refused("purchase_mismatch", fields=differs)
    return None


def _lineage_entry(entry: Any, where: Where) -> tuple[int, int] | None:
    """The attempt one lineage entry's fence fenced, and the later attempt it was replaced under, when the
    entry is complete for this key: the fence's provenance, the version replaced, and the claim it was
    replaced under."""
    if not isinstance(entry, dict):
        return None
    raw, by = entry.get("fence"), entry.get("replacedBy")
    if not isinstance(raw, dict) or not isinstance(by, dict):
        return None
    fenced, replaced_by = fence.attempt_number(raw.get("attempt")), fence.attempt_number(by.get("attempt"))
    if fenced is None or replaced_by is None or replaced_by <= fenced:
        return None
    if (raw.get("container"), raw.get("purchase"), raw.get("owner")) != where:
        return None
    if not all(isinstance(v, str) and v for v in (raw.get("token"), entry.get("etag"), by.get("token"))):
        return None
    return fenced, replaced_by


def _prior_lineage(row: dict[str, Any], where: Where, *, below: int) -> list[Any] | None:
    """The lineage a fence already carries: ``[]`` when it carries none; ``None`` when what it carries is not
    complete lineage — plain JSON, every entry complete, in order, none overlapping the next, each replaced
    no later than the fence's own attempt. Lineage that is not complete is never dropped: the fence is not
    replaced."""
    if fence.LINEAGE not in row:
        return []
    raw = row.get(fence.LINEAGE)
    if not isinstance(raw, list) or not raw or not _plain(raw):
        return None
    floor = 1
    for entry in raw:
        found = _lineage_entry(entry, where)
        if found is None or found[0] < floor or found[1] > below:
            return None
        floor = found[1]
    return copy.deepcopy(raw)


def _may_hold(entry: Any) -> bool:
    """Whether an earlier attempt shows money held, or possibly held, by the ledger's own rule — the rule
    that let the later attempt open. An entry that rule cannot read may."""
    if not isinstance(entry, dict):
        return True
    try:
        return ledger.money_may_be_held(entry)
    except Exception:  # noqa: BLE001 - not read, so it may
        return True


def _release_refusal(doc: dict[str, Any], found: dict[str, Any], etag: str) -> dict[str, Any] | None:
    """Why the fence ``found``, at version ``etag``, is not one the record's history shows its attempt given
    back on — at this version — with no earlier attempt holding money, or ``None``. Only so can a later
    attempt follow a fenced one."""
    history = doc.get("history") if doc.get("history") is not None else []
    if not isinstance(history, list):
        return _refused("history_malformed", found=found)
    if any(_may_hold(entry) for entry in history):
        return _refused("earlier_money_held", found=found)
    entries = [e for e in history if fence.attempt_number(e.get("attempt")) == found["attempt"]]
    if len(entries) != 1:
        return _refused("fence_unreleased", found=found)
    released = entries[0].get("finalization") if isinstance(entries[0].get("finalization"), dict) else {}
    proof = released.get("releaseProof") if isinstance(released.get("releaseProof"), dict) else {}
    named = (proof.get("container"), proof.get("id"), proof.get("owner"), proof.get("token"))
    if (released.get("state") != "released" or released.get("token") != found["token"]
            or fence.attempt_number(released.get("attempt")) != found["attempt"]
            or proof.get("kind") != fence.PROOF_KIND
            or named != (found["container"], found["purchase"], found["owner"], found["token"])
            or fence.attempt_number(proof.get("attempt")) != found["attempt"]):
        return _refused("fence_unreleased", found=found)
    if proof.get("etag") != etag:
        return _refused("fence_changed", found=found)
    return None


def _fence_refusal(
    doc: dict[str, Any], row: dict[str, Any], where: Where, *, attempt: int, token: str,
) -> tuple[dict[str, Any] | None, list[Any]]:
    """Why ``row`` is not an exact, complete fence of an earlier attempt that this attempt may replace — or
    the lineage the replacement carries."""
    found = fence.provenance(row)
    etag = row.get("_etag")
    if found is None or not isinstance(etag, str) or not etag or not _plain(row[fence.FENCE]):
        return _refused("fence_malformed"), []
    if (found["container"], found["purchase"], found["owner"]) != where:
        return _refused("fence_foreign", found=found), []
    ttl = row.get("ttl")
    if type(ttl) is not int or ttl != fence.NEVER_EXPIRES:
        return _refused("fence_expiring", found=found), []
    if found["attempt"] >= attempt:
        return _refused("fence_not_older", found=found), []
    prior = _prior_lineage(row, where, below=found["attempt"])
    if prior is None:
        return _refused("lineage_malformed", found=found), []
    refused = _release_refusal(doc, found, etag)
    if refused:
        return refused, []
    entry = {"fence": copy.deepcopy(row[fence.FENCE]), "etag": etag, "replacedBy": {"attempt": attempt, "token": token}}
    return None, [*prior, entry]


def _planned(purchase: dict[str, Any], lineage: list[Any]) -> dict[str, Any]:
    """The row that replaces the fence: the purchase, never expiring, carrying the lineage."""
    return {**copy.deepcopy(purchase), "ttl": fence.NEVER_EXPIRES, fence.LINEAGE: copy.deepcopy(lineage)}


def _is_planned(row: Any, planned: dict[str, Any]) -> bool:
    """Whether the row read back is the replacement planned: every field but the store's own the same JSON as
    planned — the lineage naming this claim and the fence's version among them."""
    if not isinstance(row, dict) or not all(isinstance(k, str) for k in row):
        return False
    found = _digest({k: v for k, v in row.items() if not k.startswith("_")})
    return found is not None and found == _digest(planned)


def _same_replacement(staged: dict[str, Any], where: Where, planned: dict[str, Any] | None) -> bool:
    """Whether ``staged`` is the stage of the replacement of this key by the row ``planned``."""
    return (planned is not None and (staged.get("container"), staged.get("id"), staged.get("owner")) == where
            and staged.get("row") == _digest(planned))


def _recorded_by_this(
    rail: VisaSandboxProvider, doc: dict[str, Any] | None, principal: PaymentPrincipal, where: Where, *,
    attempt: int, token: str, planned: dict[str, Any] | None,
) -> bool:
    """Whether the claim, still this call's, is recorded by this very replacement: by this claim's token, at
    this key, for the row ``planned``."""
    staged = _staged(doc)
    return (_authority_refusal(rail, doc, principal, attempt=attempt, token=token) is None
            and _word(_held(doc), "state") == "recorded" and staged.get("stage") == REPLACED
            and staged.get("token") == token and _same_replacement(staged, where, planned))


def _replaced(staged: dict[str, Any]) -> dict[str, Any]:
    return {"stage": REPLACED, "purchase": staged.get("purchase"), "lineage": staged.get("lineage"),
            "rowEtag": staged.get("rowEtag")}


def _described(row: Any) -> Any:
    """What a key holds, for the record: a fence's provenance, a purchase's approval, or "malformed"."""
    if fence.is_fence(row):
        return fence.provenance(row) or "malformed"
    if isinstance(row, dict):
        approval = row.get("confirmationId")
        return {"purchase": approval if isinstance(approval, str) else "", "lineage": bool(row.get(fence.LINEAGE))}
    return "malformed"


async def replace(rail: Any, business_ref: str, *, attempt: Any, token: Any, purchase: Any) -> dict[str, Any]:
    """Replace the earlier attempt's fence at ``business_ref``'s key with ``purchase`` — the order or booking
    ``attempt`` paid for — under that attempt's finalization claim ``token``.

    The first call records the intent on the claim and sends the conditional replacement; a call that finds
    it recorded continues: it reads the key back and records what is there, checking the fence again and
    sending the same replacement again only while the fence is still there at the version recorded. The
    purchase is copied before anything is awaited, and only that copy is used. Returns the stage reached:

    - ``replaced``: the key holds the purchase exactly as planned, and the claim is recorded by it — with the
      purchase's approval and reference, the lineage, and the row's version;
    - ``fence_vanished`` or ``key_changed``: recorded as the end of the replacement — nothing more is written
      to the key, and the money stays held;
    - ``refused``, with the reason: this call wrote nothing, to the record or to the key;
    - ``uncertain``, with the reason: a write's outcome is not known, and the claim and its stage are still
      this call's — the same call again continues;
    - ``unrecorded``, with the reason and what was ``found``: the claim, or its stage, is no longer this
      call's, so it records nothing and writes nothing more — the claim's holder decides.
    """
    # Copied before anything is awaited: only this copy is checked, written and compared from here on.
    purchase = _detached(purchase)
    refused = _offline_refusal()
    if refused:
        return refused
    if not isinstance(rail, VisaSandboxProvider):
        return _refused("rail_not_visa")
    try:
        principal = rail._principal()
    except PaymentRefusal as refusal:
        return _refused(refusal.code)
    named = fence.attempt_number(attempt)
    if named is None:
        return _refused("attempt_invalid")
    if not isinstance(token, str) or not token:
        return _refused("claim_missing")
    for _ in range(_ROUNDS):
        try:
            doc = await ledger.read(business_ref, principal.user_id)
        except Exception:  # noqa: BLE001 - not read, so nothing is decided
            logger.warning("fence replacement: the payment record could not be read", exc_info=True)
            return _refused("record_unreadable")
        refused = _authority_refusal(rail, doc, principal, attempt=named, token=token)
        if refused:
            return refused
        where = rail._business_key(doc)
        if where is None:
            return _refused("business_key_unknown")
        held, staged = _held(doc), _staged(doc)
        state = _word(held, "state")
        if state == "recorded":
            # Recorded: by this replacement — reported as recorded, nothing read or written again — or by a
            # writer whose order is on file, which is never replaced.
            if staged.get("stage") != REPLACED or staged.get("token") != token:
                return _refused("order_recorded")
            lineage = staged.get("lineage")
            planned = _planned(purchase, lineage) if isinstance(lineage, list) and isinstance(purchase, dict) else None
            if _recorded_by_this(rail, doc, principal, where, attempt=named, token=token, planned=planned):
                return _replaced(staged)
            return _refused("purchase_changed")
        if state == "released":
            return _refused("claim_released")
        if state not in HELD:
            return _refused("claim_state_unknown")
        if "replacement" in held and not staged:
            return _refused("stage_unknown")  # a stage that is not one is never written over
        refused = _purchase_refusal(doc, purchase, where, named)
        if refused:
            return refused
        step = _continue if staged else _begin
        outcome = await step(rail, business_ref, principal, doc, where, attempt=named, token=token, purchase=purchase)
        if outcome is not None:
            return outcome
    return _refused("contended")


async def _begin(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, doc: dict[str, Any], where: Where,
    *, attempt: int, token: str, purchase: dict[str, Any],
) -> dict[str, Any] | None:
    """Read the key, check its fence, record the intent conditional on ``doc``'s version, and send. ``None``
    when the record moved meanwhile, to be decided again."""
    container, record_id, owner = where
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, and nothing was written
        logger.warning("fence replacement: the key could not be read", exc_info=True)
        return _refused("key_unreadable")
    if row is None:
        return _refused("key_absent")  # an empty key is never a place to insert
    if not fence.is_fence(row):
        return _refused("key_occupied", found=_described(row))  # never written over
    refused, lineage = _fence_refusal(doc, row, where, attempt=attempt, token=token)
    if refused:
        return refused
    planned = _planned(purchase, lineage)
    identity = _purchase_identity(purchase, where) or {}
    stage = {"stage": REPLACING, "container": container, "id": record_id, "owner": owner, "attempt": attempt,
             "token": token, "fence": fence.provenance(row), "fenceEtag": row["_etag"], "lineage": lineage,
             "row": _digest(planned),
             "purchase": {"confirmationId": identity.get("confirmationId"), "reference": identity.get("reference")},
             "at": rail._clock()}
    try:
        await ledger.transition(doc, finalization={**_held(doc), "replacement": stage})
    except store.PreconditionFailed:
        return None  # the record moved while the key was read: decided again from what it is now
    except Exception:  # noqa: BLE001 - the intent may or may not be recorded, and nothing was sent
        logger.warning("fence replacement: the intent's write did not answer", exc_info=True)
        return _uncertain("stage_unrecorded")
    return await _send(rail, business_ref, principal, where, attempt=attempt, token=token, purchase=purchase,
                       planned=planned, etag=row["_etag"])


async def _continue(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, doc: dict[str, Any], where: Where,
    *, attempt: int, token: str, purchase: dict[str, Any],
) -> dict[str, Any] | None:
    """Carry on from the stage an earlier call recorded on the claim."""
    staged = _staged(doc)
    stage = _word(staged, "stage")
    if stage in FINISHED:
        return _refused("finished", finished=stage)
    if stage != REPLACING:
        return _refused("stage_unknown")
    lineage, etag = staged.get("lineage"), staged.get("fenceEtag")
    if ((staged.get("container"), staged.get("id"), staged.get("owner")) != where or staged.get("token") != token
            or fence.attempt_number(staged.get("attempt")) != attempt
            or not isinstance(lineage, list) or not isinstance(etag, str) or not etag):
        return _refused("stage_mismatch")
    planned = _planned(purchase, lineage)
    if _digest(planned) != staged.get("row"):
        return _refused("purchase_changed")  # another purchase than the one this replacement was recorded for
    container, record_id, owner = where
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence replacement: the key could not be read", exc_info=True)
        return await _unknown(rail, business_ref, principal, where, attempt=attempt, token=token, purchase=purchase,
                              planned=planned, reason="key_unreadable")
    if not (fence.is_fence(row) and row.get("_etag") == etag):
        return await _decide(rail, business_ref, principal, where, attempt=attempt, token=token, purchase=purchase,
                             planned=planned, etag=etag, row=row, sent="before")
    # The fence is still there, at the version recorded: the replacement has not landed. It is checked again,
    # as the first call checked it, against the record as it is now; and sent again only on the authority
    # still held now, by a write conditional on the version read before the key was read.
    refused, again = _fence_refusal(doc, row, where, attempt=attempt, token=token)
    if refused:
        return refused
    if _digest(again) != _digest(lineage):
        return _refused("stage_mismatch")
    try:
        await ledger.transition(doc, finalization={**_held(doc), "replacement": {**staged, "resumedAt": rail._clock()}})
    except store.PreconditionFailed:
        return None
    except Exception:  # noqa: BLE001 - nothing was sent
        logger.warning("fence replacement: the continuation's write did not answer", exc_info=True)
        return _uncertain("stage_unrecorded")
    return await _send(rail, business_ref, principal, where, attempt=attempt, token=token, purchase=purchase,
                       planned=planned, etag=etag)


async def _send(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *, attempt: int,
    token: str, purchase: dict[str, Any], planned: dict[str, Any], etag: str,
) -> dict[str, Any]:
    """Send the replacement once, conditional on the fence's version, and decide from the key read back."""
    container, record_id, owner = where
    try:
        await store.upsert(container, planned, if_match=etag)
        sent = "answered"
    except store.PreconditionFailed:
        sent = "refused"  # the fence is not there at that version: changed, replaced or gone
    except Exception:  # noqa: BLE001 - the reply is lost: the replacement may or may not have landed
        logger.warning("fence replacement: the replacement did not answer", exc_info=True)
        sent = "unknown"
    try:
        row = await store.read(container, record_id, owner)
    except Exception:  # noqa: BLE001 - not read, so nothing is decided
        logger.warning("fence replacement: the key could not be read back", exc_info=True)
        return await _unknown(rail, business_ref, principal, where, attempt=attempt, token=token, purchase=purchase,
                              planned=planned, reason="key_unreadable", sent=sent)
    return await _decide(rail, business_ref, principal, where, attempt=attempt, token=token, purchase=purchase,
                         planned=planned, etag=etag, row=row, sent=sent)


async def _decide(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *, attempt: int,
    token: str, purchase: dict[str, Any], planned: dict[str, Any], etag: str, row: Any, sent: str,
) -> dict[str, Any]:
    """Decide from the row read at the key what the replacement did."""
    known = {"rail": rail, "business_ref": business_ref, "principal": principal, "where": where, "attempt": attempt,
             "token": token, "purchase": purchase, "planned": planned}
    if _is_planned(row, planned):
        return await _record(**known, stage=REPLACED, rowEtag=str(row.get("_etag") or ""), sent=sent)
    if row is None:
        return await _record(**known, stage=FENCE_VANISHED, sent=sent)
    if fence.is_fence(row) and row.get("_etag") == etag:
        # Still the fence, at the version the replacement is conditional on: it has not landed, whatever the
        # reply said. The stage stays for a later call to send it again.
        return await _unknown(**known, reason="replace_unconfirmed", sent=sent)
    return await _record(**known, stage=KEY_CHANGED, holds=_described(row), sent=sent)


def _stage_refusal(
    rail: VisaSandboxProvider, doc: dict[str, Any] | None, principal: PaymentPrincipal, where: Where, *,
    attempt: int, token: str, purchase: dict[str, Any], planned: dict[str, Any],
) -> dict[str, Any] | None:
    """Why this call may no longer record anything for its replacement, or ``None``: the record must still be
    one it may act under, naming the same key, with the purchase still bound to it exactly — the checks made
    before the write, made again on the record as it is now — the claim still held under ``token``, and its
    stage the one this call recorded."""
    refused = _authority_refusal(rail, doc, principal, attempt=attempt, token=token)
    if refused:
        return refused
    record = doc or {}  # never empty here: an absent record is refused above
    if rail._business_key(record) != where:
        return _refused("business_key_changed")
    refused = _purchase_refusal(record, purchase, where, attempt)
    if refused:
        return refused
    state = _word(_held(record), "state")
    if state not in HELD:
        return _refused({"recorded": "claim_recorded", "released": "claim_released"}.get(state, "claim_state_unknown"))
    staged = _staged(doc)
    if staged.get("token") != token or not _same_replacement(staged, where, planned):
        return _refused("stage_mismatch")
    if staged.get("stage") != REPLACING:
        return _refused("stage_changed", current=_word(staged, "stage"))
    return None


async def _unknown(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *, attempt: int,
    token: str, purchase: dict[str, Any], planned: dict[str, Any], reason: str, **context: Any,
) -> dict[str, Any]:
    """An outcome not known, reported as such while the claim and its stage are still this call's."""
    try:
        doc = await ledger.read(business_ref, principal.user_id)
    except Exception:  # noqa: BLE001 - still unknown, and nothing is decided on it
        logger.warning("fence replacement: the payment record could not be read", exc_info=True)
        return _uncertain(reason, **context)
    if _recorded_by_this(rail, doc, principal, where, attempt=attempt, token=token, planned=planned):
        return _replaced(_staged(doc))  # another call under this claim read it back as planned, and recorded it
    refused = _stage_refusal(rail, doc, principal, where, attempt=attempt, token=token, purchase=purchase,
                             planned=planned)
    if refused:
        return _unrecorded(refused, found=reason, **context)
    return _uncertain(reason, **context)


async def _record(
    rail: VisaSandboxProvider, business_ref: str, principal: PaymentPrincipal, where: Where, *, attempt: int,
    token: str, purchase: dict[str, Any], planned: dict[str, Any], stage: str, **context: Any,
) -> dict[str, Any]:
    """Record ``stage`` on the claim, conditional on the version read, and report it. ``replaced`` records the
    claim as recorded too: the order or booking is on file. Nothing is recorded unless the claim and its
    stage are still this call's, read after the await that found the stage."""
    for _ in range(_ROUNDS):
        try:
            doc = await ledger.read(business_ref, principal.user_id)
        except Exception:  # noqa: BLE001 - not read, so not recorded
            logger.warning("fence replacement: the payment record could not be read", exc_info=True)
            return _uncertain("record_unreadable", found=stage, **context)
        if stage == REPLACED and _recorded_by_this(rail, doc, principal, where, attempt=attempt, token=token,
                                                   planned=planned):
            return _replaced(_staged(doc))  # another call under this claim recorded this very replacement first
        refused = _stage_refusal(rail, doc, principal, where, attempt=attempt, token=token, purchase=purchase,
                                 planned=planned)
        if refused:
            return _unrecorded(refused, found=stage, **context)
        held, staged = _held(doc), _staged(doc)
        written = {**staged, **context, "stage": stage, "at": rail._clock()}
        ended = {**held, "replacement": written}
        if stage == REPLACED:
            ended.update(state="recorded", recordedAt=rail._clock(), recordedBy=token)
        try:
            await ledger.transition(doc, finalization=ended)
        except store.PreconditionFailed:
            continue  # the record moved: decided again from what it is now
        except Exception:  # noqa: BLE001 - the stage may or may not be recorded
            logger.warning("fence replacement: the stage's write did not answer", exc_info=True)
            return _uncertain("record_unconfirmed", found=stage, **context)
        return _replaced(written) if stage == REPLACED else {"stage": stage, **context}
    return _uncertain("contended", found=stage, **context)
