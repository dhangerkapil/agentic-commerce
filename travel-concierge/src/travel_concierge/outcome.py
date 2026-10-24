"""Read-only answers to "was this actually booked?", from the store and nowhere else.

A turn that stops or fails says nothing reliable about commerce on its own. ``confirm_booking``
writes the booking first and saves the itinerary afterwards, so a booking can exist while
every success record of the turn is missing. Reading the absence of a success event as
"nothing was booked" told a traveller with a booked trip that they had none.

So the answer comes from the booking document itself, addressed by the id ``confirm_booking``
derives from the itinerary, inside the caller's own partition and session. A confirmation
step whose result does not say what it wrote — an unexpected error, a cancelled or timed-out
call, a refusal that means the hold was already gone — is not a "no": its write may still
reach the store. Then, unless the booking is already visible, the answer is ``unknown`` and
the traveller is asked to check the status rather than confirm again. An unreadable or slow
store is ``unknown`` too. Nothing here writes, and nothing here retries.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from . import store, telemetry

logger = logging.getLogger(__name__)

#: The one step that books a trip.
COMMITMENT_STEP = "confirm_booking"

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
#: After the redeem, a payment the provider proved did not happen. No booking is written
#: and nothing is held, so these settle the step. ``payment_unknown`` is deliberately absent.
PAYMENT_SETTLED_WITHOUT_ORDER = frozenset({"payment_declined", "payment_not_sent", "payment_failed_safe"})


async def payment_state(itinerary_id: str) -> dict[str, Any] | None:
    """The payment ledger's record for this itinerary's purchase, as the public may see it.

    An unreadable ledger is nothing on the simulated rail, which never writes one, and an
    unknown outcome on a real rail, where it is the only record of a payment in flight.
    ``reference`` is the itinerary the purchase is for — what the manual routes are asked
    about — and the outcome reports it owes Visa come with it
    (:func:`payments.report_status`), whatever the money did; never their inputs.
    """
    from .payments import get_provider, ledger, report_status
    from .tools.booking import booking_document_id

    try:
        row = await ledger.read(booking_document_id(itinerary_id))
    except Exception:  # noqa: BLE001 - see the docstring
        if get_provider().simulated:
            return None
        raise
    if not row:
        return None
    return {"state": row.get("state"), "provider": row.get("provider"), "attempt": row.get("attempt"),
            "exposure": row.get("exposure"), "reference": itinerary_id, **report_status(row)}


def _payment_unsettled(payment: dict[str, Any] | None) -> bool:
    """A payment that may have moved money and has no booking to show for it."""
    return bool(payment) and payment.get("state") in ("dispatching", "unknown", "authorized")


def _attempted_on_real_rail(itinerary: dict[str, Any]) -> bool:
    """Whether the itinerary records an approval redeemed for a payment on a rail that keeps records."""
    from .tools.booking import _real_rail_attempts

    return bool(_real_rail_attempts(itinerary))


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
    or a refusal ``confirm_booking`` raises while the hold is still intact, before it is
    redeemed, so that call wrote nothing. Anything else is unsettled:
    - an approved step with no result (interrupted mid-call);
    - an unexpected error (``internal_error``) or an exception recorded without a code;
    - a refusal meaning the hold was already gone (``unknown_confirmation``, ``already_used``).
    A write such a step sent may still reach the store.
    """
    # Raised by confirm_booking before redemption, or before it ran at all: nothing written.
    before_redemption = frozenset({
        "itinerary_not_found", "tool_unavailable",
        "expired", "not_your_confirmation", "session_mismatch", "same_turn_confirmation",
        "approval_on_flagged_turn", "no_user_approval", "approval_ambiguous", "approval_conditional",
        "approval_withdrawn", "approval_not_explicit", "approval_not_specific",
        "itinerary_mismatch", "itinerary_changed", "amount_changed",
        # A hold that is no longer the current one for its itinerary: refused before redemption.
        "confirmation_superseded",
        "empty_itinerary", "over_limit", "incomplete_itinerary", "no_core_component",
        # Raised when the itinerary could not record that its approval is about to pay on a
        # rail that keeps payment records: the approval is not redeemed and nothing is sent.
        "payment_not_started",
        # Raised on such a rail when the itinerary's booking key is not known to be empty — it
        # holds a fence or another record, or could not be read — before anything is redeemed or
        # sent.
        "booking_place_fenced", "booking_place_occupied", "booking_place_unverified",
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


async def durable_booking(itinerary_id: str) -> dict[str, Any] | None:
    """The stored booking for this itinerary. A reversal deletes it, so present means standing.
    A fence at its key is not one."""
    from .payments import fence
    from .tools.booking import booking_document_id

    row = await store.read("bookings", booking_document_id(itinerary_id))
    return None if not row or fence.is_fence(row) else row


def public_consent_record(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    record = {key: raw.get(key) for key in _CONSENT_FIELDS}
    record["checks"] = [
        {"check": item.get("check"), "label": item.get("label"), "result": item.get("result")}
        for item in raw.get("checks") or [] if isinstance(item, dict)
    ]
    return record


def public_booking(row: dict[str, Any], *, reconciled: bool = False) -> dict[str, Any]:
    payment = row.get("payment") if isinstance(row.get("payment"), dict) else None
    return {
        "confirmed": True,
        "booking_reference": row.get("bookingReference"),
        "total_usd": row.get("totalUsd"),
        "booked_at": row.get("createdAt"),
        "reconciled": reconciled,
        "consent_record": public_consent_record(row.get("consentRecord")),
        # Bookings written before the payment rail existed carry no record: they were simulated.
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
    """The durable outcome for this session's itinerary, and the booking row when there is one.

    A visible booking is ``committed``. ``not_committed`` only when nothing can still
    write: every confirmation step in the turn is settled, and the turn is not still running
    (``in_flight``). ``interrupted`` is a turn cancelled or timed out mid-flight; without
    Decision-1 action checks (``steps_observable`` false) a confirm step in flight leaves
    no trace, so an interrupted turn then cannot rule a booking out. Otherwise ``unknown``:
    an absent row is not a negative while a write may still land.
    """
    started, settled = commitment_steps(turn_id, user_id)
    base: dict[str, Any] = {"attempted": started, "reference": None, "total_usd": None, "checked_at": now_iso()}
    try:
        itinerary = await store.current_itinerary(session_id, user_id)
        row = await durable_booking(str(itinerary["id"])) if itinerary else None
        payment = await payment_state(str(itinerary["id"])) if itinerary and not row else None
    except Exception:  # noqa: BLE001 - an unreadable store is an unknown outcome, never a denial
        logger.warning("outcome: could not read the booking store", exc_info=True)
        return {**base, "state": "unknown", "note": "The booking store could not be read."}, None
    if itinerary and not row and payment is None and _attempted_on_real_rail(itinerary):
        # The itinerary shows an approval was redeemed for a payment on a rail that keeps
        # payment records, and that record is not there to say what happened. Absence is not
        # proof that nothing was sent.
        payment = {"state": "unknown", "provider": "", "attempt": None, "exposure": "POSSIBLE"}
    if row:
        return {
            **base, "state": "committed", "reference": row.get("bookingReference"),
            "total_usd": row.get("totalUsd"), "note": "The booking store holds a booking for this itinerary.",
        }, row
    if _payment_unsettled(payment):
        return {
            **base, "state": "unknown",
            "note": "A payment for this itinerary has no recorded booking; it is reconciled, not repeated.",
        }, None
    if in_flight:
        return {**base, "state": "unknown", "note": "The turn was still running when the store was read."}, None
    if (started and not settled) or (interrupted and not steps_observable):
        return {
            **base, "state": "unknown",
            "note": "A confirmation step did not report a result that settles it; its write may still land.",
        }, None
    return {**base, "state": "not_committed", "note": "The booking store holds no booking for this itinerary."}, None


async def reconcile_within(budget_s: float, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """:func:`reconcile`, answering ``unknown`` rather than waiting on the store past ``budget_s``.

    A slow or unreachable store is evidence of nothing, so running out of time is reported
    as unknown — never as "not committed" — and nothing is read again or retried.
    """
    started, _ = commitment_steps(kwargs.get("turn_id"), kwargs.get("user_id"))
    late = {"attempted": started, "reference": None, "total_usd": None, "state": "unknown"}
    if budget_s <= 0:
        return {**late, "checked_at": now_iso(), "note": "No time was left to read the booking store."}, None
    try:
        async with asyncio.timeout(budget_s):
            return await reconcile(**kwargs)
    except TimeoutError:
        logger.warning("outcome: the booking store did not answer within %.1fs", budget_s)
        return {**late, "checked_at": now_iso(), "note": "The booking store did not answer in time."}, None


async def pending_confirmation(session_id: str, user_id: str, itinerary_id: str) -> dict[str, Any] | None:
    """The hold this session prepared on this itinerary that can still be approved, as the
    approval card shows it.

    The newest record for the itinerary decides (``payments.current_hold``): a later quote
    replaces an earlier one, and a decline closes it, even when the sweep that deletes
    replaced holds, or the decline's marking of an older one, failed — so declining a
    re-quote never brings back the quote it replaced. Named for the page by
    ``hold_reference`` — a one-way digest of the hold's id, which the assurance intake
    resolves only among this caller's holds in this conversation — never by the id itself,
    which is the bearer token the approval is redeemed with. One that expired, and anyone
    else's, are not this hold.
    """
    from .payments import current_hold, hold_reference

    rows = await store.query("confirmations", user_id, limit=20)
    hold = current_hold(rows, itinerary_id, user_id=user_id, session_id=session_id, now=time.time())
    if hold is None:
        return None
    summary = hold.get("summary") or {}
    return {
        "awaiting_user_confirmation": True,
        "total_usd": hold.get("totalUsd"),
        "item_count": summary.get("item_count"),
        "travellers": summary.get("travellers"),
        "issued_at": iso(hold.get("createdAt")),
        "expires_at": iso(hold.get("expiresAt")),
        "server_now": now_iso(),
        "hold_reference": hold_reference(str(hold.get("id") or "")),
    }


async def session_commerce(session_id: str, user_id: str) -> dict[str, Any]:
    """What a reloaded page needs to redraw an approval or a receipt. Read-only."""
    empty: dict[str, Any] = {"pending_confirmation": None, "booking": None}
    try:
        itinerary = await store.current_itinerary(session_id, user_id)
        if not itinerary:
            return empty
        row = await durable_booking(str(itinerary["id"]))
        if row:
            receipt = public_booking(row)
            receipt["payment"] = await current_payment(str(itinerary["id"]), receipt["payment"])
            return {"pending_confirmation": None, "booking": receipt}
        restored: dict[str, Any] = {
            "pending_confirmation": await pending_confirmation(session_id, user_id, str(itinerary["id"])),
            "booking": None,
        }
        payment = await payment_state(str(itinerary["id"]))
        if payment is None and _attempted_on_real_rail(itinerary):
            # No record to report on, so no report status either: absent, not "none owed".
            payment = {"state": "unknown", "provider": "", "attempt": None, "exposure": "POSSIBLE",
                       "reference": str(itinerary["id"])}
        if payment:
            restored["payment"] = payment
        return restored
    except Exception:  # noqa: BLE001 - the page still loads; the card simply is not restored
        logger.warning("outcome: could not restore commerce state", exc_info=True)
        return {**empty, "commerce_state": "unavailable"}


async def current_payment(itinerary_id: str, recorded: dict[str, Any]) -> dict[str, Any]:
    """A receipt's payment as the payment's own record says it stands now. Read-only.

    The booking row records how it was paid when it was written; a reversal or a
    reconciliation can change that afterwards, and the payment record is the authority. A
    simulated receipt took no payment and is returned as it is. Neither record is rewritten.
    A real-rail receipt whose payment record cannot be read is ``unverified``, never assumed
    to still be held or to hold nothing. The receipt names the itinerary its purchase was for
    (``reference``) and, when the record was read, the outcome reports that purchase owes
    Visa (:func:`payments.report_status`) — an ordinary paid receipt can still owe one.
    """
    if recorded.get("simulated") is not False:
        return recorded
    from .payments import keeps_records, ledger, report_status
    from .tools.booking import booking_document_id

    if not keeps_records(str(recorded.get("provider") or "")):
        return recorded

    now = {**recorded, "recorded_status": recorded.get("status"), "reference": itinerary_id}
    try:
        record = await ledger.read(booking_document_id(itinerary_id))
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
