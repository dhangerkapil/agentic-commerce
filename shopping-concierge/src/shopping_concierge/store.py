"""Persistence, and the identity every row is scoped to.

Every container partitions on ``/userId`` and every helper here takes the partition
key explicitly. No cross-partition query is issued anywhere in this package, so
per-shopper isolation is a property of the data access layer rather than a rule the
model is asked to respect: a prompt injection that talks the agent into reading
someone else's cart has nothing to call.

## Two backends, one interface

``CosmosBackend`` is the deployed path. ``MemoryBackend`` is the fallback when
``COSMOS_ENDPOINT`` is unset, and it exists for a specific reason rather than as a
convenience — the evaluation suite, the unit tests and a laptop demo must all be
runnable by someone with no Azure subscription, and a store that raises on import
would make "can I try this?" an infrastructure project. The two are interchangeable
and the tools above them contain no branch on which one is active.

What the fallback deliberately does **not** do is pretend to be durable. It reports
``durable == False``, the health endpoint surfaces that, and every artefact produced
against it is labelled.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import time
from contextvars import ContextVar
from typing import Any

from . import telemetry
from .config import settings

logger = logging.getLogger(__name__)


class PreconditionFailed(Exception):
    """A conditional write lost: the document changed between the read and the write.

    Raised rather than returned because every caller of a conditional write has to do
    something about it, and a boolean that can be ignored is how a lost update becomes
    invisible. The recovery is always the same shape — read again, decide again, write
    again — and it is the *deciding* that matters, not the retry.

    Both backends raise this one type. Cosmos signals it with an HTTP 412 surfaced as
    its own exception class, and the in-memory backend compares the ``_etag`` it stamps;
    translating both here is what keeps the callers free of a branch on which store is
    running, which is the property the rest of this module is built on.
    """


#: HTTP 412. Cosmos answers a failed ``If-Match`` with it, and nothing else this module
#: sends can provoke one, because a precondition is the only condition it ever attaches.
_PRECONDITION_FAILED = 412


def _is_lost_race(exc: Exception) -> bool:
    """Is this Cosmos saying the document changed under a conditional write?

    Two questions, because each alone has failed. Asking only for the class is what the
    first version of this did — by the wrong name: it caught azure-core's
    ``ResourceModifiedError``, which reads like the right abstraction and is not in the
    hierarchy at all. ``CosmosAccessConditionFailedError`` derives from
    ``CosmosHttpResponseError``, so the 412 walked straight past the handler and the
    caller's reread-and-decide path was unreachable in deployment while every test
    against the in-memory backend passed. A hierarchy that looks right is not evidence.

    Asking only for the status would in turn trust a field the SDK is free to leave
    unset on a variant it constructs itself. Either answer is sufficient; needing both
    to be wrong at once is the point.
    """
    from azure.cosmos.exceptions import CosmosAccessConditionFailedError

    return (
        isinstance(exc, CosmosAccessConditionFailedError)
        or getattr(exc, "status_code", None) == _PRECONDITION_FAILED
    )


#: Container name -> partition key path. The single source for both provisioning
#: (``scripts/provision_cosmos.sh`` reads it) and the in-memory backend.
CONTAINERS: dict[str, str] = {
    # One document per cart. Plural per shopper — someone can be pricing a work
    # laptop in one tab and a gift in another — so id is a generated ``crt-<hex>``
    # rather than the user id.
    "carts": "/userId",
    # Sandbox orders. Written only by ``tools/checkout.confirm_checkout``.
    "orders": "/userId",
    # Shopper preferences — the Memory/Context stage of the lifecycle. One
    # document per shopper, id == userId, because it is point-read on every turn.
    "profiles": "/userId",
    # Per-session working state: the offer cache that makes "add the second one"
    # resolvable across turns, and the carried need that survives a turn landing on a
    # different replica. Both TTL'd, because both are worthless once stale. Its own
    # container and not a field on the profile, which is point-read every turn and
    # should not carry something that turns over every few minutes.
    #
    # Deliberately **not** a transcript. Nothing in this system stores what was said —
    # the event log records what the agent *did*. That is a retention decision, and it
    # is the reason ``judge.py`` scores traces rather than conversations.
    "sessions": "/userId",
    # Single-use checkout consent tokens. TTL-enabled; see ``confirmation_ttl_s``.
    "confirmations": "/userId",
    # Human judgements on a turn — thumbs, ratings, comments. Partitioned on the
    # shopper like everything else, so a person's feedback is readable back to them
    # and to nobody else. Explicitly **no TTL**: this is the one kind of record here
    # that cannot be regenerated by re-running anything, and an evaluation dataset
    # built from it in six months is the point rather than a side effect.
    "annotations": "/userId",
    # The payment ledger: every provider step, written before it is sent, plus purchase
    # instructions, enrolments and MCP session closes. **No TTL**, like annotations: it is
    # the only record of money and credentials, and nothing may expire it. Written only
    # by the ``payments`` package; the simulated rail never writes here.
    "payments": "/userId",
    # The KPI drawer's shared copy of the event log, written by ``eventstore``. The one
    # container whose partition value is not a shopper: it is a day bucket,
    # ``kpi-events:<solution>:<YYYY-MM-DD>``, and only the aggregate ``GET /api/kpi``
    # reads it, so no shopper route can reach it and no query here crosses partitions.
    # Each document carries a 30-day ``ttl``.
    "events": "/userId",
}


# --------------------------------------------------------------------------------
# Who the current request belongs to
# --------------------------------------------------------------------------------

_current_user: ContextVar[str] = ContextVar("ac_current_user", default="")


def set_current_user(user_id: str) -> None:
    _current_user.set(user_id or settings().demo_user_id)


def current_user() -> str:
    """The shopper this request belongs to.

    Deliberately **not** a tool argument. If the model could choose the user id,
    "show me the cart for <someone else>" becomes an account-takeover primitive, and
    it is a sentence an attacker can write into a product review — which this agent
    retrieves and summarises as a first-class feature, so the injection path is not
    hypothetical. The value is bound by middleware from an authenticated header
    before any tool runs.
    """
    return _current_user.get() or settings().demo_user_id


# --------------------------------------------------------------------------------
# Backends
# --------------------------------------------------------------------------------

class MemoryBackend:
    """Process-local store with Cosmos semantics, including TTL.

    TTL is honoured on read rather than by a sweeper thread: the only consumer is
    the checkout consent gate, which reads a token exactly once, so a lazy check is
    both sufficient and easier to reason about than a background task nobody
    remembers to stop.
    """

    durable = False
    kind = "memory"

    def __init__(self) -> None:
        self._data: dict[str, dict[tuple[str, str], dict[str, Any]]] = {
            name: {} for name in CONTAINERS
        }
        self._expiry: dict[tuple[str, str, str], float] = {}
        #: Bumped on every write, and stamped onto the document as ``_etag``. Cosmos
        #: returns an ``_etag`` on every item it stores, so carrying one here makes the
        #: fallback *more* faithful rather than less: code that depends on a document
        #: having a version now fails in tests instead of only in production.
        self._version = 0

    def _expired(self, container: str, item_id: str, user_id: str) -> bool:
        deadline = self._expiry.get((container, item_id, user_id))
        if deadline is None:
            return False
        if time.time() < deadline:
            return False
        self._data[container].pop((item_id, user_id), None)
        self._expiry.pop((container, item_id, user_id), None)
        return True

    async def read(self, container: str, item_id: str, user_id: str) -> dict[str, Any] | None:
        if not isinstance(item_id, str) or not item_id.strip():
            return None
        if self._expired(container, item_id, user_id):
            return None
        doc = self._data[container].get((item_id, user_id))
        return copy.deepcopy(doc) if doc else None

    def _write(
        self, container: str, doc: dict[str, Any], *, if_match: str = "",
    ) -> dict[str, Any]:
        """The write itself, with no ``await`` anywhere in it.

        Split out of :meth:`upsert` so that :meth:`create` can reach it without going
        through a public coroutine. That is not tidiness — see :meth:`create`, whose
        whole guarantee is that nothing suspends between its membership test and its
        write. Routing through ``self.upsert`` made that guarantee depend on a
        *subclass* not overriding ``upsert`` with anything that yields, and a test
        double that did exactly that turned one order into two.

        ``if_match`` makes the write conditional on the document not having changed
        since the version the caller read, and the same "nothing suspends" property is
        what makes the comparison meaningful: the check and the write are one step.
        An expired document counts as absent, so a stale token cannot match a row that
        is only still in the dict because nothing has read it lately.
        """
        key = (doc["id"], doc["userId"])
        if if_match:
            expired = self._expired(container, key[0], key[1])
            held = None if expired else self._data[container].get(key)
            if held is None or str(held.get("_etag") or "") != if_match:
                raise PreconditionFailed(
                    f"{container}/{key[0]} changed since it was read"
                )
        stored = copy.deepcopy(doc)
        self._version += 1
        stored["_etag"] = f'"{self._version:012x}"'
        self._data[container][key] = stored
        ttl = stored.get("ttl")
        if isinstance(ttl, int) and ttl > 0:
            self._expiry[(container, stored["id"], stored["userId"])] = time.time() + ttl
        else:
            # Cosmos DB reads an item's ttl afresh on every write, so an earlier deadline does not
            # outlive a rewrite, and -1 never expires. This store models no container default, so
            # a row without a positive ttl never expires here.
            self._expiry.pop((container, stored["id"], stored["userId"]), None)
        return copy.deepcopy(stored)

    async def upsert(
        self, container: str, doc: dict[str, Any], *, if_match: str = "",
    ) -> dict[str, Any]:
        return self._write(container, doc, if_match=if_match)

    async def delete(self, container: str, item_id: str, user_id: str, *, if_match: str = "") -> bool:
        """Delete one item; with ``if_match``, only the version the caller read.

        The check and the delete are one step, as in :meth:`_write`. A document that changed
        since raises :class:`PreconditionFailed`; one already gone, or expired, is ``False``.
        """
        if if_match:
            held = None if self._expired(container, item_id, user_id) else self._data[container].get((item_id, user_id))
            if held is None:
                return False
            if str(held.get("_etag") or "") != if_match:
                raise PreconditionFailed(f"{container}/{item_id} changed since it was read")
        self._expiry.pop((container, item_id, user_id), None)
        return self._data[container].pop((item_id, user_id), None) is not None

    async def create(self, container: str, doc: dict[str, Any]) -> bool:
        """Write only if that id is free. ``False`` means someone else got there first.

        ``upsert`` cannot express "at most one of these may ever exist" — its entire
        contract is that writing twice is the same as writing once, which is the right
        property for a cart and exactly the wrong one for an order.

        There is no ``await`` between the membership test and the write, so on one event
        loop this is atomic in the same sense the Cosmos version is. That property is
        structural rather than incidental: the write goes through :meth:`_write`, which
        is not a coroutine and so cannot be given a suspension point by an override.
        """
        key = (doc["id"], doc["userId"])
        if key in self._data[container] and not self._expired(container, key[0], key[1]):
            return False
        self._write(container, doc)
        return True

    async def query(
        self, container: str, user_id: str, *, limit: int = 50, order_desc: str = "createdAt"
    ) -> list[dict[str, Any]]:
        rows = [
            copy.deepcopy(doc)
            # A snapshot, not the live view. ``_expired`` *deletes*, so asking it while
            # iterating the mapping raises ``RuntimeError: dictionary changed size during
            # iteration`` the first time a listed container holds anything past its
            # deadline. No caller listed ``confirmations`` before, which is the one
            # container where expiry is routine rather than theoretical.
            for (item_id, owner), doc in list(self._data[container].items())
            if owner == user_id and not self._expired(container, item_id, owner)
        ]
        rows.sort(key=lambda d: str(d.get(order_desc, "")), reverse=True)
        return rows[:limit]

    async def query_session(
        self, container: str, user_id: str, session_id: str, *,
        limit: int = 50, order_desc: str = "updatedAt",
    ) -> list[dict[str, Any]]:
        rows = [
            copy.deepcopy(doc)
            for (item_id, owner), doc in list(self._data[container].items())
            if owner == user_id
            and doc.get("sessionId") == session_id
            and not self._expired(container, item_id, owner)
        ]
        rows.sort(key=lambda d: str(d.get(order_desc, "")), reverse=True)
        return rows[:limit]

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class CosmosBackend:
    """Azure Cosmos DB, Entra-only.

    The client is created lazily and reused. ``DefaultAzureCredential`` performs
    managed-identity discovery on its first token, and doing that per tool call shows
    up as latency in every single trace.
    """

    durable = True
    kind = "cosmos"

    def __init__(self, endpoint: str, database: str) -> None:
        self._endpoint = endpoint
        self._database = database
        self._client: Any = None
        self._credential: Any = None
        self._lock = asyncio.Lock()

    async def _db(self) -> Any:
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    from azure.cosmos.aio import CosmosClient
                    from azure.identity.aio import DefaultAzureCredential

                    self._credential = DefaultAzureCredential()
                    self._client = CosmosClient(self._endpoint, credential=self._credential)
        return self._client.get_database_client(self._database)

    async def _container(self, name: str) -> Any:
        db = await self._db()
        return db.get_container_client(name)

    async def read(self, container: str, item_id: str, user_id: str) -> dict[str, Any] | None:
        """Point-read one item, or ``None``.

        The empty-id guard is not defensive padding. An empty item id does not raise:
        it builds the URL ``.../docs/`` with nothing after the slash, which is the
        *list documents* route, so Cosmos returns a feed — ``{"Documents": [...]}`` —
        and that dict is truthy. The caller gets a successful "read" of an object
        containing every document in the partition. On the confirmation-token path
        the id is model-influenced, so "the caller would never pass an empty string"
        is not an assumption available to us. The ``"id" in doc`` check below is the
        second half of the same guard: a real item always carries its own id, a feed
        does not.
        """
        if not isinstance(item_id, str) or not item_id.strip():
            return None
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        client = await self._container(container)
        try:
            doc = await client.read_item(item=item_id, partition_key=user_id)
        except CosmosResourceNotFoundError:
            return None
        return doc if isinstance(doc, dict) and "id" in doc else None

    async def upsert(
        self, container: str, doc: dict[str, Any], *, if_match: str = "",
    ) -> dict[str, Any]:
        """Write the document, optionally only if nobody else has since it was read.

        Unconditional by default, which is the right contract for almost everything
        here: a cart edit, a session, a preference. ``if_match`` is for the one shape
        where losing is not equivalent to never having written — a document another
        process records a decision on, where writing a copy taken before that decision
        deletes it silently.

        ``replace_item`` rather than ``upsert_item`` because only replace carries an
        access condition; the difference in behaviour is that a document deleted since
        the read is a failure here instead of a resurrection, which is what a caller
        holding a version wants either way.
        """
        client = await self._container(container)
        if not if_match:
            return await client.upsert_item(doc)

        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceNotFoundError
        from azure.cosmos.exceptions import CosmosHttpResponseError

        try:
            return await client.replace_item(
                item=str(doc["id"]), body=doc,
                etag=if_match, match_condition=MatchConditions.IfNotModified,
            )
        except ResourceNotFoundError as exc:
            # The document went away between the read and the write. Same thing to the
            # caller as losing a race — what you read is no longer what is there — so it
            # arrives as the same type.
            #
            # This clause has to come first. ``CosmosResourceNotFoundError`` inherits
            # from *both* names imported above, and except clauses are exclusive, so the
            # order decides which one sees it; below the other clause a 404 would reach
            # the status check, fail it, and be re-raised as an SDK type no caller
            # catches. The ordering is load-bearing, not stylistic.
            raise PreconditionFailed(
                f"{container}/{doc.get('id')} vanished between the read and the write"
            ) from exc
        except CosmosHttpResponseError as exc:
            if not _is_lost_race(exc):
                raise
            raise PreconditionFailed(
                f"{container}/{doc.get('id')} changed since it was read"
            ) from exc

    async def delete(self, container: str, item_id: str, user_id: str, *, if_match: str = "") -> bool:
        """Delete one item. ``False`` when it was already gone.

        The return value carries meaning: the checkout gate redeems a confirmation by
        deleting it and treats ``False`` as "someone else redeemed it first". A delete
        that silently succeeded on a missing item would turn a double-submit into two
        orders.

        With ``if_match``, only the version the caller read is deleted: Cosmos DB answers a
        delete whose ``If-Match`` no longer matches with 412, raised here as
        :class:`PreconditionFailed`, so a document that changed since the read — a fence put in
        its place among them — is never deleted on the strength of an older read.
        """
        from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceNotFoundError

        client = await self._container(container)
        try:
            if if_match:
                from azure.core import MatchConditions

                await client.delete_item(item=item_id, partition_key=user_id,
                                         etag=if_match, match_condition=MatchConditions.IfNotModified)
            else:
                await client.delete_item(item=item_id, partition_key=user_id)
            return True
        except CosmosResourceNotFoundError:
            # First: it derives from the class below, and a missing item is "already gone".
            return False
        except CosmosHttpResponseError as exc:
            if not (if_match and _is_lost_race(exc)):
                raise
            raise PreconditionFailed(f"{container}/{item_id} changed since it was read") from exc

    async def create(self, container: str, doc: dict[str, Any]) -> bool:
        """Insert-if-absent. ``False`` means the id was already taken.

        This is the durable half of "one order per cart". The id is derived from the
        cart rather than drawn at random, so two racing redemptions ask the database
        to create the *same* document and it refuses the second — an invariant the
        store enforces, rather than a rule the caller tries to remember between a read
        and a write.
        """
        from azure.cosmos.exceptions import CosmosResourceExistsError

        client = await self._container(container)
        try:
            await client.create_item(doc)
            return True
        except CosmosResourceExistsError:
            return False

    async def query(
        self, container: str, user_id: str, *, limit: int = 50, order_desc: str = "createdAt"
    ) -> list[dict[str, Any]]:
        # Single-partition by construction: the partition key is passed explicitly
        # *and* repeated in the WHERE clause, so this cannot silently become a
        # cross-partition scan if the container's key is ever changed under it.
        query = (
            f"SELECT TOP @limit * FROM c WHERE c.userId = @user "
            f"ORDER BY c.{order_desc} DESC"
        )
        client = await self._container(container)
        items = client.query_items(
            query=query,
            parameters=[
                {"name": "@user", "value": user_id},
                {"name": "@limit", "value": limit},
            ],
            partition_key=user_id,
        )
        return [item async for item in items]

    async def query_session(
        self, container: str, user_id: str, session_id: str, *,
        limit: int = 50, order_desc: str = "updatedAt",
    ) -> list[dict[str, Any]]:
        # The session predicate goes in the query, not in a comprehension over the
        # result. Filtering afterwards means a shopper with more than ``limit``
        # carts can have this session's cart fall outside the page and come back as
        # "no cart in progress" — which the planner would answer by creating a second
        # one, silently, on top of the first.
        query = (
            f"SELECT TOP @limit * FROM c "
            f"WHERE c.userId = @user AND c.sessionId = @session "
            f"ORDER BY c.{order_desc} DESC"
        )
        client = await self._container(container)
        items = client.query_items(
            query=query,
            parameters=[
                {"name": "@user", "value": user_id},
                {"name": "@session", "value": session_id},
                {"name": "@limit", "value": limit},
            ],
            partition_key=user_id,
        )
        return [item async for item in items]

    async def ping(self) -> bool:
        try:
            db = await self._db()
            await db.read()
            return True
        except Exception as exc:  # pragma: no cover - network dependent
            logger.warning("cosmos ping failed: %s", exc)
            return False

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        if self._credential is not None:
            await self._credential.close()
            self._credential = None


_backend: MemoryBackend | CosmosBackend | None = None


def backend() -> MemoryBackend | CosmosBackend:
    global _backend
    if _backend is None:
        cfg = settings()
        if cfg.cosmos_enabled and not os.environ.get("AC_FORCE_MEMORY_STORE"):
            logger.info(
                "store: cosmos database %r on the shared account", cfg.cosmos_database
            )
            _backend = CosmosBackend(cfg.cosmos_endpoint, cfg.cosmos_database)
        else:
            logger.warning(
                "store: in-memory (COSMOS_ENDPOINT unset). State is per-process and "
                "is lost on restart. Not a deployment configuration."
            )
            _backend = MemoryBackend()
    return _backend


def reset_backend() -> None:
    """Drop the cached backend. Test-support only."""
    global _backend
    _backend = None


async def close() -> None:
    global _backend
    if _backend is not None:
        await _backend.close()
        _backend = None


# --------------------------------------------------------------------------------
# Domain helpers
# --------------------------------------------------------------------------------

async def read(container: str, item_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    return await backend().read(container, item_id, user_id or current_user())


async def upsert(
    container: str, doc: dict[str, Any], *, if_match: str = "",
) -> dict[str, Any]:
    """Write a document. With ``if_match``, only if it has not changed since it was read.

    The keyword is forwarded only when it is actually set, so a backend or test double
    that predates conditional writes keeps working on every ordinary path and fails
    loudly on the one path that depends on the guarantee. A double that quietly ignored
    the condition would turn the guarantee off in exactly the tests written to prove it.
    """
    if if_match:
        return await backend().upsert(container, doc, if_match=if_match)
    return await backend().upsert(container, doc)


async def delete(container: str, item_id: str, user_id: str | None = None, *, if_match: str = "") -> bool:
    """Delete one document. With ``if_match``, only if it has not changed since it was read.

    Forwarded only when set, as :func:`upsert` does: a double that predates conditional
    deletes keeps working on every ordinary path and fails loudly on the one that needs it.
    """
    if if_match:
        return await backend().delete(container, item_id, user_id or current_user(), if_match=if_match)
    return await backend().delete(container, item_id, user_id or current_user())


async def create(container: str, doc: dict[str, Any]) -> bool:
    """Insert-if-absent. ``False`` means that id already exists — you lost the race.

    Callers must branch on the result. A ``create`` whose value is discarded is an
    ``upsert`` with extra steps.
    """
    return await backend().create(container, doc)


async def query(
    container: str, user_id: str | None = None, *,
    limit: int = 50, order_desc: str = "createdAt",
) -> list[dict[str, Any]]:
    """This shopper's documents from one container, newest first, capped at ``limit``.

    ``order_desc`` names the field that decides *which* documents come back, not merely
    what order they arrive in — a capped query is a window, and the window is cut by the
    sort. The default suits containers whose documents set ``createdAt``; a container
    whose documents timestamp themselves under another name has to say so, because a
    sort on an absent field is a tie-break, and a tie-break silently decides which of a
    shopper's rows the caller is allowed to see. Sorting the returned page afterwards
    cannot undo that: it reorders what arrived and cannot recall what did not.
    """
    return await backend().query(
        container, user_id or current_user(), limit=limit, order_desc=order_desc
    )


async def query_session(
    container: str, session_id: str = "", user_id: str | None = None, *, limit: int = 50
) -> list[dict[str, Any]]:
    """This session's documents, most recently *updated* first.

    Ordered on ``updatedAt`` rather than ``createdAt``, which is the default
    everywhere else, because the question this answers is "what is being worked on"
    and not "what was started last". The two disagree the moment a shopper returns to
    an earlier cart, and when they disagree the planner edits one cart while the UI
    displays another.
    """
    sid = session_id or telemetry.current_context().session_id
    return await backend().query_session(
        container, user_id or current_user(), sid, limit=limit
    )


async def current_cart(session_id: str = "", user_id: str | None = None) -> dict[str, Any] | None:
    """The cart this session is building, or ``None``.

    Scoped to the session and not merely to the shopper. Carts carry a ``sessionId``
    from the moment they are created, and reading by shopper alone would mean two
    browser tabs share one cart — so the gift being priced in one lands in the order
    placed from the other. In the default demo configuration, where every visitor
    falls back to one shopper id, that would be every visitor sharing one cart.

    A draft outranks an ordered cart of the same session: once a cart is checked
    out, "add the case as well" means a new cart, not an edit to something already
    paid for.
    """
    rows = await query_session("carts", session_id, user_id, limit=20)
    if not rows:
        return None
    drafts = [r for r in rows if r.get("status") != "ordered"]
    return (drafts or rows)[0]


async def get_profile(user_id: str | None = None) -> dict[str, Any]:
    """Shopper preferences. Always returns a document, never ``None``.

    id == userId: one profile per shopper, point-read on every turn that consults
    memory, so a single document makes that a point read rather than a query.
    """
    uid = user_id or current_user()
    return await read("profiles", uid, uid) or {
        "id": uid,
        "userId": uid,
        "preferences": {},
        "history": [],
    }


async def save_profile(profile: dict[str, Any]) -> dict[str, Any]:
    return await upsert("profiles", profile)


async def health() -> dict[str, Any]:
    b = backend()
    cfg = settings()
    return {
        "backend": b.kind,
        "durable": b.durable,
        "database": cfg.cosmos_database if b.durable else "(in-process)",
        "reachable": await b.ping(),
        "containers": sorted(CONTAINERS),
    }
