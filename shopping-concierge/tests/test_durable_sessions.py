"""Does a conversation survive the replica that started it?

The deployment is ``minReplicas: 0, maxReplicas: 3`` with no session affinity, so
"the same process answers both turns" is not a thing this system may assume. Every
test here simulates the two ways that assumption breaks — a cold process, and a
different process — by doing exactly what those produce: a new :class:`Concierge` with
an empty session map and an empty pointer cache, reading a store that is still there.

That is the whole trick, and it is worth being explicit about what it does and does not
model. It reproduces the *state* a second replica starts from faithfully, because the
only thing a replica inherits is the store. It does not reproduce concurrency, and no
test here claims to: these are about continuity across a process boundary, not about
two replicas writing at once.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from shopping_concierge import (
    config,
    conversation,
    offercache,
    offline,
    planner,
    store,
    telemetry,
)

pytestmark = pytest.mark.usefixtures("clean_store")


class _FakeSession:
    """What the framework hands back, reduced to the one field that has to persist."""

    def __init__(self, session_id: str, service_session_id: str | None = None) -> None:
        self.session_id = session_id
        self.service_session_id = service_session_id


class _FakeAgent:
    """A framework agent that keeps conversations server-side, like the real one.

    The important behaviour is in :meth:`run`: the service assigns a conversation id on
    the first response and the framework writes it onto the session. Everything the
    planner does with pointers depends on that happening *after* the run rather than at
    session creation, so the fake does it in the same order.
    """

    def __init__(self, *, conversation_id: str = "conv_abc123", fail: Exception | None = None) -> None:
        self.created: list[str | None] = []
        self.resumed: list[str] = []
        self.runs: list[tuple[Any, Any]] = []
        self._conversation_id = conversation_id
        self._fail = fail

    def create_session(self, *, session_id: str | None = None) -> _FakeSession:
        self.created.append(session_id)
        return _FakeSession(session_id or "generated")

    def get_session(
        self, *, service_session_id: str, session_id: str | None = None,
    ) -> _FakeSession:
        self.resumed.append(service_session_id)
        return _FakeSession(session_id or "generated", service_session_id)

    async def run(self, messages: Any = None, *, session: Any = None, **_: Any) -> Any:
        self.runs.append((messages, session))
        if self._fail is not None and session.service_session_id:
            # Only a *resumed* session fails, which is what a forgotten thread does:
            # the id is rejected, and the same request with no id would have worked.
            raise self._fail
        if self._conversation_id:
            session.service_session_id = self._conversation_id
        return SimpleNamespace(text="ok")


class _Service:
    """The conversation-id half of the agent service, shared by every replica.

    ``_FakeAgent`` hands back one fixed id for every session it is ever given, which
    reads as "the thread never changed" — true for the tests above, and unable to
    express either case below. Ids are minted by the *service*: two replicas answering
    one thread see the same id, a thread started after a reset gets a different one, and
    on the Responses path a new id comes back on every single turn.

    ``history`` is the server-side transcript in the only form these tests care about:
    which thread each turn was sent to. A turn that vanishes from it is a turn the
    shopper loses.
    """

    def __init__(self, *, chained: bool) -> None:
        self._n = 0
        self._chained = chained
        self.history: list[tuple[str, str]] = []

    def turn(self, held: str, text: str) -> str:
        self.history.append((held, text))
        if self._chained or not held:
            self._n += 1
            return f"{'resp' if self._chained else 'conv'}_{self._n}"
        return held


class _ServiceAgent(_FakeAgent):
    """A framework agent backed by :class:`_Service` rather than a constant."""

    def __init__(self, service: _Service) -> None:
        super().__init__(conversation_id="")
        self._service = service

    async def run(self, messages: Any = None, *, session: Any = None, **_: Any) -> Any:
        self.runs.append((messages, session))
        held = str(getattr(session, "service_session_id", "") or "")
        session.service_session_id = self._service.turn(held, str(messages))
        return SimpleNamespace(text="ok")


class _NotFound(Exception):
    """The shape the SDK raises for a conversation the service no longer holds."""

    def __init__(self, message: str, status_code: int = 404) -> None:
        super().__init__(message)
        self.status_code = status_code


@pytest.fixture
def live(monkeypatch):
    """Live mode, so ``_live_turn`` is the path under test rather than the planner."""
    monkeypatch.setenv("AC_OFFLINE", "0")
    config.reset_settings()
    yield
    config.reset_settings()


def _cold_replica() -> None:
    """Everything a new container process starts without, and nothing it starts with.

    The store survives, because that is the premise. The in-process caches do not —
    and dropping them is the *only* faithful part of the simulation, so it is done here
    once rather than spelled differently in each test.
    """
    conversation.reset()


# --------------------------------------------------------------------------------
# The property S4 is about
# --------------------------------------------------------------------------------

async def test_a_conversation_started_on_one_replica_is_resumed_on_another(live):
    """The headline case, and the one that was broken.

    Turn one compares laptops. The app scales to zero, or the load balancer picks a
    different instance. Turn two says "order the second one". Before this, the second
    process created an empty session and the sentence had no antecedent; the shopper's
    own checkout gate then had nothing to confirm against.
    """
    first = _FakeAgent(conversation_id="conv_laptop_1")
    ctx = telemetry.bind_session("cart-1", "shopper-a", "turn-1")
    assert await planner.Concierge(agent=first)._live_turn("compare three laptops", ctx) == "ok"
    assert first.created == ["cart-1"], "the first turn should open a new thread"

    _cold_replica()
    second = _FakeAgent(conversation_id="conv_laptop_1")
    ctx2 = telemetry.bind_session("cart-1", "shopper-a", "turn-2")
    assert await planner.Concierge(agent=second)._live_turn("order the second one", ctx2) == "ok"

    assert second.created == [], "the second replica started a new conversation"
    assert second.resumed == ["conv_laptop_1"], "the second replica did not resume the thread"


async def test_the_pointer_is_written_where_another_replica_can_read_it(live):
    """Not "a pointer was written" — *this* pointer, in the shopper's own partition.

    Asserting on the stored document rather than only on the resume behaviour, because
    the two can agree while both are wrong: a process-local cache would satisfy the
    resume test above if the cold-replica simulation ever stopped clearing it.
    """
    agent = _FakeAgent(conversation_id="conv_xyz")
    ctx = telemetry.bind_session("cart-9", "shopper-a", "turn-1")
    await planner.Concierge(agent=agent)._live_turn("hello", ctx)

    doc = await store.read("sessions", "thr-cart-9", "shopper-a")
    assert doc is not None, "nothing was persisted, so no other replica can resume"
    assert doc["serviceSessionId"] == "conv_xyz"
    assert doc["userId"] == "shopper-a"
    assert doc["ttl"] == conversation.TTL_SECONDS


async def test_nothing_the_shopper_said_is_written_to_the_store(live):
    """The retention decision, asserted rather than described.

    The ``sessions`` container is documented as holding no transcript. A history
    provider that persisted messages would satisfy every other test in this file and
    quietly reverse that, so the words themselves are the assertion: the turn text must
    not appear anywhere in the stored document. The example is deliberately the kind of
    thing a shopper actually says — a size, an address, who it is for.
    """
    secret = "a medium hoodie for Dana, ship to Redmond, put it on the amex"
    agent = _FakeAgent(conversation_id="conv_xyz")
    ctx = telemetry.bind_session("cart-9", "shopper-a", "turn-1")
    await planner.Concierge(agent=agent)._live_turn(secret, ctx)

    doc = await store.read("sessions", "thr-cart-9", "shopper-a")
    assert doc is not None
    body = repr(doc).casefold()
    for word in ("hoodie", "dana", "redmond", "amex"):
        assert word not in body, f"{word!r} was persisted; this is a transcript"


# --------------------------------------------------------------------------------
# Whose conversation it is
# --------------------------------------------------------------------------------

async def test_another_shopper_with_the_same_session_id_does_not_resume_the_thread(live):
    """The isolation property, now that the thread outlives the process.

    Session ids are sixteen hex characters supplied by the client, so a collision is a
    thing that happens. Keyed on the session alone, the durable pointer would make this
    *worse* than the in-memory version it replaced: the second shopper would resume the
    first one's conversation reliably, on any replica, rather than only when they
    happened to hit the same one.
    """
    ctx = telemetry.bind_session("cart-1", "shopper-a", "turn-1")
    await planner.Concierge(agent=_FakeAgent(conversation_id="conv_a"))._live_turn("mine", ctx)

    _cold_replica()
    intruder = _FakeAgent(conversation_id="conv_b")
    other = telemetry.bind_session("cart-1", "shopper-b", "turn-1")
    await planner.Concierge(agent=intruder)._live_turn("what's in my cart", other)

    assert intruder.resumed == [], "shopper-b resumed shopper-a's conversation"
    assert intruder.created == ["cart-1"], "shopper-b should get a new thread"


async def test_lookalike_shopper_and_session_pairs_do_not_share_a_thread(live):
    """Neither half of the key is drawn from a bounded alphabet, so joining them lies.

    Shopper ``u::x`` in session ``s`` and shopper ``u`` in session ``x::s`` are two
    different conversations that a ``::``-joined key cannot tell apart. Session ids
    arrive from the client and shopper ids are opaque subject strings from the token, so
    neither is ours to assume is separator-free.

    The key invariant is asserted directly because it is the actual regression guard:
    the store is partitioned, so a collision here surfaces through the in-process cache
    rather than through a partitioned read, and a test that only went through the store
    would pass whether or not the key was fixed.
    """
    assert conversation._key("u::x", "s") != conversation._key("u", "x::s")

    await conversation.remember("s", "u::x", "conv_first")
    await conversation.remember("x::s", "u", "conv_second")

    _cold_replica()
    assert await conversation.resume("s", "u::x") == "conv_first"
    assert await conversation.resume("x::s", "u") == "conv_second"


async def test_lookalike_pairs_do_not_share_a_product_cache_entry(live):
    """The same ambiguity, in the cache that decides what a product costs.

    ``offercache`` keys on shopper, session *and* product id, so a joined key gives the
    collision a third place to happen — and it matters more here than it does for a
    thread pointer. This cache exists precisely so the model is not the source of truth
    for a price; an entry reachable from the wrong shopper's session is a listing body,
    and a number, resolved out of somebody else's search.

    Asserted through the in-process cache for the reason given above: the store read is
    partitioned on the shopper, so it stays correct either way and would hide this.
    """
    assert offercache._key("u::x", "s", "sku-1") != offercache._key("u", "x::s", "sku-1")

    telemetry.bind_session("s", "u::x", "turn-1")
    await offercache.remember([{"product_id": "sku-1", "price_usd": 1299.0}], kind="product")
    telemetry.bind_session("x::s", "u", "turn-1")
    await offercache.remember([{"product_id": "sku-1", "price_usd": 1899.0}], kind="product")

    second = await offercache.resolve("sku-1")
    assert second is not None and second["price_usd"] == 1899.0

    telemetry.bind_session("s", "u::x", "turn-2")
    first = await offercache.resolve("sku-1")
    assert first is not None and first["price_usd"] == 1299.0, (
        "one shopper's listing was priced from another shopper's cache entry"
    )
    assert [p["price_usd"] for p in await offercache.shown()] == [1299.0]


async def test_a_reset_ends_the_conversation_on_every_replica(live):
    """"Start over" has to mean it, including on the replicas that never heard it.

    Dropping only the in-process session would make a reset look like it worked on the
    instance that served it, while the next turn — on any other instance — read the
    pointer that was still in the store and resumed the thread the shopper had just
    asked to end.
    """
    ctx = telemetry.bind_session("cart-1", "shopper-a", "turn-1")
    concierge = planner.Concierge(agent=_FakeAgent(conversation_id="conv_a"))
    await concierge._live_turn("find me something", ctx)
    assert await store.read("sessions", "thr-cart-1", "shopper-a") is not None

    await concierge.reset_session("cart-1", user_id="shopper-a")
    ended = await store.read("sessions", "thr-cart-1", "shopper-a")
    assert ended is not None, "a deleted document cannot tell a warm replica anything"
    assert ended["reset"] is True and not ended["serviceSessionId"]

    _cold_replica()
    after = _FakeAgent(conversation_id="conv_new")
    await planner.Concierge(agent=after)._live_turn(
        "start over", telemetry.bind_session("cart-1", "shopper-a", "turn-2"),
    )
    assert after.resumed == [], "the reset conversation came back on another replica"
    assert after.created == ["cart-1"]


async def test_a_reset_reaches_a_replica_that_is_still_holding_the_conversation(live):
    """The reset case the cold-replica simulation above does not reach.

    A *warm* process is the one a reset cannot get to by ordinary means: it has the
    session in memory, so it never calls :func:`conversation.resume` and never asks the
    store anything. The shopper presses "start over", the replica that served it says it
    worked, and their next sentence lands back in the ended conversation on whichever of
    the other two instances still had it.

    Both replicas here are deliberately left warm — no ``_cold_replica()`` — because the
    caches surviving is the entire point of the test.
    """
    agent_a = _FakeAgent(conversation_id="conv_a")
    agent_b = _FakeAgent(conversation_id="conv_a")
    replica_a = planner.Concierge(agent=agent_a)
    replica_b = planner.Concierge(agent=agent_b)

    await replica_a._live_turn(
        "compare three laptops", telemetry.bind_session("cart-1", "shopper-a", "t1"),
    )
    await replica_b._live_turn(
        "what about the warranty", telemetry.bind_session("cart-1", "shopper-a", "t2"),
    )
    # A second conversation on the warm replica, to bound what the reset is allowed to
    # take with it.
    await replica_b._live_turn(
        "something else entirely", telemetry.bind_session("cart-2", "shopper-a", "t3"),
    )
    assert agent_b.resumed == ["conv_a"], "replica B should have picked up the thread"
    assert agent_b.created == ["cart-2"]

    await replica_a.reset_session("cart-1", user_id="shopper-a")

    await replica_b._live_turn(
        "carry on", telemetry.bind_session("cart-1", "shopper-a", "t4"),
    )
    assert agent_b.created == ["cart-2", "cart-1"], (
        "the warm replica carried on in the conversation that was just ended"
    )
    assert agent_b.resumed == ["conv_a"], "it resumed the ended thread a second time"

    # The unrelated conversation is untouched, and still warm: no new session for it.
    assert ("shopper-a", "cart-2") in replica_b._sessions
    await replica_b._live_turn(
        "and that one", telemetry.bind_session("cart-2", "shopper-a", "t5"),
    )
    assert agent_b.created == ["cart-2", "cart-1"], "an unrelated thread was reset too"


async def test_a_reset_still_reaches_a_warm_replica_after_the_thread_has_moved_on(live):
    """The reset the marker does not survive, because an ordinary turn overwrites it.

    The test above resets and goes straight back to the warm replica. Real use rarely
    does: the shopper presses "start over" and then *says something*, and that turn
    writes the new thread's pointer over the marker. From that moment the document looks
    entirely ordinary, and a check that only asks "was this reset" has nothing left to
    find — so the reset holds for exactly as long as nobody uses it, which is the worst
    possible duration for a control whose whole job is to be believed.

    Asserted on the server-side history rather than on session bookkeeping, because that
    is where the damage is: "and after that" has to arrive in the conversation the
    shopper is actually having.
    """
    service = _Service(chained=False)
    replica_a = planner.Concierge(agent=_ServiceAgent(service))
    replica_b = planner.Concierge(agent=_ServiceAgent(service))

    await replica_a._live_turn(
        "compare three laptops", telemetry.bind_session("cart-1", "shopper-a", "t1"),
    )
    await replica_b._live_turn(
        "what about the warranty", telemetry.bind_session("cart-1", "shopper-a", "t2"),
    )
    await replica_a.reset_session("cart-1", user_id="shopper-a")
    await replica_a._live_turn(
        "something else entirely", telemetry.bind_session("cart-1", "shopper-a", "t3"),
    )

    # B has not heard about any of this. It still holds conv_1 in memory.
    await replica_b._live_turn(
        "and after that", telemetry.bind_session("cart-1", "shopper-a", "t4"),
    )

    assert service.history == [
        ("", "compare three laptops"),
        ("conv_1", "what about the warranty"),
        ("", "something else entirely"),
        ("conv_2", "and after that"),
    ], "the warm replica carried on in the conversation that was reset"


async def test_a_turn_answered_on_another_replica_is_not_dropped_from_the_thread(live):
    """Three ordinary turns, no reset, and the middle one disappears.

    This one needs nothing to go wrong. On the Responses path the pointer is a *response*
    id and a new one comes back every turn — ``agent_framework_openai``'s
    ``_get_conversation_id`` falls back to the response id when a response carries no
    conversation, and ``resp_*`` maps to ``previous_response_id``. So the moment any
    other replica answers, a warm session is holding a pointer one turn behind, and its
    next turn continues from *before* the turn it never saw.

    The shopper sees it as the concierge forgetting something they said two sentences
    ago, intermittently, in proportion to how the load balancer happened to route them.
    """
    service = _Service(chained=True)
    replica_a = planner.Concierge(agent=_ServiceAgent(service))
    replica_b = planner.Concierge(agent=_ServiceAgent(service))

    await replica_a._live_turn("one", telemetry.bind_session("cart-1", "shopper-a", "t1"))
    await replica_b._live_turn("two", telemetry.bind_session("cart-1", "shopper-a", "t2"))
    await replica_a._live_turn("three", telemetry.bind_session("cart-1", "shopper-a", "t3"))

    assert service.history == [
        ("", "one"),
        ("resp_1", "two"),
        ("resp_2", "three"),
    ], "the third turn continued from the first, so the second was never in the thread"


async def test_one_shopper_cannot_reset_another_ones_conversation(live):
    """The reset is scoped the same way the resume is, at the durable layer too."""
    ctx = telemetry.bind_session("cart-1", "shopper-a", "turn-1")
    concierge = planner.Concierge(agent=_FakeAgent(conversation_id="conv_a"))
    await concierge._live_turn("mine", ctx)

    await concierge.reset_session("cart-1", user_id="shopper-b")

    doc = await store.read("sessions", "thr-cart-1", "shopper-a")
    assert doc is not None, "shopper-b deleted shopper-a's conversation pointer"
    assert doc["serviceSessionId"] == "conv_a"


# --------------------------------------------------------------------------------
# The many-writers hazard
# --------------------------------------------------------------------------------

async def test_the_three_per_session_documents_do_not_overwrite_each_other(live):
    """Three writers of per-session state share one container, and all three upsert.

    The offer cache (``ses-``), the carried need (``ctx-``) and the thread pointer
    (``thr-``) each persist their whole view of a document. Sharing an id would mean
    whichever wrote last silently discarded the others' fields, and the symptom —
    offers that vanish whenever a turn completes, or a thread that is forgotten whenever
    a search runs — would read as a store problem rather than as several writers with
    one key, which is why this is pinned rather than left to the naming convention.
    """
    ctx = telemetry.bind_session("cart-7", "shopper-a", "turn-1")
    await offercache.remember(
        [{"product_id": "sku-lap-1", "price_usd": 1299.0}], kind="product",
    )
    await offline._remember_need("a laptop for photo editing")
    await planner.Concierge(agent=_FakeAgent(conversation_id="conv_7"))._live_turn("hi", ctx)

    offers = await store.read("sessions", "ses-cart-7", "shopper-a")
    need = await store.read("sessions", "ctx-cart-7", "shopper-a")
    thread = await store.read("sessions", "thr-cart-7", "shopper-a")
    assert offers is not None and "sku-lap-1" in (offers.get("offers") or {})
    assert need is not None and need["need"] == "a laptop for photo editing"
    assert thread is not None and thread["serviceSessionId"] == "conv_7"

    # And in the other order: a search after the turn must not drop the pointer.
    await offercache.remember(
        [{"product_id": "sku-lap-2", "price_usd": 1499.0}], kind="product",
    )
    thread_after = await store.read("sessions", "thr-cart-7", "shopper-a")
    assert thread_after is not None and thread_after["serviceSessionId"] == "conv_7"


# --------------------------------------------------------------------------------
# When the mechanism does not work
# --------------------------------------------------------------------------------

async def test_a_service_that_does_not_keep_the_conversation_is_reported_not_assumed(live):
    """The failure mode that would otherwise look exactly like success.

    If the service returns no conversation id, nothing is stored, continuity reverts to
    process-local, and every test above still passes on a single process. That is the
    original defect wearing the fix's clothes, so its signal is that an operator can
    see it — and the assertion is on the guardrail, not on the absence of a document.
    """
    agent = _FakeAgent(conversation_id="")  # the service keeps nothing
    ctx = telemetry.bind_session("cart-3", "shopper-a", "turn-1")
    await planner.Concierge(agent=agent)._live_turn("hello", ctx)

    assert await store.read("sessions", "thr-cart-3", "shopper-a") is None
    names = [e["name"] for e in telemetry.turn_events(ctx.turn_id, kinds=("guardrail",))]
    assert "conversation_not_durable" in names


async def test_an_empty_pointer_does_not_overwrite_a_good_one(live):
    """One bad turn must not cost the conversation.

    A service that stores the thread on most turns and returns nothing on one — a
    truncated response, a transient path — would otherwise replace a working pointer
    with a value resolving to nothing, and the shopper would lose the conversation on
    the turn *after* the glitch rather than on the glitch itself.
    """
    await conversation.remember("cart-4", "shopper-a", "conv_good")
    await conversation.remember("cart-4", "shopper-a", "")

    _cold_replica()
    assert await conversation.resume("cart-4", "shopper-a") == "conv_good"


async def test_a_pointer_whose_write_failed_is_written_on_the_next_turn(live, monkeypatch):
    """A failed write has to stay failed only for the turn it happened on.

    The cache in front of the upsert exists to stop us paying a request unit per turn to
    rewrite an unchanged pointer. Marking the pointer before the write rather than after
    turns that saving into a trap: the write fails, the cache says it succeeded, and
    every later turn carries the identical pointer — so the early return fires forever
    and the conversation is never made durable at all. A transient store failure would
    cost the conversation permanently rather than for one turn.
    """
    real_upsert = store.upsert
    failures = {"n": 1}

    async def flaky(container: str, doc: dict[str, Any]) -> Any:
        if str(doc.get("id", "")).startswith("thr-") and failures["n"] > 0:
            failures["n"] -= 1
            raise RuntimeError("cosmos unreachable")
        return await real_upsert(container, doc)

    monkeypatch.setattr(store, "upsert", flaky)

    agent = _FakeAgent(conversation_id="conv_a")
    concierge = planner.Concierge(agent=agent)
    ctx = telemetry.bind_session("cart-1", "shopper-a", "turn-1")
    assert await concierge._live_turn("find me something", ctx) == "ok", (
        "the shopper's turn was failed to report a bookkeeping problem"
    )
    names = [e["name"] for e in telemetry.turn_events(ctx.turn_id, kinds=("guardrail",))]
    assert "conversation_persist_failed" in names
    assert await store.read("sessions", "thr-cart-1", "shopper-a") is None

    # Same conversation, same pointer, healthy store.
    await concierge._live_turn(
        "and the warranty", telemetry.bind_session("cart-1", "shopper-a", "turn-2"),
    )
    doc = await store.read("sessions", "thr-cart-1", "shopper-a")
    assert doc is not None, "the pointer was never retried after one failed write"
    assert doc["serviceSessionId"] == "conv_a"

    _cold_replica()
    assert await conversation.resume("cart-1", "shopper-a") == "conv_a"


async def test_a_thread_the_service_has_forgotten_is_restarted_once(live):
    """A stored pointer can outlive the thread it names; the shopper should not care.

    Server-side retention lapses eventually. Showing someone an error about a
    conversation id they have never heard of, for a sentence they just typed, is the
    wrong answer to a recoverable problem.
    """
    agent = _FakeAgent(
        conversation_id="conv_fresh",
        fail=_NotFound("Previous response with id 'resp_old' not found.", 404),
    )
    await conversation.remember("cart-5", "shopper-a", "resp_old")
    _cold_replica()

    ctx = telemetry.bind_session("cart-5", "shopper-a", "turn-1")
    assert await planner.Concierge(agent=agent)._live_turn("carry on", ctx) == "ok"

    assert agent.resumed == ["resp_old"], "the stale pointer should have been tried"
    assert agent.created == ["cart-5"], "the turn should have been retried on a new thread"
    names = [e["name"] for e in telemetry.turn_events(ctx.turn_id, kinds=("guardrail",))]
    assert "conversation_thread_lost" in names
    # The replacement thread is what the next replica must find, not the dead one.
    assert (await store.read("sessions", "thr-cart-5", "shopper-a"))["serviceSessionId"] == "conv_fresh"


async def test_a_turn_that_already_ran_a_tool_is_not_retried(live):
    """The guard that keeps the retry safe rather than merely convenient.

    The tools here place orders. Replaying a turn that failed *after* a tool call would
    run it again, and the failure mode is a shopper charged twice for recovering from
    our bookkeeping. The service rejects an unknown conversation id before any tool
    runs, so this normally passes trivially — which is precisely why it is checked
    rather than assumed in front of the only control that spends money.
    """
    agent = _FakeAgent(
        conversation_id="conv_fresh",
        fail=_NotFound("Previous response with id 'resp_old' not found.", 404),
    )
    await conversation.remember("cart-6", "shopper-a", "resp_old")
    _cold_replica()

    ctx = telemetry.bind_session("cart-6", "shopper-a", "turn-1")
    with telemetry.tool_call("confirm_checkout", {"cart_id": "crt-1"}) as outcome:
        outcome["status"] = "ok"

    with pytest.raises(_NotFound):
        await planner.Concierge(agent=agent)._live_turn("carry on", ctx)

    assert agent.created == [], "a turn that had already run a tool was replayed"
    assert len(agent.runs) == 1


async def test_an_unrelated_failure_is_not_treated_as_a_lost_thread(live):
    """A 404 is not self-describing. A missing deployment is also a 404.

    Restarting the conversation would neither fix that nor make it visible; it would
    spend a second model call and report a guardrail about conversation continuity for
    a configuration problem.
    """
    agent = _FakeAgent(
        conversation_id="conv_fresh",
        fail=_NotFound("The API deployment for this resource does not exist.", 404),
    )
    await conversation.remember("cart-8", "shopper-a", "resp_old")
    _cold_replica()

    ctx = telemetry.bind_session("cart-8", "shopper-a", "turn-1")
    with pytest.raises(_NotFound):
        await planner.Concierge(agent=agent)._live_turn("carry on", ctx)

    assert agent.created == [], "an unrelated 404 restarted the conversation"
    names = [e["name"] for e in telemetry.turn_events(ctx.turn_id, kinds=("guardrail",))]
    assert "conversation_thread_lost" not in names


class _ClientFailure(Exception):
    """The framework's client exception: no status of its own, the SDK error inside it."""


