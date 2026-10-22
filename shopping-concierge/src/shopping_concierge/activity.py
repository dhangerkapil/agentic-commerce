"""Bounded, owner-scoped retention of the UI's public activity, not a transcript.

The existing sessions container holds one ``act-<session_id>`` snapshot per owner.
New observed activity renews the same one-day lifetime used by conversation pointers.
Reads do not renew it. At most 2,000 events and 1 MiB of ASCII-escaped JSON are kept;
omission and process-local fallback are reported to the reconnecting client.

This does not persist messages, responses, private reasoning, raw traces or credential tokens.
It retains the existing public projection, including re-redacted tool arguments.
It is not the KPI ledger, turn-ownership evidence, or native service settlement.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import Counter
from datetime import datetime
from typing import Any

from azure.core.exceptions import AzureError
from fastapi.encoders import jsonable_encoder

from . import policy, store, telemetry
from .conversation import TTL_SECONDS

MAX_EVENTS = 2000
MAX_DOCUMENT_BYTES = 1_048_576
WRITE_TIMEOUT_S = 5.0
#: What the browser is told about Decision-1 events: the model, never the deployment.
DECISION_MODEL_LABEL = "Microsoft Decision-1"

PUBLIC_EVENT_FIELDS = frozenset({
    "kind", "name", "status", "duration_ms", "capability", "count",
    "products_returned", "total_usd", "within_budget", "can_fulfil",
    "error_code", "action", "injected_fault", "mode",
    "cart_id", "product_id", "quantity", "line_count", "item_count",
    "subtotal_usd", "order_total_usd", "order_reference",
    "code", "discount_usd", "saved_usd", "promo_code",
    "budget_usd", "over_by_usd", "remedies", "winner_id",
    "prompt_tokens", "completion_tokens", "total_tokens", "model",
    "score", "label", "scale", "source", "actor", "correlated",
    "specialist", "decision_purpose", "decision_question", "decision_type",
    "choice", "probability", "probabilities", "margin", "noul", "usage_measured",
    "candidate_id", "score_max",
    # The server's own verdict on a decision, and what a halted turn's refusals trace back to.
    "verdict", "threshold", "margin_threshold", "step", "cause",
})


def public_event(record: dict[str, Any]) -> dict[str, Any]:
    out = {key: value for key, value in record.items() if key in PUBLIC_EVENT_FIELDS}
    if out.get("model") and str(record.get("name", "")).startswith("decision_"):
        out["model"] = DECISION_MODEL_LABEL
    out["ts"] = record.get("ts")
    out["turn_id"] = record.get("turn_id")
    arguments = record.get("arguments")
    if isinstance(arguments, dict):
        out["arguments"] = policy.redact(arguments)
    if record.get("kind") == "guardrail":
        out["detail"] = policy.describe_guardrail(str(record.get("name", "")))
    return out


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)


def _timestamp(event: dict[str, Any]) -> float:
    value = event.get("ts")
    if not isinstance(value, str):
        raise ValueError("Activity timestamps must be strings")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Activity timestamps must include a timezone")
    return stamp.timestamp()


def _local(session_id: str, owner: str) -> list[dict[str, Any]]:
    events = [
        public_event(jsonable_encoder(public_event(record)))
        for record in telemetry.session_events(session_id, owner=owner)
    ]
    cutoff = time.time() - TTL_SECONDS
    return [event for event in events if _timestamp(event) > cutoff]


def _merge(
    stored: list[dict[str, Any]], observed: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    remaining = Counter(_json(event) for event in stored)
    merged = list(stored)
    for event in observed:
        key = _json(event)
        if remaining[key]:
            remaining[key] -= 1
        else:
            merged.append(event)
    return sorted(merged, key=_timestamp)


def _fit(doc: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    candidate = {**doc, "events": [], "truncated": False}
    size = len(_json(candidate).encode("utf-8"))
    if size > MAX_DOCUMENT_BYTES:
        raise ValueError("Activity metadata exceeds the document budget")
    kept: list[dict[str, Any]] = []
    truncated = doc["truncated"]
    for event in reversed(events):
        extra = len(_json(event).encode("utf-8")) + (2 if kept else 0)
        if len(kept) >= MAX_EVENTS or size + extra > MAX_DOCUMENT_BYTES:
            truncated = True
            continue
        kept.append(event)
        size += extra
    candidate["events"] = list(reversed(kept))
    candidate["truncated"] = truncated
    return candidate


async def _read(session_id: str, owner: str) -> dict[str, Any] | None:
    if not isinstance(session_id, str) or not session_id or not isinstance(owner, str) or not owner:
        raise ValueError("Activity reads require an owner and session")
    doc = await store.read("sessions", f"act-{session_id}", owner)
    if doc is None:
        return None
    if (
        not isinstance(doc, dict)
        or doc.get("id") != f"act-{session_id}" or doc.get("userId") != owner
        or doc.get("sessionId") != session_id or type(doc.get("version")) is not int
        or doc["version"] != 1 or type(doc.get("truncated")) is not bool
        or not isinstance(doc.get("events"), list)
        or type(doc.get("expiresAt")) not in (int, float)
        or not math.isfinite(doc["expiresAt"])
    ):
        raise ValueError("Invalid or mismatched stored activity")
    allowed = PUBLIC_EVENT_FIELDS | {"ts", "turn_id", "arguments", "detail"}
    for event in doc["events"]:
        if not isinstance(event, dict) or set(event) - allowed:
            raise ValueError("Stored activity contains non-public fields")
        if not all(isinstance(event.get(key), str) and event[key]
                   for key in ("turn_id", "kind", "name")):
            raise ValueError("Stored activity has no turn identity or event type")
        _timestamp(event)
        _json(event)
    return doc


async def remember(ctx: telemetry.SessionContext) -> None:
    """Retain public activity; retry only a confirmed conditional-write conflict."""
    try:
        if not all(isinstance(value, str) and value for value in (
            ctx.session_id, ctx.user_id, ctx.turn_id,
        )):
            raise ValueError("Activity writes require the bound turn identity")
        observed = _local(ctx.session_id, ctx.user_id)
        if not observed:
            return
        async with asyncio.timeout(WRITE_TIMEOUT_S):
            for _ in range(3):
                current = await _read(ctx.session_id, ctx.user_id)
                now = time.time()
                active = current is not None and current["expiresAt"] > now
                stored = [public_event(event) for event in current["events"]] if active else []
                doc = _fit({
                    "id": f"act-{ctx.session_id}", "userId": ctx.user_id,
                    "sessionId": ctx.session_id, "version": 1,
                    "expiresAt": now + TTL_SECONDS, "ttl": TTL_SECONDS,
                    "truncated": current["truncated"] if active else False,
                }, _merge(stored, observed))
                if active and doc["events"] == stored:
                    if doc["truncated"] == current["truncated"]:
                        return
                    doc["expiresAt"] = current["expiresAt"]
                    doc["ttl"] = max(1, math.ceil(current["expiresAt"] - now))
                    doc = _fit(doc, doc["events"])
                if current is None:
                    if not await store.create("sessions", doc):
                        continue
                else:
                    etag = str(current.get("_etag") or "")
                    if not etag:
                        raise ValueError("Stored activity has no etag")
                    try:
                        await store.upsert("sessions", doc, if_match=etag)
                    except store.PreconditionFailed:
                        continue
                return
            raise store.PreconditionFailed("Activity changed on all three write attempts")
    except asyncio.CancelledError:
        _failed(ctx, "interrupted", "Activity persistence was cancelled; outcome is unconfirmed.")
        raise
    except (AzureError, OSError, RuntimeError, ValueError, TypeError, store.PreconditionFailed) as exc:
        _failed(ctx, "degraded", f"{type(exc).__name__}: {exc}")


def _failed(ctx: telemetry.SessionContext, action: str, detail: str) -> None:
    telemetry.guardrail_event(
        "activity_persist_failed", action=action, detail=detail,
        session_id=ctx.session_id, user_id=ctx.user_id, turn_id=ctx.turn_id,
        ownership_evidence=False,
    )


async def session_events(session_id: str, *, owner: str) -> dict[str, Any]:
    """A scoped read-through view; a failed/corrupt read is not an empty history."""
    current = await _read(session_id, owner)
    now = time.time()
    active = current is not None and current["expiresAt"] > now
    stored = [public_event(event) for event in current["events"]] if active else []
    view = _fit({
        "id": f"act-{session_id}", "userId": owner, "sessionId": session_id,
        "version": 1, "expiresAt": current["expiresAt"] if active else now,
        "ttl": TTL_SECONDS, "truncated": current["truncated"] if active else False,
    }, _merge(stored, _local(session_id, owner)))
    remaining = Counter(_json(event) for event in stored)
    volatile = 0
    for event in view["events"]:
        key = _json(event)
        if remaining[key]:
            remaining[key] -= 1
        else:
            volatile += 1
    notices = []
    if view["truncated"]:
        notices.append("Older or oversized activity was omitted from this bounded history.")
    if not store.backend().durable and view["events"]:
        notices.append("This offline store does not retain activity across process restarts.")
    elif volatile:
        notices.append("Some activity is available only on this instance and may disappear after a restart.")
    if not view["events"]:
        notices.append("No recent activity is retained here; it may have expired.")
    return {
        "events": view["events"], "notice": " ".join(notices),
        "retention": {
            "ttl_seconds": TTL_SECONDS, "max_events": MAX_EVENTS,
            "max_document_bytes": MAX_DOCUMENT_BYTES, "truncated": view["truncated"],
            "backend_durable": store.backend().durable, "local_only_events": volatile,
            "expires_at": current["expiresAt"] if active else None,
        },
    }
