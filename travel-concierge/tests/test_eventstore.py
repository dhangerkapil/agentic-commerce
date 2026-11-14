"""The KPI drawer counts every replica's activity, not only the replica that answers it.

The hosted API scales to zero after a few idle minutes, and each replica's event log is a
file on its own disk. On 13 November 2026 a booking approved on one replica was missing
from the drawer a few minutes later, because a new, empty replica answered it. These tests
run a booking through one app, then read the drawer from a second app whose local log is
empty, over a store both share, as a database outlives the processes that use it.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, eventstore, kpi, planner, store, telemetry
from travel_concierge.agent import CLIENT_USER_HEADER

PLAN = "Plan a week in Barcelona from Lisbon in April for two, budget 4500"
TRAVELLER = "kpi-traveller"


def _turn(client: TestClient, message: str, session: str) -> dict:
    return client.post(
        "/api/chat", json={"message": message, "session_id": session},
        headers={CLIENT_USER_HEADER: TRAVELLER},
    ).json()


def _book(client: TestClient, session: str) -> dict:
    _turn(client, PLAN, session)
    _turn(client, "book it", session)
    body = _turn(client, "yes, confirm the booking", session)
    assert body["booking"]["confirmed"] is True, "the offline journey did not book"
    return body


def _stage(report: dict, key: str) -> int:
    return next(row["sessions"] for row in report["funnel"] if row["key"] == key)


def _new_replica(monkeypatch, tmp_path, kept) -> None:
    """A fresh process: its own empty log, tail and concierge; the database is the same."""
    monkeypatch.setenv("AC_TELEMETRY_DIR", str(tmp_path / "replica-2"))
    telemetry._event_log = None
    telemetry._recent.clear()
    planner.reset_concierge()
    store._backend = kept


def _shared_docs(kept) -> list[dict]:
    return [doc for doc in kept._data[eventstore.CONTAINER].values()]


def test_a_booking_made_on_one_replica_is_counted_by_the_next(clean_store, monkeypatch, tmp_path):
    monkeypatch.setenv("AC_KPI_STORE", "on")
    with TestClient(api.create_app()) as first:
        kept = store.backend()
        _book(first, "s-kpi-first")
        seen_first = first.get("/api/kpi").json()
    assert seen_first["provenance"]["shared"] is True
    assert _stage(seen_first, "booking_completed") == 1

    _new_replica(monkeypatch, tmp_path, kept)
    assert kpi.load_events() == [], "the second replica's own log must start empty"
    with TestClient(api.create_app()) as second:
        seen_next = second.get("/api/kpi").json()
        markdown = second.get("/api/kpi/markdown").json()["markdown"]

    assert _stage(seen_next, "booking_completed") == 1, "the booking went with the replica that took it"
    assert _stage(seen_next, "discovered") == 1 and _stage(seen_next, "itinerary_created") == 1
    assert seen_next["business_kpis"]["bookings"] == 1
    assert seen_next["provenance"]["shared"] is True
    assert seen_next["provenance"]["window_days"] == eventstore.DEFAULT_WINDOW_DAYS
    assert "| Counted from | shared event store" in markdown


def test_it_is_off_without_a_durable_store(clean_store, monkeypatch):
    monkeypatch.delenv("AC_KPI_STORE", raising=False)
    with TestClient(api.create_app()) as client:
        assert not eventstore.active(), "an in-memory store is not shared with anybody"
        _turn(client, "hello", "s-local")
        body = client.get("/api/kpi").json()
        kept = store.backend()

    assert "shared" not in body["provenance"]
    assert body["provenance"]["sessions"] >= 1, "the local log is still what the drawer reads"
    assert _shared_docs(kept) == []


def test_records_are_kept_by_day_and_never_by_traveller(clean_store, monkeypatch):
    monkeypatch.setenv("AC_KPI_STORE", "on")
    with TestClient(api.create_app()) as client:
        kept = store.backend()
        body = _book(client, "s-kpi-buckets")
        report = client.get("/api/kpi").json()

    docs = _shared_docs(kept)
    assert docs, "nothing was shared"
    today = eventstore.bucket(datetime.now(timezone.utc).date())
    assert {doc["userId"] for doc in docs} == {today}
    assert all(doc["ttl"] == eventstore.EVENT_TTL_S for doc in docs)
    assert all(len(doc["events"]) <= eventstore.CHUNK_EVENTS for doc in docs)
    assert all(doc["userId"] != TRAVELLER for doc in docs)

    # Still an aggregate: nothing that names a session, a traveller or a booking survives the fold.
    published = json.dumps(report)
    for identifier in ("s-kpi-buckets", TRAVELLER, body["booking"]["booking_reference"]):
        assert identifier not in published


def test_a_comment_is_counted_and_never_shared(clean_store, monkeypatch):
    monkeypatch.setenv("AC_KPI_STORE", "on")
    comment = "the hotel was far from the old town"
    with TestClient(api.create_app()) as client:
        kept = store.backend()
        turn = _turn(client, PLAN, "s-kpi-fb")["turn_id"]
        posted = client.post("/api/feedback", json={
            "turn_id": turn, "metric": "task_completion", "score": 1,
            "session_id": "s-kpi-fb", "comment": comment,
        }, headers={CLIENT_USER_HEADER: TRAVELLER})
        assert posted.status_code == 200
        report = client.get("/api/kpi").json()

    shared = json.dumps(_shared_docs(kept))
    assert comment not in shared
    assert eventstore.WITHHELD in shared
    rows = report["human_feedback"]["by_metric"]["task_completion"]
    assert rows["responses"] == 1 and rows["with_comment"] == 1


def test_a_store_that_refuses_writes_never_reaches_the_caller(clean_store, monkeypatch):
    monkeypatch.setenv("AC_KPI_STORE", "on")
    with TestClient(api.create_app()) as client:
        kept = store.backend()
        original = kept.upsert

        async def refusing(container, doc, **kwargs):
            if container == eventstore.CONTAINER:
                raise RuntimeError("the store is down")
            return await original(container, doc, **kwargs)

        monkeypatch.setattr(kept, "upsert", refusing)
        sink = eventstore.current()
        assert sink is not None
        written_before = sink.written
        reply = client.post("/api/chat", json={"message": PLAN, "session_id": "s-kpi-down"},
                            headers={CLIENT_USER_HEADER: TRAVELLER})
        assert reply.status_code == 200 and reply.json()["reply"]
        assert client.get("/api/kpi").status_code == 200

    assert sink.failed > 0 and sink.written == written_before
    assert any(r.get("session_id") == "s-kpi-down" for r in kpi.load_events()), "the local log still has it"


def test_an_unreadable_store_falls_back_to_this_process(clean_store, monkeypatch):
    monkeypatch.setenv("AC_KPI_STORE", "on")
    with TestClient(api.create_app()) as client:
        kept = store.backend()
        _turn(client, PLAN, "s-kpi-fallback")
        original = kept.query

        async def unreadable(container, user_id, **kwargs):
            if container == eventstore.CONTAINER:
                raise RuntimeError("the store is unreachable")
            return await original(container, user_id, **kwargs)

        monkeypatch.setattr(kept, "query", unreadable)
        body = client.get("/api/kpi").json()

    assert "shared" not in body["provenance"], "a local count must not be labelled as everyone's"
    assert body["provenance"]["sessions"] >= 1


def test_the_window_covers_its_days_and_no_more(clean_store, monkeypatch):
    monkeypatch.setenv("AC_KPI_STORE", "on")
    monkeypatch.setenv("AC_KPI_WINDOW_DAYS", "7")
    now = datetime(2026, 11, 13, 23, 50, tzinfo=timezone.utc)

    async def scenario() -> list[dict]:
        await eventstore.start()
        try:
            for age, name in ((0, "today"), (6, "six-days"), (7, "seven-days")):
                day = now.date() - timedelta(days=age)
                await store.backend().upsert(eventstore.CONTAINER, {
                    "id": f"evt-{name}", "userId": eventstore.bucket(day), "createdAt": day.isoformat(),
                    "events": [{"ts": f"{day.isoformat()}T12:00:00+00:00", "name": name}],
                })
            return await eventstore.window_events(now=now)
        finally:
            await eventstore.stop()

    assert [e["name"] for e in asyncio.run(scenario())] == ["six-days", "today"]


@pytest.mark.parametrize(("raw", "days"), [("", 30), ("0", 1), ("3", 3), ("99", 30), ("week", 30)])
def test_the_window_setting_is_bounded(monkeypatch, raw, days):
    monkeypatch.setenv("AC_KPI_WINDOW_DAYS", raw)
    assert eventstore.window_days() == days


def test_a_start_up_record_is_not_a_session():
    """Work outside any request runs in an ``anon-`` pseudo-session. Each replica start was
    counted as a session of its own, in mode "unknown", which also tripped the mixed-modes
    warning: seen live on 14 November, 2 sessions for 1 conversation."""
    events = [
        {"ts": "2026-11-14T00:23:58+00:00", "kind": "model", "name": "chat",
         "session_id": "anon-1a2b3c4d", "execution_mode": "unknown"},
        {"ts": "2026-11-14T00:25:46+00:00", "kind": "business", "name": "turn_completed",
         "session_id": "s-real", "turn_id": "t1", "mode": "live", "duration_ms": 1200},
    ]
    provenance = kpi.report(events=events)["provenance"]
    assert provenance["sessions"] == 1
    assert provenance["execution_modes"] == ["live"] and provenance["mixed_modes"] is False


def test_records_from_another_thread_are_shared_and_chunked(clean_store, monkeypatch):
    monkeypatch.setenv("AC_KPI_STORE", "on")

    async def scenario() -> tuple[list[dict], eventstore.EventSink]:
        sink = await eventstore.start()
        try:
            worker = threading.Thread(target=lambda: [
                telemetry.business_event("itinerary_updated", sequence=n) for n in range(eventstore.CHUNK_EVENTS + 20)
            ])
            worker.start()
            worker.join()
            telemetry.business_event("itinerary_updated", padding="x" * (eventstore.MAX_EVENT_BYTES + 1))
            await asyncio.sleep(0)
            await sink.flush()
            return list(store.backend()._data[eventstore.CONTAINER].values()), sink
        finally:
            await eventstore.stop()

    docs, sink = asyncio.run(scenario())
    sizes = sorted(len(doc["events"]) for doc in docs)
    assert sizes == [20, eventstore.CHUNK_EVENTS]
    assert sink.dropped == 1, "the oversized record is dropped, not allowed to fail its chunk"
