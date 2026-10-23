"""The payment ledger: every provider step, written down before it is sent.

One purchase record per business transaction (``pay-<order or booking id>``), in the
``payments`` container, partitioned on the shopper like everything else and with TTL
disabled: this is a record of money and credentials, and nothing may expire it.

The rules, each of which closes a way to pay twice or to lose a payment:

* **Claim before dispatch.** The record is created insert-if-absent before any provider
  is called. Two redemptions of one purchase ask the store to create the same document,
  and only one is told it succeeded.
* **Write the step before the call.** Each mutating call is recorded ``dispatching``
  with its request fingerprint, then updated with what came back. A process that dies in
  between leaves ``dispatching``, which every reader treats as ``unknown``.
* **Unknown blocks.** A purchase whose record is ``dispatching`` or ``unknown`` cannot be
  attempted again, by this process, a restart, a reconnect or a fresh consent. Only a
  read-only lookup may settle it.
* **Only a safe terminal state reopens.** ``declined`` (with the processor's proof that
  nothing is authorized), ``not_sent``, ``failed_safe`` or ``reversed``. The earlier
  attempt is moved into ``history``, never deleted. A record whose steps show an
  authorization that is, or may be, holding money never reopens, whatever its state
  word says — that covers a record written by an earlier, defective build.
* **Money only moves forward.** Once ``authorized``, a record changes money state only
  through an authoritative ``reversed``. Reporting to Visa, auditing and cleanup are
  tracked in their own fields (``report``, steps, notes) and cannot downgrade it.
* **A retry never drops a report Visa is owed.** Reopening moves the earlier attempt into
  ``history``, which nothing that tracks or delivers reports reads. So an outcome report
  that attempt still owes Visa — or whose delivery is uncertain — is carried to
  ``earlierReports``, keyed by attempt, with that attempt's money state, report steps and
  allowlisted inputs, and is tracked and delivered from there exactly as the current
  attempt's would be.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any

from .. import store
from .principal import PaymentPrincipal, same_owner

CONTAINER = "payments"

DISPATCHING = "dispatching"
AUTHORIZED = "authorized"
DECLINED = "declined"
UNKNOWN = "unknown"
NOT_SENT = "not_sent"
FAILED_SAFE = "failed_safe"
REVERSED = "reversed"

#: States that prove no money is held and no credential is outstanding for this attempt.
REOPENABLE = frozenset({DECLINED, NOT_SENT, FAILED_SAFE, REVERSED})
#: States that block every further attempt until reconciled.
BLOCKING = frozenset({DISPATCHING, UNKNOWN})
#: Report states that still owe Visa an answer: nothing sent yet, a delivery claimed and not
#: finished, or sent with no proof.
REPORT_OUTSTANDING = frozenset({"pending", "not_reported", "reporting", "report_unknown", "report_tool_error"})
#: Of those, the ones that prove the report never left, and so may be delivered by hand.
REPORT_DELIVERABLE = frozenset({"pending", "not_reported"})
#: The only fields an outcome report is rebuilt from: the processor's own answer and the
#: purchase's identifiers. No credential, card number, cryptogram or token is ever kept.
REPORT_INPUT_FIELDS = frozenset({
    "instructionId", "transactionReferenceId", "transactionStatus", "amount", "currency",
    "responseCode", "authorizationCode", "orderId", "orderStatus", "merchantName", "processedAt",
})
#: Where an earlier attempt's outcome report is kept once the purchase is attempted again.
EARLIER_REPORTS = "earlierReports"


def report_inputs(**fields: Any) -> dict[str, str]:
    """The allowlisted, non-empty report inputs from ``fields``; anything else is dropped."""
    return {k: str(v) for k, v in fields.items() if k in REPORT_INPUT_FIELDS and v not in (None, "")}


class NoReplay(Exception):
    """A purchase may not be attempted now. ``code`` says why; nothing was sent."""

    def __init__(self, code: str, message: str, *, state: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.state = state


def purchase_doc_id(business_ref: str) -> str:
    return f"pay-{business_ref}"


def fingerprint(arguments: Any) -> str:
    """A digest of what was asked, so a later reader can tell two requests apart."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class Claim:
    doc: dict[str, Any]

    @property
    def reference(self) -> str:
        return str(self.doc["businessRef"])

    @property
    def attempt(self) -> int:
        return int(self.doc.get("attempt") or 1)

    @property
    def transaction_reference(self) -> str:
        return attempt_reference(self.reference, self.attempt)


