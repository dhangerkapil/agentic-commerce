"""The KPI drawer's events, kept where every replica can read them.

## Why this exists

:class:`telemetry.EventLog` is a file on the serving container's own disk. That is the
right sink for the evaluation harness and the KPI command line, which read one run's
log, and the wrong one for the drawer in a hosted deployment. The Container Apps API
scales to zero after a few idle minutes and can run more than one replica, and a
container's ``/tmp`` goes with it. So the drawer counted only what the replica answering
it had handled since it started, which after any pause was nothing.

Observed on 13 November 2026: an order approved at 23:36:20 UTC on one replica; that
replica was scaled to zero at 23:41:35; a new one started at 23:43:10 and answered the
drawer with one event and no order. Travel did the same that evening.

## What it does

When the store is durable, every record :mod:`telemetry` writes to the local log is also
offered here (:func:`telemetry.add_sink`). A background task gathers the records into
documents in the ``events`` container, at most :data:`CHUNK_EVENTS` to a document, and
``GET /api/kpi`` reads the documents of the last :func:`window_days` days and folds them
with the same :func:`kpi.report` the command line uses. The local file is unchanged, and
the command line, the evaluation harness and the tests still read it.

## What it deliberately does not do

* **Partition by shopper.** The partition value is a day bucket,
  ``kpi-events:<solution>:<YYYY-MM-DD>``, never a shopper id, and only the aggregate KPI
  endpoint reads the container. No tool, shopper route or planner path reads it, so the
  per-shopper isolation :mod:`store` is built on is untouched, and there is still no
  cross-partition query anywhere.
* **Keep what anybody said.** A feedback comment is replaced by :data:`WITHHELD`. The
  comment itself stays with its annotation; the KPI report counts comments and never
  reads them.
* **Get in the way.** Writes are best-effort and off the request path. A record that
  cannot be written is counted, logged and dropped; the local file still has it. Nothing
  here can fail a checkout.
* **Keep events for long.** Each document expires after :data:`EVENT_TTL_S`.

Switched by ``AC_KPI_STORE``: ``auto`` (the default) uses it when the store is durable,
``on`` and ``off`` force it. ``AC_KPI_WINDOW_DAYS`` sets the drawer's window: by default
every day the store keeps, :data:`MAX_WINDOW_DAYS`, so a demo shows the activity of the
weeks before it rather than an empty drawer after a quiet week.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import store, telemetry
from .config import settings

logger = logging.getLogger(__name__)

#: The container, declared in :data:`store.CONTAINERS` so provisioning creates it.
CONTAINER = "events"
BUCKET_PREFIX = "kpi-events"
#: Records per document, and the bytes they may take. Cosmos DB refuses an item above
#: 2 MB; half a megabyte leaves room for the envelope and for a record near the cap below.
CHUNK_EVENTS = 100
CHUNK_BYTES = 512 * 1024
#: A single record larger than this is not shared. None of the events this application
#: emits comes near it; the cap is what keeps one malformed record from failing a chunk.
MAX_EVENT_BYTES = 64 * 1024
FLUSH_INTERVAL_S = 2.0
#: Records waiting to be written. Beyond this they are dropped and counted: a store that
#: is down must not turn into a process that runs out of memory.
PENDING_MAX = 20_000
EVENT_TTL_S = 30 * 24 * 3600
#: The window, at most what the store keeps.
MAX_WINDOW_DAYS = EVENT_TTL_S // (24 * 3600)
DEFAULT_WINDOW_DAYS = MAX_WINDOW_DAYS
#: Documents read per day bucket, and records folded per report.
CHUNKS_PER_DAY = 5_000
MAX_EVENTS = 200_000
STOP_TIMEOUT_S = 5.0
WITHHELD = "[withheld: the comment is kept with its annotation]"
#: Fields that can hold somebody's own words. Only the feedback comment does today.
FREE_TEXT_FIELDS = ("explanation",)

_OFF = {"0", "off", "false", "no"}
_ON = {"1", "on", "true", "yes"}


def wanted() -> bool:
    """Whether this process should share its events: ``AC_KPI_STORE``, else a durable store."""
    flag = os.environ.get("AC_KPI_STORE", "auto").strip().lower()
    if flag in _OFF:
        return False
    if flag in _ON:
        return True
    if flag not in {"", "auto"}:
        logger.warning("AC_KPI_STORE=%r is not auto, on or off; treating it as auto", flag)
    return bool(getattr(store.backend(), "durable", False))


def window_days() -> int:
    raw = os.environ.get("AC_KPI_WINDOW_DAYS", "").strip()
    try:
        days = int(raw) if raw else DEFAULT_WINDOW_DAYS
    except ValueError:
        logger.warning("AC_KPI_WINDOW_DAYS=%r is not a number; using %d", raw, DEFAULT_WINDOW_DAYS)
        days = DEFAULT_WINDOW_DAYS
    return max(1, min(days, MAX_WINDOW_DAYS))


def bucket(day: date, solution: str | None = None) -> str:
    """The partition value for one day's records. A colon never appears in a shopper id."""
    return f"{BUCKET_PREFIX}:{solution or settings().solution}:{day.isoformat()}"


