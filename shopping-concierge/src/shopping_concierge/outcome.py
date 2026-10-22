"""Read-only answers to "was this actually ordered?", from the store and nowhere else.

A turn that stops or fails says nothing reliable about commerce on its own. ``confirm_checkout``
writes the order first and updates the cart and history afterwards, so an order can exist
while every success record of the turn is missing. Reading the absence of a success event as
"nothing was ordered" told a shopper with a placed order that they had none.

So the answer comes from the order document itself, addressed by the id ``confirm_checkout``
derives from the cart, inside the caller's own partition and session. When the store cannot
be read, or a confirmation step started and never reported back, the answer is ``unknown``
and the shopper is asked to check the status rather than confirm again. Nothing here writes.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from . import store, telemetry

logger = logging.getLogger(__name__)

#: The one step that places an order.
COMMITMENT_STEP = "confirm_checkout"

_CONSENT_FIELDS = (
    "recorded_by", "confirmation_digest", "issued_turn_id", "issued_at", "expires_at",
    "approved_turn_id", "approved_at", "approval_text", "authorised_total_usd",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def iso(epoch: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def commitment_steps(turn_id: str | None = None, owner: str | None = None) -> tuple[bool, bool]:
    """Whether a confirmation step started in this turn, and whether it returned.

    Started means Decision-1 approved the confirm step or the tool recorded a result. A
    step that started without a tool record was interrupted mid-call, and a write it sent
    may still land.
    """
    started = returned = False
    for record in telemetry.turn_events(turn_id, kinds=("tool", "business"), owner=owner):
        if record.get("kind") == "tool" and record.get("name") == COMMITMENT_STEP:
            started = returned = True
        elif (
            record.get("name") == "decision_made" and record.get("step") == COMMITMENT_STEP
            and record.get("verdict") == "approved"
        ):
            started = True
    return started, returned


async def durable_order(cart_id: str) -> dict[str, Any] | None:
    """The stored order for this cart, unless it was reversed."""
    from .tools.checkout import order_document_id, order_was_reversed

    row = await store.read("orders", order_document_id(cart_id))
    if not row:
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
    return {
        "confirmed": True,
        "order_reference": row.get("orderReference"),
        "order_total_usd": row.get("orderTotalUsd"),
        "line_count": len(row.get("lines") or []),
        "placed_at": row.get("placedAt"),
        "reconciled": reconciled,
        "consent_record": public_consent_record(row.get("consentRecord")),
    }


async def reconcile(
    *, session_id: str, user_id: str, turn_id: str | None = None,
    interrupted: bool = False, steps_observable: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The durable outcome for this session's cart, and the order row when there is one.

    ``interrupted`` is a turn cancelled or timed out mid-flight. Without Decision-1 action
    checks (``steps_observable`` false) a confirm step in flight leaves no trace, so an
    interrupted turn then cannot rule an order out.
    """
    started, returned = commitment_steps(turn_id, user_id)
    base: dict[str, Any] = {"attempted": started, "reference": None, "total_usd": None, "checked_at": now_iso()}
    try:
        cart = await store.current_cart(session_id, user_id)
        row = await durable_order(str(cart["id"])) if cart else None
    except Exception:  # noqa: BLE001 - an unreadable store is an unknown outcome, never a denial
        logger.warning("outcome: could not read the order store", exc_info=True)
        return {**base, "state": "unknown", "note": "The order store could not be read."}, None
    if row:
        return {
            **base, "state": "committed", "reference": row.get("orderReference"),
            "total_usd": row.get("orderTotalUsd"), "note": "The order store holds an order for this cart.",
        }, row
    if (started and not returned) or (interrupted and not steps_observable):
        return {**base, "state": "unknown", "note": "A confirmation step started and did not report back."}, None
    return {**base, "state": "not_committed", "note": "The order store holds no order for this cart."}, None


async def pending_confirmation(session_id: str, user_id: str, cart_id: str) -> dict[str, Any] | None:
    """The newest unexpired hold this session prepared on this cart, as the approval card shows it."""
    now = time.time()
    holds = [
        row for row in await store.query("confirmations", user_id, limit=20)
        if row.get("userId") == user_id and row.get("sessionId") == session_id
        and row.get("cartId") == cart_id and row.get("status") == "pending"
        and float(row.get("expiresAt", 0)) > now
    ]
    if not holds:
        return None
    hold = max(holds, key=lambda row: float(row.get("createdAt") or 0))
    summary = hold.get("summary") or {}
    return {
        "awaiting_user_confirmation": True,
        "order_total_usd": hold.get("totalUsd"),
        "item_count": summary.get("item_count"),
        "line_count": summary.get("line_count"),
        "issued_at": iso(hold.get("createdAt")),
        "expires_at": iso(hold.get("expiresAt")),
        "server_now": now_iso(),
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
            return {"pending_confirmation": None, "order": public_order(row)}
        return {"pending_confirmation": await pending_confirmation(session_id, user_id, str(cart["id"])), "order": None}
    except Exception:  # noqa: BLE001 - the page still loads; the card simply is not restored
        logger.warning("outcome: could not restore commerce state", exc_info=True)
        return {**empty, "commerce_state": "unavailable"}