def attempt_reference(business_ref: str, attempt: int) -> str:
    """The reference one attempt carries to Visa and to the processor alike.

    Per attempt, so a processor record can be tied to exactly one attempt; the same on
    both sides, so a Visa confirmation and an authorization name each other.
    """
    return f"{business_ref}-a{int(attempt)}"


def money_may_be_held(doc: dict[str, Any] | None) -> bool:
    """Whether a record's authorization steps show money held, or possibly held.

    Read from the steps rather than the state word, so a record left in a reopenable state
    by an earlier, defective build — an authorization followed by a failure that was filed
    as ``failed_safe`` — still blocks. ``reversed`` is the one state that clears it: it is
    written only on the processor's authoritative answer.
    """
    if not doc or doc.get("state") == REVERSED:
        return False
    for step in doc.get("steps") or []:
        if step.get("op") != "authorize":
            continue
        if step.get("state") in ("authorized", DISPATCHING, UNKNOWN) or step.get("exposure") in ("HELD", "POSSIBLE"):
            return True
    return False


def _now() -> float:
    return time.time()


def _carried_report(existing: dict[str, Any], now: float) -> dict[str, Any] | None:
    """An attempt's outcome report, kept addressable across a reopen, or ``None`` if none is owed.

    Carried when it is still owed to Visa or its delivery is uncertain, with the attempt's
    own money state, report steps and allowlisted inputs, so the attempt's report is
    tracked and delivered exactly as before the reopen.

    ``reporting`` — a delivery claimed and not finished — cannot be finished once this reopen
    lands: every write is conditional on the record's version, so the delivery can no longer
    record a step, and a report is only sent after its step is recorded. It is carried as
    ``report_unknown`` if a step that may have left was recorded, and as ``not_reported`` if
    none was, because then it cannot have left.
    """
    report = str(existing.get("report") or "")
    if report not in REPORT_OUTSTANDING:
        return None
    steps = [dict(s) for s in existing.get("steps") or [] if isinstance(s, dict) and s.get("op") == "report"]
    if report == "reporting":
        report = "report_unknown" if any(s.get("state") != "not_executed" for s in steps) else "not_reported"
    entry: dict[str, Any] = {
        "attempt": int(existing.get("attempt") or 1), "state": existing.get("state"),
        "report": report, "steps": steps, "carriedAt": now,
    }
    if isinstance(existing.get("reportInputs"), dict):
        entry["reportInputs"] = dict(existing["reportInputs"])
    return entry


async def read(business_ref: str, user_id: str | None = None) -> dict[str, Any] | None:
    return await store.read(CONTAINER, purchase_doc_id(business_ref), user_id)


