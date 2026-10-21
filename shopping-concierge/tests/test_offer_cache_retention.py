"""Independent cache instances sharing a memory backend, not live Azure replicas."""

from __future__ import annotations

import asyncio
import importlib.util

import pytest

from shopping_concierge import offercache, store, telemetry

pytestmark = pytest.mark.usefixtures("clean_store")


@pytest.fixture
def replica():
    spec = importlib.util.spec_from_file_location(
        "shopping_concierge._other_offer_cache", offercache.__file__,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bind(user: str = "owner", session: str = "shared") -> None:
    store.set_current_user(user)
    telemetry.bind_session(session, user)


def _products(*ids: str, price: float = 10.0) -> list[dict]:
    return [{"product_id": item_id, "price_usd": price} for item_id in ids]


def _ids(products: list[dict]) -> list[str]:
    return [product["product_id"] for product in products]


@pytest.mark.parametrize("cold", [False, True])
async def test_shown_reads_the_persisted_presentation(replica, cold):
    _bind()
    await offercache.remember(_products("first", "second"), kind="product")
    reader = replica if cold else offercache
    assert _ids(await reader.shown()) == ["first", "second"]


async def test_new_search_on_another_replica_preserves_and_orders_earlier_results(replica):
    _bind()
    await offercache.remember(_products("old-first", "old-second"), kind="product")
    await offercache.remember(_products("middle"), kind="product")
    await replica.remember(_products("new-first", "new-second"), kind="product")
    expected = ["new-first", "new-second", "middle", "old-first", "old-second"]
    assert _ids(await replica.shown()) == expected
    assert _ids(await offercache.shown()) == expected
    offercache.reset()
    assert _ids(await offercache.shown()) == expected
    doc = await store.read("sessions", "ses-shared")
    assert doc is not None
    assert all("_unpersisted" not in entry for entry in doc["offers"].values())


async def test_warm_resolve_refreshes_a_listing_changed_elsewhere(replica):
    _bind()
    await offercache.remember(_products("same", price=10.0), kind="product")
    await replica.remember(_products("same", price=12.0), kind="product")
    assert (await offercache.resolve("same"))["price_usd"] == 12.0


@pytest.mark.parametrize("existing", [False, True])
async def test_concurrent_writers_do_not_replace_each_others_offers(replica, monkeypatch, existing):
    _bind()
    if existing:
        await offercache.remember(_products("base"), kind="product")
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

    monkeypatch.setattr(store, "read", racing_read)
    await asyncio.wait_for(asyncio.gather(
        offercache.remember(_products("left"), kind="product"),
        replica.remember(_products("right"), kind="product"),
    ), timeout=5)
    doc = await original_read("sessions", "ses-shared")
    assert doc is not None
    assert set(doc["offers"]) == ({"base", "left", "right"} if existing else {"left", "right"})
    assert reads >= 3
    assert set(_ids(await offercache.shown())) == set(doc["offers"])
    assert set(_ids(await replica.shown())) == set(doc["offers"])


@pytest.mark.parametrize("user,session", [("stranger", "shared"), ("owner", "different"),
                                        ("owner::shared", "")])
async def test_hydration_does_not_cross_owner_or_session(replica, user, session):
    _bind()
    await offercache.remember(_products("private"), kind="product")
    _bind(user, session)
    assert await replica.shown() == []
    assert await replica.resolve("private") is None


async def test_reads_neither_extend_expiry_nor_revive_expired_products(replica, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(offercache.time, "time", lambda: clock[0])
    _bind()
    await offercache.remember(_products("expires"), kind="product")
    before = await store.read("sessions", "ses-shared")
    assert _ids(await replica.shown()) == ["expires"]
    assert await store.read("sessions", "ses-shared") == before
    clock[0] += offercache.TTL_SECONDS + 0.1
    assert await replica.shown() == []
    assert await offercache.resolve("expires") is None
    assert await store.read("sessions", "ses-shared") == before


async def test_per_session_cap_matches_on_warm_and_cold_reads(replica, monkeypatch):
    monkeypatch.setattr(offercache, "MAX_PER_SESSION", 3)
    _bind()
    await offercache.remember(_products("a", "b", "c", "d", "e"), kind="product")
    assert _ids(await offercache.shown()) == ["c", "d", "e"]
    assert _ids(await replica.shown()) == ["c", "d", "e"]


async def test_failed_write_remains_local_and_is_reported(replica, monkeypatch):
    _bind()

    async def unavailable(*args, **kwargs):
        raise OSError("fixture persistence failure")

    monkeypatch.setattr(store, "create", unavailable)
    await offercache.remember(_products("local-only"), kind="product")
    assert _ids(await offercache.shown()) == ["local-only"]
    assert await replica.shown() == []
    assert await store.read("sessions", "ses-shared") is None
    assert "product_cache_persist_failed" in {
        event["name"] for event in telemetry.session_events("shared", owner="owner")
    }


async def test_read_failure_is_not_reported_as_an_empty_persisted_cache(monkeypatch):
    _bind()

    async def unavailable(*args, **kwargs):
        raise OSError("fixture read failure")

    monkeypatch.setattr(store, "read", unavailable)
    with pytest.raises(OSError, match="fixture read failure"):
        await offercache.shown()


async def test_legacy_session_document_is_read_without_rewriting_it(replica):
    _bind()
    now = offercache.time.time()
    before = await store.upsert("sessions", {
        "id": "ses-shared", "userId": "owner", "sessionId": "shared", "ttl": 7200,
        "offers": {
            "old": {"product_id": "old", "_expires": now + 100, "_batch": 8, "_rank": 0},
            "first": {"product_id": "first", "_expires": now + 100, "_batch": 9, "_rank": 0},
            "second": {"product_id": "second", "_expires": now + 100, "_batch": 9, "_rank": 1},
        },
    })
    assert _ids(await replica.shown()) == ["first", "second", "old"]
    assert await store.read("sessions", "ses-shared") == before


async def test_exhausted_conflicts_are_bounded_and_reported(replica, monkeypatch):
    _bind()
    await offercache.remember(_products("stored"), kind="product")
    writes = 0

    async def conflict(*args, **kwargs):
        nonlocal writes
        writes += 1
        assert kwargs["if_match"]
        raise store.PreconditionFailed("fixture conflict")

    monkeypatch.setattr(store, "upsert", conflict)
    await offercache.remember(_products("local-only"), kind="product")
    assert writes == 3
    assert _ids(await replica.shown()) == ["stored"]
    assert set(_ids(await offercache.shown())) == {"stored", "local-only"}
    assert "product_cache_persist_failed" in {
        event["name"] for event in telemetry.session_events("shared", owner="owner")
    }


async def test_missing_etag_is_not_an_unconditional_overwrite(replica, monkeypatch):
    _bind()
    await offercache.remember(_products("stored"), kind="product")
    original_read = store.read

    async def no_etag(*args, **kwargs):
        doc = await original_read(*args, **kwargs)
        if doc is not None:
            doc.pop("_etag", None)
        return doc

    monkeypatch.setattr(store, "read", no_etag)
    await offercache.remember(_products("local-only"), kind="product")
    assert _ids(await replica.shown()) == ["stored"]
    assert set(_ids(await offercache.shown())) == {"stored", "local-only"}
    assert "product_cache_persist_failed" in {
        event["name"] for event in telemetry.session_events("shared", owner="owner")
    }


async def test_deleted_persisted_entries_do_not_survive_in_a_warm_cache():
    _bind()
    await offercache.remember(_products("deleted"), kind="product")
    assert await store.delete("sessions", "ses-shared")
    assert await offercache.shown() == []
    assert await offercache.resolve("deleted") is None


async def test_another_completion_does_not_erase_an_inflight_failed_write(replica, monkeypatch):
    _bind()
    original_create = store.create
    entered = asyncio.Event()
    release = asyncio.Event()

    async def held_create(container, doc):
        if "local-only" in doc["offers"]:
            entered.set()
            await release.wait()
            raise OSError("fixture delayed write failure")
        return await original_create(container, doc)

    monkeypatch.setattr(store, "create", held_create)
    task = asyncio.create_task(offercache.remember(_products("local-only"), kind="product"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        await offercache.remember(_products("stored"), kind="product")
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=5)
    assert set(_ids(await offercache.shown())) == {"stored", "local-only"}
    assert _ids(await replica.shown()) == ["stored"]


async def test_cold_writer_advances_a_legacy_presentation_counter(replica):
    _bind()
    now = offercache.time.time()
    await store.upsert("sessions", {
        "id": "ses-shared", "userId": "owner", "sessionId": "shared", "ttl": 7200,
        "offers": {
            "old": {"product_id": "old", "_expires": now + 100, "_batch": 900, "_rank": 0},
        },
    })
    await replica.remember(_products("new-first", "new-second"), kind="product")
    assert _ids(await offercache.shown()) == ["new-first", "new-second", "old"]


async def test_cancellation_is_preserved_without_replaying_the_interrupted_write(replica, monkeypatch):
    _bind()
    original_create = store.create
    entered = asyncio.Event()

    async def blocked_create(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(store, "create", blocked_create)
    task = asyncio.create_task(offercache.remember(_products("interrupted"), kind="product"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert task.cancelled() and task.cancelling() == 1
    assert await replica.shown() == []
    events = telemetry.session_events("shared", owner="owner")
    assert any(event["name"] == "product_cache_persist_failed"
               and event["action"] == "interrupted" for event in events)
    monkeypatch.setattr(store, "create", original_create)
    await offercache.remember(_products("later"), kind="product")
    assert _ids(await replica.shown()) == ["later"]