def _day_of(record: dict[str, Any]) -> date:
    try:
        stamp = datetime.fromisoformat(str(record.get("ts") or "").replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc).date()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).date()


def shareable(record: dict[str, Any]) -> dict[str, Any]:
    """The record as it may be shared: the same, less anybody's own words."""
    out = dict(record)
    for name in FREE_TEXT_FIELDS:
        if out.get(name):
            out[name] = WITHHELD
    return out


class EventSink:
    """Gathers records on the event loop and writes them as documents, in the background."""

    def __init__(self, loop: asyncio.AbstractEventLoop, *, solution: str,
                 interval_s: float = FLUSH_INTERVAL_S) -> None:
        self._loop = loop
        self._solution = solution
        self._interval = interval_s
        self._pending: list[tuple[str, dict[str, Any], int]] = []
        self._wake = asyncio.Event()
        self._flushing = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._stopping = False
        self._last_warning = 0.0
        self.written = 0
        self.failed = 0
        self.dropped = 0

    def offer(self, record: dict[str, Any]) -> None:
        """Called by :func:`telemetry._emit` for every record, on whichever thread emitted it.

        Serialised here, as the local file serialises it, so what is shared is the record as
        it was when it was emitted and not as a caller left it afterwards.
        """
        if self._closed:
            return
        try:
            line = json.dumps(shareable(record), default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            self.dropped += 1
            return
        size = len(line.encode("utf-8"))
        if size > MAX_EVENT_BYTES:
            self.dropped += 1
            return
        copy = json.loads(line)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._accept(copy, size)
            return
        try:
            self._loop.call_soon_threadsafe(self._accept, copy, size)
        except RuntimeError:
            self.dropped += 1

    def _accept(self, record: dict[str, Any], size: int) -> None:
        # No check on ``_closed`` here: a record offered before shutdown began may arrive
        # after it, and the final flush in :meth:`stop` still writes it.
        if len(self._pending) >= PENDING_MAX:
            self.dropped += 1
            return
        self._pending.append((bucket(_day_of(record), self._solution), record, size))
        if len(self._pending) >= CHUNK_EVENTS:
            self._wake.set()

    def start(self) -> None:
        self._task = self._loop.create_task(self._run(), name="kpi-event-sink")

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                await self.flush()
            except Exception:  # noqa: BLE001 - the loop outlives one bad batch
                logger.exception("kpi events: flush failed; records stay in the local log")

    async def flush(self) -> None:
        """Write everything waiting now. Safe to call from a request: one flush at a time."""
        async with self._flushing:
            while self._pending:
                await self._write(self._take())

    def _take(self) -> list[tuple[str, dict[str, Any], int]]:
        """One document's worth: the oldest record's day, by count and by size."""
        day = self._pending[0][0]
        taken: list[tuple[str, dict[str, Any], int]] = []
        rest: list[tuple[str, dict[str, Any], int]] = []
        total = 0
        for item in self._pending:
            if item[0] == day and len(taken) < CHUNK_EVENTS and total + item[2] <= CHUNK_BYTES:
                taken.append(item)
                total += item[2]
            else:
                rest.append(item)
        self._pending = rest
        return taken

    async def _write(self, batch: list[tuple[str, dict[str, Any], int]]) -> None:
        events = [record for _, record, _ in batch]
        stamps = sorted(str(e.get("ts") or "") for e in events if e.get("ts"))
        now = datetime.now(timezone.utc).isoformat()
        doc = {
            "id": f"evt-{uuid.uuid4().hex}",
            "userId": batch[0][0],
            "kind": "kpi_events",
            "solution": self._solution,
            "createdAt": stamps[0] if stamps else now,
            "updatedAt": stamps[-1] if stamps else now,
            "writer": telemetry.instance_id(),
            "count": len(events),
            "events": events,
            "ttl": EVENT_TTL_S,
        }
        try:
            await store.backend().upsert(CONTAINER, doc)
        except Exception as exc:  # noqa: BLE001 - best-effort, like the local file
            self.failed += len(events)
            if time.monotonic() - self._last_warning >= 60:
                self._last_warning = time.monotonic()
                logger.warning(
                    "kpi events: %d record(s) not shared (%s: %s); %d failed so far",
                    len(events), type(exc).__name__, exc, self.failed,
                )
            return
        self.written += len(events)

    async def stop(self, timeout_s: float = STOP_TIMEOUT_S) -> None:
        """Stop taking records and write what is waiting, within a bound."""
        self._closed = True
        self._stopping = True
        self._wake.set()
        try:
            if self._task is not None:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout_s)
            await asyncio.wait_for(self.flush(), timeout=timeout_s)
        except asyncio.TimeoutError:
            logger.warning("kpi events: %d record(s) still waiting at shutdown", len(self._pending))
        finally:
            if self._task is not None and not self._task.done():
                self._task.cancel()