def _wrapped(inner: Exception) -> _ClientFailure:
    outer = _ClientFailure("service failed to complete the prompt", inner)
    outer.__cause__ = inner
    return outer


async def test_a_thread_left_with_an_unanswered_tool_call_is_restarted_once(live):
    """A turn halted mid-tool-call leaves a stored thread the service refuses forever.

    Every later request on it is a ``400 No tool output found for function call``, so
    without this the conversation is dead for the rest of the session. The error also
    arrives wrapped in the framework's own exception, which carries no status; both
    halves of the check have to be found inside it. No tool has run when it arrives, so
    the no-replay guard still holds.
    """
    agent = _FakeAgent(
        conversation_id="conv_fresh",
        fail=_wrapped(_NotFound("No tool output found for function call call_abc123.", 400)),
    )
    await conversation.remember("cart-9", "shopper-a", "resp_orphaned")
    _cold_replica()

    ctx = telemetry.bind_session("cart-9", "shopper-a", "turn-1")
    assert await planner.Concierge(agent=agent)._live_turn("add it to my cart", ctx) == "ok"

    assert agent.resumed == ["resp_orphaned"]
    assert agent.created == ["cart-9"], "the turn should have been retried on a new thread"
    names = [e["name"] for e in telemetry.turn_events(ctx.turn_id, kinds=("guardrail",))]
    assert "conversation_thread_lost" in names


