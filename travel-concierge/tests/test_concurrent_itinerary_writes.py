"""Two tool calls in one assistant message, and only one of them survives the write.

This is the defect the deployed service actually showed: the model wanted a flight *and*
a hotel, emitted both ``add_to_itinerary`` calls in a single message, the framework ran
the batch concurrently, and each call read the same itinerary, appended its own offer and
wrote the whole document back. The second write erased the first one's item. Both calls
returned ``ok``. Nothing was logged, nothing was retried, and the trip simply reached
pricing with the hotel missing.

That last property is what these tests are really pinning. A lost update does not
announce itself — it reports success — so the only way to catch a regression here is to
read the store afterwards and compare it against what the two callers were told.

Every test in this file is paired with a control that puts the pre-fix world back and
asserts the defect returns. A concurrency test that has never been shown to fail is not
evidence of anything: it may be green because the race never happened, because the
barrier fired on a call the code does not make, or because the tool errored and the
assertion counted that as a pass. All three of those were observed while this file was
being written.
"""

from __future__ import annotations

import asyncio
from typing import Any

from travel_concierge import store
from travel_concierge.tools import flights as flights_mod
from travel_concierge.tools import hotels as hotels_mod
from travel_concierge.tools import itinerary as itinerary_mod

DESTINATION = "Barcelona"
ORIGIN = "Edinburgh"
DEPART = "2027-06-15"
RETURN = "2027-06-18"


class _OneShotBarrier:
    """Hold the first read of each of two coroutines, and count who arrived.

    ``MemoryBackend``'s methods are ``async def`` with nothing awaited inside them, so two
    coroutines under ``asyncio.gather`` never interleave on them: the first runs from
    ``_load`` straight through to ``_save`` without yielding, and the second is not entered
    until it has finished. A "concurrency" test written against that backend is two
    sequential calls with extra syntax, and it passes whether or not the code under it is
    safe. Against Cosmos every one of those calls is network I/O and the interleaving is
    the ordinary case, so this is not manufacturing a defect — it is restoring the
    suspension point the real backend has and the double does not.

    One-shot, and that is load-bearing. Only the *first* read of each coroutine is held,
    because the whole point of the fix is that the loser of the race re-reads and tries
    again — and a retry that hit the barrier a second time would wait forever for a party
    that is never coming. A harness that deadlocks on the fixed code proves nothing about
    the fixed code.

    ``met`` is asserted by every test here. Without it, a barrier patched onto a call the
    code under test never makes produces a green run that means nothing at all.
    """

    def __init__(self, container: str, parties: int = 2) -> None:
        self.container = container
        self.parties = parties
        self.met = 0
        self._barrier = asyncio.Barrier(parties)
        self._seen = 0
        self._real_read = store.read

    async def _read(self, container: str, item_id: str, user_id: str | None = None) -> Any:
        doc = await self._real_read(container, item_id, user_id)
        if container == self.container and self._seen < self.parties:
            self._seen += 1
            try:
                await asyncio.wait_for(self._barrier.wait(), timeout=10)
            except (TimeoutError, asyncio.BrokenBarrierError):
                return doc
            self.met += 1
        return doc

    def __enter__(self) -> _OneShotBarrier:
        store.read = self._read  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: object) -> None:
        store.read = self._real_read  # type: ignore[assignment]


async def _trip_with_two_offers() -> tuple[str, str, str]:
    """A real itinerary and two real offers of different kinds. Returns their ids.

    Built through the search tools rather than assembled by hand so the offers are in the
    offer cache the way the product puts them there — ``add_to_itinerary`` resolves by id
    and refuses anything it was not shown, so a hand-built offer would be refused for a
    reason that has nothing to do with what is under test.
    """
    trip = await itinerary_mod.create_itinerary(
        destination=DESTINATION, start_date=DEPART, end_date=RETURN, travellers=1,
    )
    itinerary_id = trip["itinerary"]["itinerary_id"]

    found_flights = await flights_mod.search_flights(
        origin=ORIGIN, destination=DESTINATION, depart_date=DEPART, travellers=1,
    )
    found_hotels = await hotels_mod.search_hotels(
        destination=DESTINATION, check_in=DEPART, check_out=RETURN, guests=1,
    )
    return (
        itinerary_id,
        found_flights["flights"][0]["offer_id"],
        found_hotels["hotels"][0]["offer_id"],
    )


def _assert_both_succeeded(results: list[Any]) -> None:
    """Neither call may have raised or been refused.

    A call that errored did not silently lose anything — it said so, and the traveller
    would have seen it. Letting that count as a reproduction is how this file would go
    green and red for reasons unrelated to the defect it names. The first version of this
    harness passed ``limit`` positionally to a patched ``query_session``, every add came
    back ``internal_error``, and the run still reported the lost update as reproduced.
    """
    for result in results:
        assert not isinstance(result, BaseException), f"add raised {result!r}"
        assert result.get("status") != "error", (
            f"add was refused with {result.get('error_code')!r}: the harness is broken, "
            "not the code under test — a lost update reports success"
        )
        assert result.get("added") is True, f"add did not add anything: {result}"


async def _race_two_adds(itinerary_id: str, first: str, second: str) -> _OneShotBarrier:
    """Run both adds concurrently with the barrier armed on the itinerary read."""
    with _OneShotBarrier("itineraries") as barrier:
        results = await asyncio.gather(
            itinerary_mod.add_to_itinerary(itinerary_id, first),
            itinerary_mod.add_to_itinerary(itinerary_id, second),
            return_exceptions=True,
        )
    _assert_both_succeeded(list(results))
    return barrier


