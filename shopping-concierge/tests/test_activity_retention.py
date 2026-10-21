"""Offline public-history controls; shared MemoryBackend is not a real replica test."""

from __future__ import annotations

import asyncio
import copy
import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

import pytest
from fastapi.testclient import TestClient

from shopping_concierge import activity, api, planner, store, telemetry

pytestmark = pytest.mark.usefixtures("clean_store")


def _bind(turn="t-one", user="owner", session="shared"):
    store.set_current_user(user)
    return telemetry.bind_session(session, user, turn)


def _emit(name="fixture", **fields):
    return telemetry.business_event(name, **fields)


def _frame(name, *, arguments=None):
    result = {
        "kind": "business", "name": name, "turn_id": "t-one",
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    if arguments is not None:
        result["arguments"] = arguments
    return result


def _base():
    return {
        "id": "act-shared", "userId": "owner", "sessionId": "shared", "version": 1,
        "ttl": activity.TTL_SECONDS, "expiresAt": activity.time.time() + activity.TTL_SECONDS,
        "truncated": False,
    }


async def test_cold_read_retains_public_frames_but_not_messages_tokens_or_raw_details():
    ctx = _bind()
    _emit("fixture", user_message="private message", reply="private reply",
          private_reasoning="private reasoning", confirmation_id="private confirmation")
    telemetry._emit("tool", "fixture_tool", arguments={
        "access_token": "fixture-not-a-real-token", "cost": Decimal("12.50"),
        "day": datetime(2026, 10, 1, tzinfo=timezone.utc),
    })
    telemetry.guardrail_event("tool_exception", action="contained", detail="private path")
    await activity.remember(ctx)
    warm = await activity.session_events("shared", owner="owner")
    telemetry._recent.clear()
    cold = await activity.session_events("shared", owner="owner")
    assert cold["events"] == warm["events"]
    assert cold["retention"]["local_only_events"] == 0
    assert cold["retention"]["backend_durable"] is False
    doc = await store.read("sessions", "act-shared", "owner")
    text = json.dumps(doc)
    for withheld in ("private message", "private reply", "private reasoning",
                     "private confirmation", "fixture-not-a-real-token", "private path"):
        assert withheld not in text
    assert doc["events"][1]["arguments"]["access_token"] == "[redacted]"
    assert doc["events"][1]["arguments"]["cost"] == 12.5
    assert doc["events"][1]["arguments"]["day"] == "2026-10-01T00:00:00+00:00"


async def test_merge_preserves_duplicate_multiplicity_without_renewing_an_unchanged_snapshot():
    ctx = _bind()
    stamp = datetime.now(timezone.utc).isoformat()
    _emit(ts=stamp)
    _emit(ts=stamp)
    await activity.remember(ctx)
    before = await store.read("sessions", "act-shared", "owner")
    await activity.remember(ctx)
    assert await store.read("sessions", "act-shared", "owner") == before
    assert len(before["events"]) == 2
    _emit(ts=stamp)
    await activity.remember(ctx)
    assert len((await store.read("sessions", "act-shared", "owner"))["events"]) == 3


async def test_new_cold_turn_does_not_erase_an_earlier_turn():
    first = _bind()
    _emit("first")
    await activity.remember(first)
    telemetry._recent.clear()
    second = _bind("t-two")
    _emit("second")
    await activity.remember(second)
    telemetry._recent.clear()
    result = await activity.session_events("shared", owner="owner")
    assert [event["name"] for event in result["events"]] == ["first", "second"]


@pytest.mark.parametrize("user,session", [
    ("stranger", "shared"), ("owner", "different"), ("owner::shared", "s"),
])
async def test_reads_do_not_cross_owner_or_session(user, session):
    ctx = _bind()
    _emit()
    await activity.remember(ctx)
    assert (await activity.session_events(session, owner=user))["events"] == []


async def test_reads_do_not_renew_expiry_or_revive_an_expired_local_tail(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(activity.time, "time", lambda: clock[0])
    ctx = _bind()
    _emit(ts=datetime.fromtimestamp(clock[0], timezone.utc).isoformat())
    await activity.remember(ctx)
    before = await store.read("sessions", "act-shared", "owner")
    assert (await activity.session_events("shared", owner="owner"))["events"]
    assert await store.read("sessions", "act-shared", "owner") == before
    clock[0] = before["expiresAt"]
    assert (await activity.session_events("shared", owner="owner"))["events"] == []


def test_actual_default_event_and_encoded_document_budgets():
    assert activity.MAX_EVENTS == 2000
    assert activity.MAX_DOCUMENT_BYTES == 1_048_576
    events = [_frame(f"e-{number}") for number in range(2005)]
    fitted = activity._fit(_base(), events)
    assert len(fitted["events"]) == 2000
    assert fitted["events"] == events[-2000:]
    assert fitted["truncated"] is True
    wide = [_frame(f"wide-{number}", arguments={"label": "\u20ac" * 100_000})
            for number in range(2)]
    assert len(activity._json({**_base(), "events": wide}).encode("utf-8")) > 1_048_576
    fitted = activity._fit(_base(), wide)
    assert fitted["events"] == wide[-1:]
    assert len(activity._json(fitted).encode("utf-8")) <= 1_048_576
    oversized = _frame("oversized", arguments={"label": "\u20ac" * 200_000})
    small = _frame("small")
    fitted = activity._fit(_base(), [small, oversized])
    assert fitted["events"] == [small]
    assert fitted["truncated"] is True


async def test_truncation_is_disclosed_on_a_cold_read(monkeypatch):
    monkeypatch.setattr(activity, "MAX_EVENTS", 3)
    ctx = _bind()
    for number in range(5):
        _emit(f"e-{number}")
    await activity.remember(ctx)
    telemetry._recent.clear()
    result = await activity.session_events("shared", owner="owner")
    assert [event["name"] for event in result["events"]] == ["e-2", "e-3", "e-4"]
    assert result["retention"]["truncated"] is True
    assert "omitted" in result["notice"]


@pytest.mark.parametrize("field,value", [
    ("id", "act-other"), ("userId", "other"), ("sessionId", "other"),
    ("version", True), ("version", 2), ("truncated", "false"),
    ("expiresAt", float("inf")), ("expiresAt", True), ("events", "not-events"),
])
async def test_present_corrupt_or_mismatched_history_is_not_absence(monkeypatch, field, value):
    ctx = _bind()
    _emit()
    await activity.remember(ctx)
    original = await store.read("sessions", "act-shared", "owner")
    changed = copy.deepcopy(original)
    changed[field] = value

    async def corrupted(*args, **kwargs):
        return changed

    monkeypatch.setattr(store, "read", corrupted)
    with pytest.raises(ValueError):
        await activity.session_events("shared", owner="owner")


async def test_unavailable_read_preserves_the_original_error(monkeypatch):
    _bind()
    error = OSError("fixture read failure")

    async def unavailable(*args, **kwargs):
        raise error

    monkeypatch.setattr(store, "read", unavailable)
    with pytest.raises(OSError) as raised:
        await activity.session_events("shared", owner="owner")
    assert raised.value is error


async def test_failed_write_is_reported_without_retry_or_false_ownership(monkeypatch):
    ctx = _bind()
    _emit()
    writes = 0

    async def unavailable(*args, **kwargs):
        nonlocal writes
        writes += 1
        raise OSError("fixture write failure")

    monkeypatch.setattr(store, "create", unavailable)
    await activity.remember(ctx)
    assert writes == 1
    assert await store.read("sessions", "act-shared", "owner") is None
    failures = [record for record in telemetry.session_events("shared", owner="owner")
                if record["name"] == "activity_persist_failed"]
    assert len(failures) == 1 and failures[0]["ownership_evidence"] is False
    assert (await activity.session_events("shared", owner="owner"))["retention"]["local_only_events"] > 0


async def test_cooperative_timeout_is_reported_without_leaving_a_write_task(monkeypatch):
    ctx = _bind()
    _emit()
    monkeypatch.setattr(activity, "WRITE_TIMEOUT_S", 0.1)
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(store, "create", blocked)
    started = time.perf_counter()
    await activity.remember(ctx)
    elapsed = time.perf_counter() - started
    assert entered.is_set() and 0.08 <= elapsed < 2
    assert await store.read("sessions", "act-shared", "owner") is None
    assert not [task for task in asyncio.all_tasks()
                if task is not asyncio.current_task() and not task.done()]


async def test_external_cancellation_is_not_converted_to_success(monkeypatch):
    ctx = _bind()
    _emit()
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(store, "create", blocked)
    task = asyncio.create_task(activity.remember(ctx))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert task.cancelled() and task.cancelling() == 1
    assert await store.read("sessions", "act-shared", "owner") is None


@pytest.mark.parametrize("existing", [False, True])
async def test_disjoint_stale_writers_merge_under_create_or_etag_races(monkeypatch, existing):
    if existing:
        ctx = _bind()
        _emit("base")
        await activity.remember(ctx)
    original_read = store.read
    both_read = asyncio.Event()
    reads = 0

    async def racing_read(*args, **kwargs):
        nonlocal reads
        doc = await original_read(*args, **kwargs)
        reads += 1
        if reads <= 2:
            if reads == 2:
                both_read.set()
            await both_read.wait()
        return doc

    async def writer(turn):
        telemetry._recent.clear()
        ctx = _bind(turn)
        _emit(turn)
        await activity.remember(ctx)

    monkeypatch.setattr(store, "read", racing_read)
    await asyncio.wait_for(asyncio.gather(writer("left"), writer("right")), timeout=5)
    doc = await original_read("sessions", "act-shared", "owner")
    assert {event["name"] for event in doc["events"]} == (
        {"base", "left", "right"} if existing else {"left", "right"}
    )
    assert reads >= 3


@pytest.mark.parametrize("endpoint", ["/api/chat", "/api/chat/stream"])
def test_both_http_turn_paths_restore_exact_activity_after_clearing_the_local_tail(endpoint):
    with TestClient(api.create_app()) as client:
        reply = client.post(endpoint, json={"message": "Hello", "session_id": "reopen"})
        assert reply.status_code == 200
        first = client.get("/api/session/reopen").json()
        assert first["activity"]
        telemetry._recent.clear()
        second = client.get("/api/session/reopen").json()
        assert second["activity"] == first["activity"]
        assert second["activity_retention"]["local_only_events"] == 0
        assert second["activity_retention"]["backend_durable"] is False
        assert isinstance(second["activity_notice"], str) and second["activity_notice"]


async def test_rejected_turn_is_retained_but_an_interrupted_turn_starts_no_history_write(monkeypatch):
    concierge = planner.Concierge()
    result = await concierge.turn(" ", session_id="rejected", user_id="owner")
    assert result.error
    assert await store.read("sessions", "act-rejected", "owner") is not None
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(concierge, "_offline_turn", blocked)
    task = asyncio.create_task(concierge.turn("Hello", session_id="interrupted", user_id="owner"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert task.cancelled() and task.cancelling() == 1
    assert await store.read("sessions", "act-interrupted", "owner") is None


async def test_wire_conversion_cannot_reintroduce_a_secret_argument():
    class Label(Enum):
        value_from_adapter = "Bearer " + "a" * 40

    ctx = _bind()
    telemetry._emit("tool", "fixture", arguments={"label": Label.value_from_adapter})
    await activity.remember(ctx)
    saved = await store.read("sessions", "act-shared", "owner")
    assert saved["events"][0]["arguments"]["label"] == "[redacted]"


@pytest.mark.parametrize("field,value", [
    ("ts", None), ("ts", "2026-01-01T00:00:00"), ("kind", ""),
    ("turn_id", None), ("access_token", "fixture-not-a-real-token"),
])
async def test_partial_or_non_public_stored_events_are_refused(monkeypatch, field, value):
    ctx = _bind()
    _emit()
    await activity.remember(ctx)
    doc = await store.read("sessions", "act-shared", "owner")
    doc["events"][0][field] = value

    async def changed(*args, **kwargs):
        return doc

    monkeypatch.setattr(store, "read", changed)
    with pytest.raises(ValueError):
        await activity.session_events("shared", owner="owner")


async def test_confirmed_conflict_retries_are_bounded_and_keep_the_stored_history(monkeypatch):
    ctx = _bind()
    _emit("saved")
    await activity.remember(ctx)
    before = await store.read("sessions", "act-shared", "owner")
    writes = 0

    async def conflict(*args, **kwargs):
        nonlocal writes
        writes += 1
        assert kwargs["if_match"] == before["_etag"]
        raise store.PreconditionFailed("fixture conflict")

    monkeypatch.setattr(store, "upsert", conflict)
    _emit("new")
    await activity.remember(ctx)
    assert writes == 3
    assert await store.read("sessions", "act-shared", "owner") == before


async def test_flag_only_write_preserves_expiry_and_the_exact_final_byte_budget(monkeypatch):
    clock = [100.123456]
    monkeypatch.setattr(activity.time, "time", lambda: clock[0])
    ctx = _bind()
    stamp = datetime.fromtimestamp(clock[0], timezone.utc).isoformat()
    _emit("small", ts=stamp)
    await activity.remember(ctx)
    old = await store.read("sessions", "act-shared", "owner")
    body = {key: value for key, value in old.items() if not key.startswith("_")}
    limit = len(activity._json(body).encode("utf-8")) - 3
    monkeypatch.setattr(activity, "MAX_DOCUMENT_BYTES", limit)
    clock[0] = 200.0
    telemetry._emit("tool", "huge", arguments={"label": "x" * 2000},
                    ts=datetime.fromtimestamp(clock[0], timezone.utc).isoformat())
    await activity.remember(ctx)
    saved = await store.read("sessions", "act-shared", "owner")
    body = {key: value for key, value in saved.items() if not key.startswith("_")}
    assert saved["expiresAt"] == old["expiresAt"]
    assert saved["truncated"] is True
    assert len(activity._json(body).encode("utf-8")) <= limit


async def test_a_new_turn_does_not_revive_expired_events_from_a_warm_process(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(activity.time, "time", lambda: clock[0])
    ctx = _bind()
    _emit("expired", ts=datetime.fromtimestamp(clock[0], timezone.utc).isoformat())
    await activity.remember(ctx)
    clock[0] += activity.TTL_SECONDS + 1
    ctx = _bind("t-new")
    _emit("fresh", ts=datetime.fromtimestamp(clock[0], timezone.utc).isoformat())
    await activity.remember(ctx)
    saved = await store.read("sessions", "act-shared", "owner")
    assert [event["name"] for event in saved["events"]] == ["fresh"]
    assert [event["name"] for event in (await activity.session_events(
        "shared", owner="owner",
    ))["events"]] == ["fresh"]