async def test_a_wrapped_unrelated_failure_is_still_not_a_lost_thread(live):
    """Unwrapping must not loosen the rule: status and wording come from one error."""
    agent = _FakeAgent(
        conversation_id="conv_fresh",
        fail=_wrapped(_NotFound("Invalid value for 'temperature'.", 400)),
    )
    await conversation.remember("cart-10", "shopper-a", "resp_old")
    _cold_replica()

    ctx = telemetry.bind_session("cart-10", "shopper-a", "turn-1")
    with pytest.raises(_ClientFailure):
        await planner.Concierge(agent=agent)._live_turn("carry on", ctx)
    assert agent.created == [], "an unrelated 400 restarted the conversation"


async def test_a_store_that_cannot_be_read_degrades_to_a_new_conversation(live, monkeypatch):
    """Losing the thread is bad. Failing the turn to announce it is worse.

    A shopper whose conversation cannot be resumed can still be helped, starting over.
    One who gets an error has lost both the thread and the turn.
    """
    async def boom(*_: Any, **__: Any) -> None:
        raise RuntimeError("cosmos unreachable")

    await conversation.remember("cart-2", "shopper-a", "conv_a")
    _cold_replica()
    monkeypatch.setattr(store, "read", boom)

    agent = _FakeAgent(conversation_id="conv_new")
    ctx = telemetry.bind_session("cart-2", "shopper-a", "turn-1")
    assert await planner.Concierge(agent=agent)._live_turn("carry on", ctx) == "ok"

    assert agent.created == ["cart-2"], "the turn should have continued on a new thread"
    names = [e["name"] for e in telemetry.turn_events(ctx.turn_id, kinds=("guardrail",))]
    assert "conversation_resume_failed" in names
