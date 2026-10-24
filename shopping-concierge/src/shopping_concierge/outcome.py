"""Read-only answers to "was this actually ordered?", from the store and nowhere else.

A turn that stops or fails says nothing reliable about commerce on its own. ``confirm_checkout``
writes the order first and updates the cart and history afterwards, so an order can exist
while every success record of the turn is missing. Reading the absence of a success event as
"nothing was ordered" told a shopper with a placed order that they had none.

So the answer comes from the order document itself, addressed by the id ``confirm_checkout``
derives from the cart, inside the caller's own partition and session. A confirmation step
whose result does not say what it wrote — an unexpected error, a cancelled or timed-out call,
a refusal that means the hold was already gone — is not a "no": its write may still reach the
store. Then, unless the order is already visible, the answer is ``unknown`` and the shopper is
asked to check the status rather than confirm again. An unreadable or slow store is ``unknown``
too. Nothing here writes, and nothing here retries.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from . import store, telemetry

logger = logging.getLogger(__name__)

#: The one step that places an order.
COMMITMENT_STEP = "confirm_checkout"

#: How long a reconciliation inside a turn may wait on the store before answering ``unknown``.
RECONCILE_TIMEOUT_S = 8.0

_CONSENT_FIELDS = (
    "recorded_by", "confirmation_digest", "issued_turn_id", "issued_at", "expires_at",
    "approved_turn_id", "approved_at", "approval_text", "authorised_total_usd",
)

#: The payment rail's refusals. Raised by its preflight, before the hold is redeemed.
PAYMENT_PREFLIGHT_CODES = frozenset({
    "payment_provider_misconfigured", "payment_identity_not_bound", "payment_identity_not_verified",
    "payment_tenant_unknown", "payment_org_not_bound", "payment_session_unbound",
    "payment_session_mismatch", "payment_prerequisite_missing", "payment_prerequisite_unreadable",
    "payment_contract_not_pinned", "payment_assurance_required", "payment_outcome_unknown",
    "payment_already_authorized", "payment_processor_unavailable",
})
#: After the redeem, a payment the provider proved did not happen. No order is written and
#: nothing is held, so these settle the step. ``payment_unknown`` is deliberately absent.
PAYMENT_SETTLED_WITHOUT_ORDER = frozenset({"payment_declined", "payment_not_sent", "payment_failed_safe"})


async def payment_state(cart_id: str) -> dict[str, Any] | None:
    """The payment ledger's record for this cart's purchase, as the public may see it.

    An unreadable ledger is nothing on the simulated rail, which never writes one, and an
    unknown outcome on a real rail, where it is the only record of a payment in flight.
    ``reference`` is the cart the purchase is for — what the manual routes are asked about
    — and the outcome reports it owes Visa come with it (:func:`payments.report_status`),
    whatever the money did; never their inputs.
    """
    from .payments import get_provider, ledger, report_status
    from .tools.checkout import order_document_id

    try:
        row = await ledger.read(order_document_id(cart_id))
    except Exception:  # noqa: BLE001 - see the docstring
        if get_provider().simulated:
            return None
        raise
    if not row:
        return None
    return {"state": row.get("state"), "provider": row.get("provider"), "attempt": row.get("attempt"),
            "exposure": row.get("exposure"), "reference": cart_id, **report_status(row)}


def _payment_unsettled(payment: dict[str, Any] | None) -> bool:
    """A payment that may have moved money and has no order to show for it."""
    return bool(payment) and payment.get("state") in ("dispatching", "unknown", "authorized")


def _attempted_on_real_rail(cart: dict[str, Any]) -> bool:
    """Whether the cart records an approval redeemed for a real-rail payment."""
    from .tools.checkout import _real_rail_attempts

    return bool(_real_rail_attempts(cart))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def iso(epoch: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def commitment_steps(turn_id: str | None = None, owner: str | None = None) -> tuple[bool, bool]:
    """Whether a confirmation step started in this turn, and whether every one is settled.

    Started means Decision-1 approved the confirm step or the tool recorded a result.
    Settled means each such step ended with a result that says what it wrote: a success,
    or a refusal ``confirm_checkout`` raises while the hold is still intact, before it is
    redeemed, so that call wrote nothing. Anything else is unsettled:
    - an approved step with no result (interrupted mid-call);
    - an unexpected error (``internal_error``) or an exception recorded without a code;
    - a refusal meaning the hold was already gone (``unknown_confirmation``, ``already_used``).
    A write such a step sent may still reach the store.
    """
    # Raised by confirm_checkout before redemption, or before it ran at all: nothing written.
    before_redemption = frozenset({
        "no_confirmation", "cart_not_found", "no_cart", "tool_unavailable",
        "expired", "not_your_confirmation", "session_mismatch", "same_turn_confirmation",
        "approval_on_flagged_turn", "no_user_approval", "approval_ambiguous", "approval_conditional",
        "approval_withdrawn", "approval_not_explicit", "approval_not_specific",
        "cart_mismatch", "cart_changed", "amount_changed",
        # A hold that is no longer the current one for its cart: refused before redemption.
        "confirmation_superseded",
        "empty_cart", "zero_total", "over_limit", "too_many_lines", "item_unavailable",
        "no_delivery_details",
        # Raised when the cart could not record that its approval is about to pay on a real
        # rail: the approval is not redeemed and nothing is sent.
        "payment_not_started",
        # Raised on a real rail when the cart's order key is not known to be empty — it holds a
        # fence or another record, or could not be read — before anything is redeemed or sent.
        "order_place_fenced", "order_place_occupied", "order_place_unverified",
    }) | PAYMENT_PREFLIGHT_CODES | PAYMENT_SETTLED_WITHOUT_ORDER
    started, settled = False, True
    approved = results = 0
    for record in telemetry.turn_events(turn_id, kinds=("tool", "business"), owner=owner):
        if record.get("kind") == "tool" and record.get("name") == COMMITMENT_STEP:
            started = True
            results += 1
            status = record.get("status")
            if not (status == "ok" or (status == "error" and record.get("error_code") in before_redemption)):
                settled = False
        elif (
            record.get("name") == "decision_made" and record.get("step") == COMMITMENT_STEP
            and record.get("verdict") == "approved"
        ):
            started = True
            approved += 1
    return started, settled and approved <= results


async def durable_order(cart_id: str) -> dict[str, Any] | None:
    """The stored order for this cart, unless it was reversed. A fence at its key is not one."""
    from .payments import fence
    from .tools.checkout import order_document_id, order_was_reversed

    row = await store.read("orders", order_document_id(cart_id))
    if not row or fence.is_fence(row):
        return None
    if await order_was_reversed(cart_id, str(row.get("orderReference") or ""), row.get("placedAt")):
        return None
    return row


def public_consent_record(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    record = {key: raw.get(key) for key in _CONSENT_FIELDS}
    record["checks"] = [
        {"check": item.get("check"), "label": item.get("label"), "result": item.get("result")}
        for item in raw.get("checks") or [] if isinstance(item, dict)
    ]
    return record


def public_order(row: dict[str, Any], *, reconciled: bool = False) -> dict[str, Any]:
    payment = row.get("payment") if isinstance(row.get("payment"), dict) else None
    return {
        "confirmed": True,
        "order_reference": row.get("orderReference"),
        "order_total_usd": row.get("orderTotalUsd"),
        "line_count": len(row.get("lines") or []),
        "placed_at": row.get("placedAt"),
        "reconciled": reconciled,
        "consent_record": public_consent_record(row.get("consentRecord")),
        # Orders written before the payment rail existed carry no record: they were simulated.
        "payment": {
            "provider": (payment or {}).get("provider", "simulated"),
            "simulated": bool((payment or {}).get("simulated", True)),
            "status": (payment or {}).get("status", "simulated"),
        },
    }


async def reconcile(
    *, session_id: str, user_id: str, turn_id: str | None = None,
    interrupted: bool = False, steps_observable: bool = True, in_flight: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The durable outcome for this session's cart, and the order row when there is one.

    A visible order is ``committed``. ``not_committed`` only when nothing can still write:
    every confirmation step in the turn is settled, and the turn is not still running
    (``in_flight``). ``interrupted`` is a turn cancelled or timed out mid-flight; without
    Decision-1 action checks (``steps_observable`` false) a confirm step in flight leaves
    no trace, so an interrupted turn then cannot rule an order out. Otherwise ``unknown``:
    an absent row is not a negative while a write may still land.
    """
    started, settled = commitment_steps(turn_id, user_id)
    base: dict[str, Any] = {"attempted": started, "reference": None, "total_usd": None, "checked_at": now_iso()}
    try:
        cart = await store.current_cart(session_id, user_id)
        row = await durable_order(str(cart["id"])) if cart else None
        payment = await payment_state(str(cart["id"])) if cart and not row else None
    except Exception:  # noqa: BLE001 - an unreadable store is an unknown outcome, never a denial
        logger.warning("outcome: could not read the order store", exc_info=True)
        return {**base, "state": "unknown", "note": "The order store could not be read."}, None
    if cart and not row and payment is None and _attempted_on_real_rail(cart):
        # The cart shows an approval was redeemed for a real-rail payment, and that payment's
        # record is not there to say what happened. Absence is not proof that nothing was sent.
        payment = {"state": "unknown", "provider": "", "attempt": None, "exposure": "POSSIBLE"}
    if row:
        return {
            **base, "state": "committed", "reference": row.get("orderReference"),
            "total_usd": row.get("orderTotalUsd"), "note": "The order store holds an order for this cart.",
        }, row
    if _payment_unsettled(payment):
        return {
            **base, "state": "unknown",
            "note": "A payment for this cart has no recorded order; it is reconciled, not repeated.",
        }, None
    if in_flight:
        return {**base, "state": "unknown", "note": "The turn was still running when the store was read."}, None
    if (started and not settled) or (interrupted and not steps_observable):
        return {
            **base, "state": "unknown",
            "note": "A confirmation step did not report a result that settles it; its write may still land.",
        }, None
    return {**base, "state": "not_committed", "note": "The order store holds no order for this cart."}, None


