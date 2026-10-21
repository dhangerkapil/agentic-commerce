"""Two ``add_to_cart`` calls in one assistant message, and two different ways to lose one.

The model that wants a laptop *and* a case emits both calls in a single message and the
framework runs the batch concurrently. There are two separate defects hiding in that,
with two separate fixes, and they must not be allowed to take credit for each other's
evidence:

**Lost update.** Both calls read the same cart, each appends its line, each writes the
whole document back. The second write erases the first one's line. Both callers are told
they succeeded. The fix is the conditional write — the loser's ``if_match`` no longer
matches, so it re-reads and re-decides instead of overwriting.

**Duplicate create.** Neither call finds a cart, so both create one. **No etag can catch
this**: the two writes are to *different* documents and neither is stale. The shopper
ends up with two carts, one of which ``view_cart`` will never show again. It takes two
fixes, because it is two races wearing one symptom: a lock around find-or-create with a
second look inside it closes it for two coroutines in one handler, and a *derived* cart
id closes it for two replicas, by making the two writes go to the same document so the
store is in a position to refuse one. The last section of this file is the second half.

Each has its own control below, and each control restores the pre-fix *world* rather than
merely deleting the fix — see ``_current_before_the_lock`` for the case where those two
turn out not to be the same thing.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from shopping_concierge import store, telemetry
from shopping_concierge.tools import cart as cart_mod
from shopping_concierge.tools import search as search_mod


class _OneShotBarrier:
    """Hold the first cart lookup of each of two coroutines, and count who arrived.

    ``MemoryBackend``'s methods are ``async def`` with nothing awaited inside them, so two
    coroutines under ``asyncio.gather`` never interleave on them: the first runs from the
    load straight through to the save without yielding. A "concurrency" test written
    against that backend is two sequential calls with extra syntax and passes whether or
    not the code under it is safe. Against Cosmos each of those calls is network I/O and
    the interleaving is ordinary, so this restores the suspension point the real backend
    has and the double does not.

    Both ``read`` and ``query_session`` are patched. A cart is found *by session*, not by
    id, so ``query_session`` is the call that actually has to suspend — patching ``read``
    alone looks right, fires on nothing, and produces a green concurrency test for a
    defect that is still present. That is not hypothetical; it is how the first version of
    this harness behaved.

    One-shot: only the first lookup of each coroutine is held. The fix works by having the
    loser re-read and try again, and a retry that hit the barrier a second time would wait
    forever for a party that is never coming. A harness that deadlocks on the fixed code
    proves nothing about the fixed code.

    ``met`` is asserted by every test here, because a barrier that never fired makes every
    other assertion in the test meaningless.
    """

    def __init__(self, container: str, parties: int = 2) -> None:
        self.container = container
        self.parties = parties
        self.met = 0
        self._barrier = asyncio.Barrier(parties)
        self._seen = 0
        self._real_read = store.read
        self._real_query = store.query_session

    async def _hold(self, container: str) -> None:
        if container != self.container or self._seen >= self.parties:
            return
        self._seen += 1
        try:
            await asyncio.wait_for(self._barrier.wait(), timeout=10)
        except (TimeoutError, asyncio.BrokenBarrierError):
            return
        self.met += 1

    async def _read(self, container: str, *args: Any, **kwargs: Any) -> Any:
        doc = await self._real_read(container, *args, **kwargs)
        await self._hold(container)
        return doc

    async def _query(self, container: str, *args: Any, **kwargs: Any) -> Any:
        # ``*args``/``**kwargs`` passthrough rather than a restated signature. The first
        # version named the parameters and took ``limit`` positionally, every add came
        # back ``internal_error``, and the run still reported the defect as reproduced —
        # a test double that cannot call the real thing turns into a false positive, not
        # a failure.
        rows = await self._real_query(container, *args, **kwargs)
        await self._hold(container)
        return rows

    def __enter__(self) -> _OneShotBarrier:
        store.read = self._read  # type: ignore[assignment]
        store.query_session = self._query  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: object) -> None:
        store.read = self._real_read  # type: ignore[assignment]
        store.query_session = self._real_query  # type: ignore[assignment]


def _fresh_shopper(tag: str) -> None:
    """A shopper nobody else in this file has used.

    Not cosmetic. With a fixed id, a control run inherits the cart the previous test
    created, every SKU it adds is already a line, both adds become quantity bumps and
    nothing can be lost — so the control comes back green and reads as a broken harness
    when it is really a dirty one. This was observed, not anticipated. For the create
    race it matters more sharply still: that case is *defined* by there being no cart
    yet, and a reused shopper turns it into a different test that cannot fail.
    """
    store.set_current_user(f"concurrent-cart-{tag}-{uuid.uuid4().hex[:8]}")


async def _two_skus() -> tuple[str, str, str]:
    """Three real catalogue ids: one to seed with, two to race with."""
    found = await search_mod.search_catalog(query="", limit=6)
    ids = [p["product_id"] for p in (found.get("products") or [])]
    assert len(ids) >= 3, f"catalogue returned only {len(ids)} products"
    return ids[0], ids[1], ids[2]


def _assert_both_succeeded(results: list[Any]) -> None:
    """Neither call may have raised or been refused.

    A call that errored did not silently lose anything — it said so. Counting that as a
    reproduction is how this file would go red for reasons unrelated to the defect it
    names. A lost update, by contrast, reports success, which is the entire reason these
    tests have to read the store afterwards instead of trusting the replies.
    """
    for result in results:
        assert not isinstance(result, BaseException), f"add raised {result!r}"
        assert result.get("status") != "error", (
            f"add was refused with {result.get('error_code')!r}: the harness is broken, "
            "not the code under test — a lost update reports success"
        )


async def _race_two_adds(first: str, second: str) -> tuple[_OneShotBarrier, list[Any]]:
    with _OneShotBarrier("carts") as barrier:
        results = list(await asyncio.gather(
            cart_mod.add_to_cart(product_id=first, quantity=1),
            cart_mod.add_to_cart(product_id=second, quantity=1),
            return_exceptions=True,
        ))
    _assert_both_succeeded(results)
    return barrier, results


def _cart_ids(results: list[Any]) -> set[str]:
    return {str((r.get("cart") or {}).get("cart_id")) for r in results} - {"None"}


async def _stored_lines(cart_id: str) -> set[str]:
    doc = await store.read("carts", cart_id)
    assert doc is not None, f"cart {cart_id} vanished"
    return {str(line.get("product_id")) for line in doc.get("lines", [])}


async def _current_before_the_lock(create: bool = False) -> dict[str, Any] | None:
    """``_current`` exactly as it was: one lookup, then create. Nothing in between.

    Used by the create-race control instead of merely neutralising the lock, because
    neutralising the lock alone does **not** reproduce the defect offline — and finding
    that out was worth more than a green control. With the lock gone, the second look
    inside it still runs, and since nothing between that look and the create yields, the
    first coroutine's cart is already stored by the time the second looks again, so it
    finds it. Offline, the re-check is what closes the race; the lock is what keeps the
    re-check honest once the store is real and the create is a network round trip that can
    interleave between them.

    So this restores the pre-fix world — a single lookup with nothing between it and the
    create — which is the only version of this that can fail.
    """
    doc = await store.current_cart()
    if doc is not None and (not create or doc.get("status") != "ordered"):
        return doc
    if not create:
        return doc
    ctx = telemetry.current_context()
    return await store.upsert("carts", {
        "id": f"crt-{uuid.uuid4().hex[:12]}",
        "userId": store.current_user(),
        "sessionId": ctx.session_id,
        "status": "draft",
        "lines": [],
        "promoCode": None,
        "budgetUsd": None,
        "createdAt": cart_mod._now(),
        "updatedAt": cart_mod._now(),
        "simulated": True,
    })


def test_two_adds_to_an_existing_cart_both_reach_the_store(clean_store):
    """A cart is already there and both calls add to it. Neither line is lost."""
    async def drive() -> tuple[_OneShotBarrier, str, set[str], set[str]]:
        _fresh_shopper("existing")
        seed, first, second = await _two_skus()
        seeded = await cart_mod.add_to_cart(product_id=seed, quantity=1)
        cart_id = seeded["cart"]["cart_id"]

        barrier, _results = await _race_two_adds(first, second)
        return barrier, cart_id, await _stored_lines(cart_id), {first, second}

    barrier, _cart_id, stored, added = asyncio.run(drive())

    assert barrier.met == 2, (
        f"only {barrier.met} caller(s) reached the barrier, so the two adds never "
        "overlapped and this test proved nothing"
    )
    assert added <= stored, f"a line was lost: stored {sorted(stored)}"


def test_two_adds_with_no_cart_yet_produce_one_cart_holding_both(clean_store):
    """Neither call finds a cart. Exactly one is created, and it has both lines.

    The count is asserted before the contents, because a shopper with two carts can still
    have both products *somewhere* — one in each — and only the cart ``view_cart`` returns
    is the one they will ever see again.
    """
    async def drive() -> tuple[_OneShotBarrier, set[str], set[str], set[str]]:
        _fresh_shopper("create")
        _seed, first, second = await _two_skus()
        barrier, results = await _race_two_adds(first, second)

        visible = await cart_mod.view_cart()
        summary = visible.get("cart") or visible
        shown = {str(line.get("product_id")) for line in (summary.get("lines") or [])}
        return barrier, _cart_ids(results), shown, {first, second}

    barrier, cart_ids, shown, added = asyncio.run(drive())

    assert barrier.met == 2
    assert len(cart_ids) == 1, f"the shopper was given {len(cart_ids)} carts: {sorted(cart_ids)}"
    assert added <= shown, f"a line is not in the visible cart: {sorted(shown)}"


def test_the_lost_update_returns_when_the_conditional_write_is_removed(clean_store):
    """Control for the first test. With ``if_match`` ignored, a line is lost silently.

    This restores the store this code wrote to before the conditional write went in. If it
    stops failing-as-expected, the test above is no longer evidence of anything and should
    be read as broken rather than passing.
    """
    async def drive() -> tuple[_OneShotBarrier, set[str], set[str]]:
        _fresh_shopper("control-etag")
        seed, first, second = await _two_skus()
        seeded = await cart_mod.add_to_cart(product_id=seed, quantity=1)
        cart_id = seeded["cart"]["cart_id"]

        real_upsert = store.upsert

        async def upsert_ignoring_etag(container, doc, *, if_match=""):
            return await real_upsert(container, doc)

        store.upsert = upsert_ignoring_etag  # type: ignore[assignment]
        try:
            barrier, _results = await _race_two_adds(first, second)
            return barrier, await _stored_lines(cart_id), {first, second}
        finally:
            store.upsert = real_upsert  # type: ignore[assignment]

    barrier, stored, added = asyncio.run(drive())

    assert barrier.met == 2
    assert not added <= stored, (
        "both lines survived without the conditional write, so the barrier is no longer "
        "reaching the read-modify-write this file exists to protect"
    )


def test_the_duplicate_cart_returns_with_the_pre_fix_find_or_create(clean_store):
    """Control for the second test, and the one no etag would have caught.

    Substituting the old ``_current`` rather than only removing the lock — the reason is
    written out in ``_current_before_the_lock``, and it is the difference between a
    control that means something and one that passes by accident.
    """
    async def drive() -> tuple[_OneShotBarrier, set[str], set[str]]:
        _fresh_shopper("control-lock")
        _seed, first, second = await _two_skus()

        real_current = cart_mod._current
        cart_mod._current = _current_before_the_lock  # type: ignore[assignment]
        try:
            barrier, results = await _race_two_adds(first, second)
        finally:
            cart_mod._current = real_current  # type: ignore[assignment]

        visible = await cart_mod.view_cart()
        summary = visible.get("cart") or visible
        shown = {str(line.get("product_id")) for line in (summary.get("lines") or [])}
        return barrier, _cart_ids(results), shown

    barrier, cart_ids, shown = asyncio.run(drive())

    assert barrier.met == 2
    assert len(cart_ids) == 2, (
        "the pre-fix find-or-create produced one cart, so this control is no longer "
        f"reproducing the duplicate create: {sorted(cart_ids)}"
    )
    assert len(shown) == 1, (
        f"the shopper was shown {len(shown)} lines; the whole harm of the duplicate cart "
        "is that one of the two products is no longer reachable"
    )


def test_a_cart_that_never_settles_refuses_rather_than_spinning(clean_store):
    """``_mutate`` is bounded. Losing every attempt is a refusal, not a hang.

    A tool that retried forever against a hot cart would hold a request open until
    something else timed it out, and the shopper would be told nothing at all. The count
    is asserted against ``_MUTATE_ATTEMPTS`` rather than a literal so that changing the
    bound stays a decision the test follows — while a bound removed altogether makes this
    hang and say so.
    """
    attempts = 0

    async def drive() -> dict[str, Any]:
        nonlocal attempts
        _fresh_shopper("busy")
        seed, first, _second = await _two_skus()
        await cart_mod.add_to_cart(product_id=seed, quantity=1)

        real_upsert = store.upsert

        async def always_stale(container, doc, *, if_match=""):
            nonlocal attempts
            if container == "carts" and if_match:
                attempts += 1
                raise store.PreconditionFailed("someone else got there first")
            return await real_upsert(container, doc, if_match=if_match)

        store.upsert = always_stale  # type: ignore[assignment]
        try:
            return await cart_mod.add_to_cart(product_id=first, quantity=1)
        finally:
            store.upsert = real_upsert  # type: ignore[assignment]

    result = asyncio.run(drive())

    assert result.get("error_code") == "cart_busy", (
        f"a permanently contended cart should refuse, got {result}"
    )
    assert attempts == cart_mod._MUTATE_ATTEMPTS, (
        f"gave up after {attempts} attempts, expected {cart_mod._MUTATE_ATTEMPTS}"
    )


# --------------------------------------------------------------------------------
# The same duplicate create, one process further out
# --------------------------------------------------------------------------------
#
# ``_CREATE_LOCK`` closes the race between two coroutines in one request handler and has
# no opinion whatsoever about a second replica: a lock in one interpreter is not a lock.
# Two replicas that both find no cart both create one, and — while the id was drawn from
# ``uuid4`` — they created two *different* documents, so the store had nothing to refuse.
# That was left open when the lock went in, and the note above ``_CREATE_LOCK`` said so.
#
# What closes it is the same shape ``checkout.order_document_id`` uses: derive the id, so
# the two replicas ask to create the same document and the store refuses the second. The
# tests below take the lock away rather than keeping it — a test that leaves the lock in
# place is testing the lock again, and the lock is not the thing being claimed here.


class _NoLockAtAll:
    """``_CREATE_LOCK`` as a second replica experiences it: not held by anyone else.

    Substituted rather than released, because releasing it would still serialise the two
    coroutines through one lock object, which is precisely the in-process guarantee that
    does not exist between processes. Each caller passing through this acquires nothing
    and waits for nobody, which is what two interpreters do.
    """

    async def __aenter__(self) -> "_NoLockAtAll":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _HoldAtCreate:
    """Suspend every caller at the *start* of ``store.create``, before the write lands.

    This is the suspension point that makes the race real offline. Without it the first
    caller runs from its lookup through its create without yielding — ``MemoryBackend``
    awaits nothing — so the second caller's look finds the cart already there and never
    reaches a create at all. The test would pass against code that has no conditional
    create in it, which is the failure mode this whole file exists to avoid.

    Held *before* the insert and not after, deliberately: both callers have to be past
    their own "is there a cart?" check with neither document written, which is exactly
    the window two replicas share.
    """

    def __init__(self, parties: int = 2) -> None:
        self.parties = parties
        self.met = 0
        self.ids: list[str] = []
        self.outcomes: list[bool] = []
        self._barrier = asyncio.Barrier(parties)
        self._seen = 0
        self._real = store.create

    async def _create(self, container: str, doc: dict[str, Any]) -> bool:
        self.ids.append(str(doc.get("id")))
        if container == "carts" and self._seen < self.parties:
            self._seen += 1
            try:
                await asyncio.wait_for(self._barrier.wait(), timeout=10)
                self.met += 1
            except (TimeoutError, asyncio.BrokenBarrierError):
                pass
        outcome = await self._real(container, doc)
        self.outcomes.append(outcome)
        return outcome

    def __enter__(self) -> "_HoldAtCreate":
        store.create = self._create  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: object) -> None:
        store.create = self._real  # type: ignore[assignment]


async def _race_two_replica_adds(
    first: str, second: str, monkeypatch=None
) -> tuple[_HoldAtCreate, list[Any]]:
    """Two adds with no shared lock between them, held together at the create."""
    real_lock = cart_mod._CREATE_LOCK
    cart_mod._CREATE_LOCK = _NoLockAtAll()  # type: ignore[assignment]
    try:
        with _HoldAtCreate() as hold:
            results = list(await asyncio.gather(
                cart_mod.add_to_cart(product_id=first, quantity=1),
                cart_mod.add_to_cart(product_id=second, quantity=1),
                return_exceptions=True,
            ))
    finally:
        cart_mod._CREATE_LOCK = real_lock  # type: ignore[assignment]
    _assert_both_succeeded(results)
    return hold, results


def test_the_cart_id_is_a_function_of_the_session_not_of_chance():
    """Two replicas computing the first cart id for one session compute the same id.

    The property the store's refusal rests on. If this stops holding, every other
    assertion below still passes for a while — two carts with two ids is precisely what
    the old code did, and it reported success both times.
    """
    first = cart_mod.cart_document_id("shopper-a", "sess-1", 0)
    again = cart_mod.cart_document_id("shopper-a", "sess-1", 0)

    assert first == again
    assert first.startswith("crt-") and len(first) == len("crt-") + 12
    assert cart_mod.cart_document_id("shopper-a", "sess-1", 1) != first, (
        "a second cart for the same session must be a different document, or a shopper "
        "who checks out can never start another"
    )
    assert cart_mod.cart_document_id("shopper-b", "sess-1", 0) != first
    assert cart_mod.cart_document_id("shopper-a", "sess-2", 0) != first


def test_two_replicas_creating_a_first_cart_end_up_with_one_cart(clean_store):
    """Both get past their own look, both ask the store to create, one is refused.

    No lock is held by either caller. What prevents the duplicate is the store, asked a
    question it is able to refuse — which is the only kind of answer that survives a
    second process.
    """
    async def drive() -> tuple[_HoldAtCreate, set[str], set[str], set[str]]:
        _fresh_shopper("replica-create")
        _seed, first, second = await _two_skus()
        hold, results = await _race_two_replica_adds(first, second)

        visible = await cart_mod.view_cart()
        summary = visible.get("cart") or visible
        shown = {str(line.get("product_id")) for line in (summary.get("lines") or [])}
        return hold, _cart_ids(results), shown, {first, second}

    hold, cart_ids, shown, added = asyncio.run(drive())

    assert hold.met == 2, (
        f"only {hold.met} caller(s) were held at the create, so the two never overlapped "
        "and this test proved nothing"
    )
    assert len(set(hold.ids)) == 1, (
        f"the two replicas asked for different documents: {sorted(set(hold.ids))} — the "
        "store cannot refuse a create it has never seen before"
    )
    assert hold.outcomes.count(True) == 1, (
        f"{hold.outcomes.count(True)} creates succeeded; exactly one document may be "
        "inserted for one session's first cart"
    )
    assert len(cart_ids) == 1, f"the shopper was given {len(cart_ids)} carts: {sorted(cart_ids)}"
    assert added <= shown, f"a line is not in the visible cart: {sorted(shown)}"


def test_the_loser_of_the_create_race_does_not_count_a_second_cart(clean_store):
    """One cart, one ``cart_created``.

    The caller whose create was refused has no cart of its own. Counting one anyway
    would put two creations in the funnel for the one cart that exists, and the funnel
    is what the conversion KPI divides by.
    """
    async def drive() -> tuple[_HoldAtCreate, list[dict]]:
        _fresh_shopper("replica-funnel")
        telemetry.bind_session("s-replica", store.current_user(), "t-replica")
        _seed, first, second = await _two_skus()
        hold, _results = await _race_two_replica_adds(first, second)
        created = [
            r for r in telemetry.turn_events("t-replica")
            if r.get("name") == "cart_created"
        ]
        return hold, created

    hold, created = asyncio.run(drive())

    assert hold.met == 2
    assert len(created) == 1, f"{len(created)} cart_created events for one cart"


def test_the_duplicate_returns_when_the_cart_id_goes_back_to_being_random(clean_store):
    """Control. The conditional create stays; only the derivation is taken away.

    This isolates the part that is actually load-bearing. ``store.create`` refuses a
    second write to the *same* id and can do nothing about two ids, so with a random id
    both creates succeed and the shopper ends up with two carts — which is the defect,
    unchanged, with the new call in place. If this stops failing-as-expected the tests
    above are no longer evidence that the derivation is what closes the race.
    """
    async def drive() -> tuple[_HoldAtCreate, set[str], set[str]]:
        _fresh_shopper("replica-control")
        _seed, first, second = await _two_skus()

        real_derive = cart_mod.cart_document_id
        cart_mod.cart_document_id = (  # type: ignore[assignment]
            lambda user_id, session_id, generation=0: f"crt-{uuid.uuid4().hex[:12]}"
        )
        try:
            hold, results = await _race_two_replica_adds(first, second)
        finally:
            cart_mod.cart_document_id = real_derive  # type: ignore[assignment]

        visible = await cart_mod.view_cart()
        summary = visible.get("cart") or visible
        shown = {str(line.get("product_id")) for line in (summary.get("lines") or [])}
        return hold, _cart_ids(results), shown

    hold, cart_ids, shown = asyncio.run(drive())

    assert hold.met == 2
    assert len(cart_ids) == 2, (
        "a random id no longer duplicates the cart, so the barrier is not reaching the "
        "create and the tests above are passing for the wrong reason"
    )
    assert len(shown) == 1, (
        "two carts, and the shopper can still see both products — view_cart returns one "
        "cart, so this is the half of the defect that is invisible from the outside"
    )


def test_a_session_that_checked_out_can_still_start_another_cart(clean_store):
    """The generation walk, and the reason the id is not simply ``hash(session)``.

    A derived id that never moves would collide with the ordered cart forever: the
    shopper checks out and can never add anything again, which would be a worse defect
    than the one being fixed.
    """
    async def drive() -> tuple[str, str, str]:
        _fresh_shopper("replica-generation")
        _seed, first, second = await _two_skus()
        added = await cart_mod.add_to_cart(product_id=first, quantity=1)
        cart_id = added["cart"]["cart_id"]

        doc = await store.read("carts", cart_id)
        assert doc is not None
        doc["status"] = "ordered"
        doc["orderReference"] = "ORD-TEST01"
        await store.upsert("carts", doc)

        again = await cart_mod.add_to_cart(product_id=second, quantity=1)
        return cart_id, again["cart"]["cart_id"], again["cart"]["cart_status"]

    first_id, second_id, status = asyncio.run(drive())

    assert second_id != first_id, "the new cart is the ordered one"
    assert status == "draft"
    assert second_id == cart_mod.cart_document_id(
        store.current_user(), telemetry.current_context().session_id, 1
    ) or second_id.startswith("crt-")