async def claim(
    *, business_ref: str, principal: PaymentPrincipal, purchase: dict[str, Any], provider: str,
    recovery: dict[str, Any] | None = None,
) -> Claim:
    """The exclusive right to make one attempt at this purchase, or :class:`NoReplay`.

    ``recovery`` is what the order or booking for this attempt will be written from: the
    exact purchase and the consent it redeems. Stored with the claim, in the same write,
    so it exists before anything is sent and belongs to exactly this attempt; if the
    payment is authorized and the order cannot be written, it is completed from this.
    """
    now = _now()
    doc = {
        "id": purchase_doc_id(business_ref),
        "userId": principal.user_id,
        "kind": "purchase",
        "businessRef": business_ref,
        "provider": provider,
        "owner": principal.owner(),
        "purchase": purchase,
        "state": DISPATCHING,
        "exposure": "NONE",
        "attempt": 1,
        "steps": [],
        "history": [],
        "createdAt": now,
        "updatedAt": now,
    }
    if recovery is not None:
        doc["recovery"] = recovery
    if await store.create(CONTAINER, doc):
        return Claim(await read(business_ref, principal.user_id) or doc)

    existing = await read(business_ref, principal.user_id)
    if existing is None:
        raise NoReplay("payment_ledger_inconsistent", "the purchase record could not be read back")
    if not same_owner(existing.get("owner"), principal, same_session=False):
        raise NoReplay("payment_ledger_owner_mismatch", "this purchase record belongs to someone else")
    state = str(existing.get("state") or UNKNOWN)
    if state in BLOCKING:
        raise NoReplay(
            "payment_outcome_unknown",
            "An earlier payment attempt for this purchase has no known outcome. It is not "
            "repeated; it is reconciled from the provider's records first.",
            state=state,
        )
    if state == AUTHORIZED:
        raise NoReplay("payment_already_authorized", "this purchase is already paid", state=state)
    if state not in REOPENABLE:
        raise NoReplay("payment_state_unrecognised", "the purchase record is in an unknown state", state=state)
    # The state word is not trusted alone: any attempt in this record or its history whose
    # authorization is, or may be, holding money blocks a new one until a reversal or a
    # reconciliation says otherwise.
    if any(money_may_be_held(entry) for entry in [existing, *(existing.get("history") or [])]):
        raise NoReplay(
            "payment_outcome_unknown",
            "An earlier authorization for this purchase may still hold money. It is not "
            "repeated; it is reversed or reconciled first.",
            state=state,
        )

    reopened = copy.deepcopy(existing)
    # The earlier attempt as it stood; reports it still owes are carried apart, not here.
    previous = {k: v for k, v in existing.items()
                if k not in ("history", EARLIER_REPORTS) and not k.startswith("_")}
    reopened["history"] = list(existing.get("history") or []) + [previous]
    carried = _carried_report(existing, now)
    if carried is not None:
        reopened[EARLIER_REPORTS] = list(reopened.get(EARLIER_REPORTS) or []) + [carried]
    reopened.update({
        "state": DISPATCHING, "exposure": "NONE", "steps": [],
        "attempt": int(existing.get("attempt") or 1) + 1,
        "purchase": purchase, "provider": provider, "owner": principal.owner(),
        "updatedAt": now,
    })
    # Per-attempt facts belong to the attempt they describe, which ``history`` now holds; a
    # new attempt that kept them would read an earlier transaction id or report as its own.
    for key in ("report", "reportInputs", "processorTransactionId", "failure", "downgradeRefused",
                "reconciliation", "reconciled", "reversalReport"):
        reopened.pop(key, None)
    if recovery is not None:
        reopened["recovery"] = recovery
    else:
        reopened.pop("recovery", None)
    for key in [k for k in reopened if k.startswith("_")]:
        reopened.pop(key)
    try:
        await store.upsert(CONTAINER, reopened, if_match=str(existing.get("_etag") or ""))
    except store.PreconditionFailed:
        raise NoReplay("payment_in_progress", "another attempt claimed this purchase first") from None
    return Claim(await read(business_ref, principal.user_id) or reopened)


async def _write(claim_: Claim) -> None:
    doc = {k: v for k, v in claim_.doc.items() if not k.startswith("_")}
    doc["updatedAt"] = _now()
    etag = str(claim_.doc.get("_etag") or "")
    if etag:
        await store.upsert(CONTAINER, doc, if_match=etag)
    else:
        await store.upsert(CONTAINER, doc)
    claim_.doc = await store.read(CONTAINER, doc["id"], doc["userId"]) or doc


def _steps(claim_: Claim, earlier: int | None) -> list[dict[str, Any]]:
    """The steps of this attempt, or of an earlier attempt's carried report (its index in
    ``earlierReports``), so a report's delivery is recorded with the attempt it reports."""
    holder = claim_.doc if earlier is None else claim_.doc[EARLIER_REPORTS][earlier]
    return holder.setdefault("steps", [])


async def begin_step(
    claim_: Claim, op: str, *, request_fingerprint: str, client_reference: str, earlier: int | None = None,
) -> int:
    """Record ``op`` as dispatching, durably, before it is sent. Returns its index."""
    steps = _steps(claim_, earlier)
    steps.append({
        "op": op, "state": DISPATCHING, "startedAt": _now(),
        "requestFingerprint": request_fingerprint, "clientReference": client_reference,
    })
    index = len(steps) - 1
    await _write(claim_)
    return index