_sink: EventSink | None = None


def active() -> bool:
    return _sink is not None


def current() -> EventSink | None:
    return _sink


async def start() -> EventSink | None:
    """Share this process's events, when :func:`wanted`. ``None`` when it is not."""
    global _sink
    if _sink is not None:
        return _sink
    if not wanted():
        return None
    sink = EventSink(asyncio.get_running_loop(), solution=settings().solution)
    sink.start()
    telemetry.add_sink(sink.offer)
    _sink = sink
    logger.info("kpi events: shared through the %r container; the drawer reads %d day(s)",
                CONTAINER, window_days())
    return sink


async def stop() -> None:
    global _sink
    sink, _sink = _sink, None
    if sink is None:
        return
    telemetry.remove_sink(sink.offer)
    await sink.stop()


def reset() -> None:
    """Forget the sink without writing anything. Test-support only."""
    global _sink
    if _sink is not None:
        telemetry.remove_sink(_sink.offer)
    _sink = None


async def window_events(*, days: int | None = None, now: datetime | None = None) -> list[dict[str, Any]] | None:
    """Every shared record of the last ``days`` days, oldest first; ``None`` when sharing is off.

    This process's own waiting records are written first, so a reading taken straight after
    an order counts it. Another replica's waiting records, at most a couple of seconds old,
    are counted on the next reading.
    """
    sink = _sink
    if sink is None:
        return None
    await sink.flush()
    span = days or window_days()
    today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    buckets = [bucket(today - timedelta(days=offset)) for offset in range(span)]
    pages = await asyncio.gather(*(
        store.backend().query(CONTAINER, value, limit=CHUNKS_PER_DAY, order_desc="createdAt")
        for value in buckets
    ))
    events = [
        record
        for page in pages
        for doc in page
        for record in (doc.get("events") or [])
        if isinstance(record, dict)
    ]
    events.sort(key=lambda record: str(record.get("ts") or ""))
    return events[-MAX_EVENTS:]


def provenance(days: int | None = None) -> dict[str, Any]:
    """What a report folded from :func:`window_events` covers, for its provenance block."""
    span = days or window_days()
    return {
        "shared": True,
        "window_days": span,
        "source": f"shared event store: the {CONTAINER} container, every replica, last {span} day(s)",
    }