async def reconcile_within(budget_s: float, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """:func:`reconcile`, answering ``unknown`` rather than waiting on the store past ``budget_s``.

    A slow or unreachable store is evidence of nothing, so running out of time is reported
    as unknown — never as "not committed" — and nothing is read again or retried.
    """
    started, _ = commitment_steps(kwargs.get("turn_id"), kwargs.get("user_id"))
    late = {"attempted": started, "reference": None, "total_usd": None, "state": "unknown"}
    if budget_s <= 0:
        return {**late, "checked_at": now_iso(), "note": "No time was left to read the order store."}, None
    try:
        async with asyncio.timeout(budget_s):
            return await reconcile(**kwargs)
    except TimeoutError:
        logger.warning("outcome: the order store did not answer within %.1fs", budget_s)
        return {**late, "checked_at": now_iso(), "note": "The order store did not answer in time."}, None


async def pending_confirmation(session_id: str, user_id: str, cart_id: str) -> dict[str, Any] | None:
    """The hold this session prepared on this cart that can still be approved, as the approval
    card shows it.

    The newest record for the cart decides (``payments.current_hold``): a later quote
    replaces an earlier one, and a withdrawal closes it, even when the sweep that deletes
    replaced holds failed — so withdrawing a re-quote never brings back the quote it
    replaced. Named for the page by ``hold_reference`` — a one-way digest of the hold's id,
    which the assurance intake resolves only among this caller's holds in this conversation —
    never by the id itself, which is the bearer token the approval is redeemed with. One that
    expired, and anyone else's, are not this hold.
    """
    from .payments import current_hold, hold_reference

    rows = await store.query("confirmations", user_id, limit=20)
    hold = current_hold(rows, cart_id, user_id=user_id, session_id=session_id, now=time.time())
    if hold is None:
        return None
    summary = hold.get("summary") or {}
    return {
        "awaiting_user_confirmation": True,
        "order_total_usd": hold.get("totalUsd"),
        "item_count": summary.get("item_count"),
        "line_count": summary.get("line_count"),
        "issued_at": iso(hold.get("createdAt")),
        "expires_at": iso(hold.get("expiresAt")),
        "server_now": now_iso(),
        "hold_reference": hold_reference(str(hold.get("id") or "")),
    }


async def session_commerce(session_id: str, user_id: str) -> dict[str, Any]:
    """What a reloaded page needs to redraw an approval or a receipt. Read-only."""
    empty: dict[str, Any] = {"pending_confirmation": None, "order": None}
    try:
        cart = await store.current_cart(session_id, user_id)
        if not cart:
            return empty
        row = await durable_order(str(cart["id"]))
        if row:
            receipt = public_order(row)
            receipt["payment"] = await current_payment(str(cart["id"]), receipt["payment"])
            return {"pending_confirmation": None, "order": receipt}
        payment = await payment_state(str(cart["id"]))
        if payment is None and _attempted_on_real_rail(cart):
            # No record to report on, so no report status either: absent, not "none owed".
            payment = {"state": "unknown", "provider": "", "attempt": None, "exposure": "POSSIBLE",
                       "reference": str(cart["id"])}
        restored = {"pending_confirmation": await pending_confirmation(session_id, user_id, str(cart["id"])), "order": None}
        if payment:
            restored["payment"] = payment
        return restored
    except Exception:  # noqa: BLE001 - the page still loads; the card simply is not restored
        logger.warning("outcome: could not restore commerce state", exc_info=True)
        return {**empty, "commerce_state": "unavailable"}


async def current_payment(cart_id: str, recorded: dict[str, Any]) -> dict[str, Any]:
    """A receipt's payment as the payment's own record says it stands now. Read-only.

    The order row records how it was paid when it was written; a reversal or a
    reconciliation can change that afterwards, and the payment record is the authority. A
    simulated receipt took no payment and is returned as it is. Neither record is rewritten.
    A real-rail receipt whose payment record cannot be read is ``unverified``, never assumed
    to still be held or to hold nothing. The receipt names the cart its purchase was for
    (``reference``) and, when the record was read, the outcome reports that purchase owes
    Visa (:func:`payments.report_status`) — an ordinary paid receipt can still owe one.
    """
    if recorded.get("simulated") is not False:
        return recorded
    from .payments import keeps_records, ledger, report_status
    from .tools.checkout import order_document_id

    if not keeps_records(str(recorded.get("provider") or "")):
        return recorded

    now = {**recorded, "recorded_status": recorded.get("status"), "reference": cart_id}
    try:
        record = await ledger.read(order_document_id(cart_id))
    except Exception:  # noqa: BLE001 - unread is unverified, not settled either way
        logger.warning("outcome: could not read the payment record behind a receipt", exc_info=True)
        record = None
    if not record:
        return {**now, "status": "unverified", "exposure": "POSSIBLE"}
    now.update(report_status(record))
    state = str(record.get("state") or "unknown")
    reversal_begun = any(s.get("op") == "reverse" and s.get("state") != "not_sent" for s in record.get("steps") or [])
    if state == "authorized" and not reversal_begun:
        return {**now, "status": "authorized", "exposure": "HELD"}
    if state == "authorized":
        return {**now, "status": "unknown", "exposure": "POSSIBLE"}
    return {**now, "status": state, "exposure": str(record.get("exposure") or "POSSIBLE")}