async def end_step(claim_: Claim, index: int, *, state: str, earlier: int | None = None, **fields: Any) -> None:
    step = _steps(claim_, earlier)[index]
    step.update({"state": state, "endedAt": _now(), **{k: v for k, v in fields.items() if v is not None}})
    await _write(claim_)


async def settle(claim_: Claim, *, state: str, exposure: str, **fields: Any) -> dict[str, Any]:
    """Set the money state. Monotonic: an authorized record stays authorized and held
    unless the new state is an authoritative reversal; a refused downgrade is recorded."""
    if claim_.doc.get("state") == AUTHORIZED and state not in (AUTHORIZED, REVERSED):
        fields = {**fields, "downgradeRefused": state}
        state, exposure = AUTHORIZED, "HELD"
    claim_.doc.update({"state": state, "exposure": exposure, **fields})
    await _write(claim_)
    return claim_.doc


async def record_report(claim_: Claim, report: str, *, earlier: int | None = None, **fields: Any) -> None:
    """Record how reporting to Visa stands, for this attempt or an earlier attempt's carried
    report. Touches no money field."""
    holder = claim_.doc if earlier is None else claim_.doc[EARLIER_REPORTS][earlier]
    holder.update({"report": report, **{k: v for k, v in fields.items() if v is not None}})
    await _write(claim_)


async def append_note(claim_: Claim, key: str, entry: dict[str, Any]) -> None:
    """Append an audit entry (a reconciliation look, a refused action) without touching state."""
    claim_.doc.setdefault(key, []).append(entry)
    await _write(claim_)


async def unresolved(user_id: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
    """This shopper's purchases with no known outcome: the reconciliation queue."""
    rows = await store.query(CONTAINER, user_id, limit=limit)
    return [r for r in rows if r.get("kind") == "purchase" and r.get("state") in BLOCKING]


async def unreported(user_id: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
    """Purchases with an outcome report still owed to Visa, or uncertain there: this
    attempt's, or an earlier attempt's carried across a retry."""
    rows = await store.query(CONTAINER, user_id, limit=limit)
    return [r for r in rows if r.get("kind") == "purchase" and (
        r.get("report") in REPORT_OUTSTANDING
        or any(isinstance(e, dict) and e.get("report") in REPORT_OUTSTANDING for e in r.get(EARLIER_REPORTS) or [])
    )]


async def consume(record_id: str, *, user_id: str, used_by: str, owner: dict[str, str]) -> bool:
    """Spend a single-use record (assurance evidence) atomically. ``False``: already spent.

    Insert-if-absent of a marker document: two concurrent spenders ask the store to create
    the same id and only one is told it succeeded. Spent before the call it authorizes is
    sent, so a lost answer cannot leave evidence that is still spendable.
    """
    return await store.create(CONTAINER, {
        "id": f"spent-{record_id}", "userId": user_id, "kind": "spent",
        "record": record_id, "usedBy": used_by, "owner": owner, "spentAt": _now(),
    })


async def save_record(doc: dict[str, Any]) -> None:
    """A non-purchase record (instruction, enrollment, session audit). Upsert by id."""
    await store.upsert(CONTAINER, {k: v for k, v in doc.items() if not k.startswith("_")})


async def transition(doc: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Apply ``changes`` to a record read from the store, only if nobody changed it since.

    Raises :class:`store.PreconditionFailed` if somebody did — or if ``doc`` carries no
    version to compare, because a check that cannot be made is not passed. Returns the
    record as stored, with its new version.
    """
    etag = str(doc.get("_etag") or "")
    if not etag:
        raise store.PreconditionFailed(f"{CONTAINER}/{doc.get('id')} has no version to compare")
    updated = {k: v for k, v in doc.items() if not k.startswith("_")}
    updated.update(changes)
    await store.upsert(CONTAINER, updated, if_match=etag)
    return await store.read(CONTAINER, str(updated["id"]), str(updated["userId"])) or updated
