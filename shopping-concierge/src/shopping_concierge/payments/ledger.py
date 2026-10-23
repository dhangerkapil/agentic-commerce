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
  attempt is moved into ``history``, never deleted.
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


def _now() -> float:
    return time.time()


async def read(business_ref: str, user_id: str | None = None) -> dict[str, Any] | None:
    return await store.read(CONTAINER, purchase_doc_id(business_ref), user_id)


async def claim(
    *, business_ref: str, principal: PaymentPrincipal, purchase: dict[str, Any], provider: str,
) -> Claim:
    """The exclusive right to make one attempt at this purchase, or :class:`NoReplay`."""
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

    reopened = copy.deepcopy(existing)
    previous = {k: v for k, v in existing.items() if k not in ("history",) and not k.startswith("_")}
    reopened["history"] = list(existing.get("history") or []) + [previous]
    reopened.update({
        "state": DISPATCHING, "exposure": "NONE", "steps": [],
        "attempt": int(existing.get("attempt") or 1) + 1,
        "purchase": purchase, "provider": provider, "owner": principal.owner(),
        "updatedAt": now,
    })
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


async def begin_step(claim_: Claim, op: str, *, request_fingerprint: str, client_reference: str) -> int:
    """Record ``op`` as dispatching, durably, before it is sent. Returns its index."""
    claim_.doc.setdefault("steps", []).append({
        "op": op, "state": DISPATCHING, "startedAt": _now(),
        "requestFingerprint": request_fingerprint, "clientReference": client_reference,
    })
    await _write(claim_)
    return len(claim_.doc["steps"]) - 1


async def end_step(claim_: Claim, index: int, *, state: str, **fields: Any) -> None:
    step = claim_.doc["steps"][index]
    step.update({"state": state, "endedAt": _now(), **{k: v for k, v in fields.items() if v is not None}})
    await _write(claim_)


async def settle(claim_: Claim, *, state: str, exposure: str, **fields: Any) -> dict[str, Any]:
    claim_.doc.update({"state": state, "exposure": exposure, **fields})
    await _write(claim_)
    return claim_.doc


async def unresolved(user_id: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
    """This shopper's purchases with no known outcome: the reconciliation queue."""
    rows = await store.query(CONTAINER, user_id, limit=limit)
    return [r for r in rows if r.get("kind") == "purchase" and r.get("state") in BLOCKING]


async def save_record(doc: dict[str, Any]) -> None:
    """A non-purchase record (instruction, enrollment, session audit). Upsert by id."""
    await store.upsert(CONTAINER, {k: v for k, v in doc.items() if not k.startswith("_")})