async def _stored_offer_ids(itinerary_id: str) -> set[str]:
    doc = await store.read("itineraries", itinerary_id)
    assert doc is not None, "the itinerary vanished"
    return {
        str(item.get("offer_id"))
        for field in ("flights", "hotels", "activities")
        for item in doc.get(field, [])
    }


def test_two_adds_in_one_batch_both_reach_the_store(clean_store):
    """The flight and the hotel are both there afterwards. This is the fix."""
    async def drive() -> tuple[_OneShotBarrier, set[str], str, str]:
        store.set_current_user("concurrent-add-user")
        itinerary_id, flight, hotel = await _trip_with_two_offers()
        barrier = await _race_two_adds(itinerary_id, flight, hotel)
        return barrier, await _stored_offer_ids(itinerary_id), flight, hotel

    barrier, stored, flight, hotel = asyncio.run(drive())

    assert barrier.met == 2, (
        f"only {barrier.met} caller(s) reached the barrier, so the two adds never "
        "overlapped and this test proved nothing"
    )
    assert {flight, hotel} <= stored, f"an offer was lost: stored {sorted(stored)}"


def test_the_loser_of_the_race_is_told_nothing_went_wrong(clean_store):
    """Both callers get a success, and both successes are true.

    Separated from the test above because they are different claims. That one says the
    store ends up right; this one says the *replies* end up right, which is the half the
    traveller sees. Before the fix both were success replies too — they were just lying
    about one of the two items.
    """
    async def drive() -> tuple[_OneShotBarrier, list[Any], set[str]]:
        store.set_current_user("concurrent-reply-user")
        itinerary_id, flight, hotel = await _trip_with_two_offers()
        with _OneShotBarrier("itineraries") as barrier:
            results = list(await asyncio.gather(
                itinerary_mod.add_to_itinerary(itinerary_id, flight),
                itinerary_mod.add_to_itinerary(itinerary_id, hotel),
                return_exceptions=True,
            ))
        _assert_both_succeeded(results)
        return barrier, results, await _stored_offer_ids(itinerary_id)

    barrier, results, stored = asyncio.run(drive())

    assert barrier.met == 2
    # Each reply carries the itinerary as that caller saw it. The last one to write must
    # be able to see both items, because by then both are in the document — a summary
    # showing one item alongside "added" is the reply the agent reads back to the
    # traveller, and it is where the missing hotel first became visible.
    item_counts = sorted(r["itinerary"]["item_count"] for r in results)
    assert item_counts == [1, 2], f"replies disagreed with the store: {item_counts}"
    assert len(stored) == 2


def test_the_lost_update_returns_when_the_conditional_write_is_removed(clean_store):
    """The control. With ``if_match`` ignored, an item is lost and nobody is told.

    This does not delete the fix, it restores the *world* the fix was written against: an
    ``upsert`` that ignores its ``if_match`` argument is exactly the store this code wrote
    to before the conditional write went in. If this test stops failing-as-expected, the
    two above are no longer evidence of anything and should be read as broken rather than
    passing.
    """
    async def drive() -> tuple[_OneShotBarrier, set[str], set[str]]:
        store.set_current_user("control-etag-user")
        itinerary_id, flight, hotel = await _trip_with_two_offers()

        real_upsert = store.upsert

        async def upsert_ignoring_etag(container, doc, *, if_match=""):
            return await real_upsert(container, doc)

        store.upsert = upsert_ignoring_etag  # type: ignore[assignment]
        try:
            barrier = await _race_two_adds(itinerary_id, flight, hotel)
            return barrier, await _stored_offer_ids(itinerary_id), {flight, hotel}
        finally:
            store.upsert = real_upsert  # type: ignore[assignment]

    barrier, stored, offered = asyncio.run(drive())

    assert barrier.met == 2
    assert not offered <= stored, (
        "both offers survived without the conditional write, so the barrier is no longer "
        "reaching the read-modify-write this file exists to protect"
    )


def test_a_document_that_never_settles_refuses_rather_than_spinning(clean_store):
    """``_mutate`` is bounded. Losing every attempt is a refusal, not a hang.

    The refusal is part of the contract, not a fallback nobody expects to reach: a tool
    that retried forever against a hot document would hold a request open until something
    else timed it out, and the traveller would be told nothing at all. The attempt count
    is asserted against ``_MUTATE_ATTEMPTS`` rather than a literal, so that changing the
    bound stays a decision — the test follows it, but a bound removed altogether makes
    this hang and say so.
    """
    attempts = 0

    async def drive() -> dict[str, Any]:
        nonlocal attempts
        store.set_current_user("busy-itinerary-user")
        itinerary_id, flight, _hotel = await _trip_with_two_offers()

        real_upsert = store.upsert

        async def always_stale(container, doc, *, if_match=""):
            nonlocal attempts
            if container == "itineraries" and if_match:
                attempts += 1
                raise store.PreconditionFailed("someone else got there first")
            return await real_upsert(container, doc, if_match=if_match)

        store.upsert = always_stale  # type: ignore[assignment]
        try:
            return await itinerary_mod.add_to_itinerary(itinerary_id, flight)
        finally:
            store.upsert = real_upsert  # type: ignore[assignment]

    result = asyncio.run(drive())

    assert result.get("error_code") == "itinerary_busy", (
        f"a permanently contended itinerary should refuse, got {result}"
    )
    assert attempts == itinerary_mod._MUTATE_ATTEMPTS, (
        f"gave up after {attempts} attempts, expected {itinerary_mod._MUTATE_ATTEMPTS}"
    )
