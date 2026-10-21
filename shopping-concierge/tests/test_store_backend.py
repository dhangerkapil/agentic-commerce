"""The store's contract, at the seam where the SDK's vocabulary becomes ours.

Everything above :mod:`store` is written against two names — a document comes back, or
``PreconditionFailed`` says the document changed since it was read. That works only if
the translation underneath is right, and the translation is the one part of the module
the in-memory backend cannot exercise: ``MemoryBackend`` raises our exception directly,
so a suite that only runs offline proves the callers and never the seam.

So these tests construct the **real installed exception classes** and feed them to the
**real** ``CosmosBackend`` through a container double. No network, no credential, no
Cosmos: what is being tested is which Python types the SDK raises and whether this
module recognises them, and that is answerable on a laptop.

The reason it is worth its own file is a defect that lived here. The first conditional
write caught ``azure.core.exceptions.ResourceModifiedError`` — the name that reads like
"the document was modified" — and Cosmos does not raise it. Every offline test passed;
in deployment the 412 would have escaped as an SDK type no caller catches, and the
reread-and-decide path those tests were written to prove would never have run.
"""

from __future__ import annotations

from typing import Any

import pytest

from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosHttpResponseError,
    CosmosResourceNotFoundError,
)

from shopping_concierge import store


class _Response:
    """The parts of an HTTP response the SDK's exceptions read when constructed.

    Deliberately not a mock. The exception classes below derive their ``status_code``
    from this object, which means the status the tests assert on is one the SDK
    computed rather than one a test handed it.
    """

    def __init__(self, status_code: int, reason: str) -> None:
        self.status_code = status_code
        self.reason = reason
        self.headers: dict[str, str] = {}
        self.content_type = "application/json"

    def text(self, *_args: Any, **_kwargs: Any) -> str:
        return "{}"


def _sdk_412() -> CosmosAccessConditionFailedError:
    """The exception the installed SDK raises on a failed ``If-Match``.

    Constructed the way ``azure/cosmos/aio/_asynchronous_request.py`` constructs it —
    message and response, no explicit status code — so the class *and* the status both
    come from the SDK rather than from this file.
    """
    return CosmosAccessConditionFailedError(
        message="One of the specified pre-condition is not met",
        response=_Response(412, "Precondition Failed"),
    )


def _sdk_404() -> CosmosResourceNotFoundError:
    return CosmosResourceNotFoundError(
        message="Entity with the specified id does not exist in the system",
        response=_Response(404, "Not Found"),
    )


def _sdk_500() -> CosmosHttpResponseError:
    return CosmosHttpResponseError(
        message="Unknown server error occurred when processing this request",
        response=_Response(500, "Internal Server Error"),
    )


class _Container:
    """A container client that records what it was asked and then does as it is told."""

    def __init__(self, fail_with: Exception | None = None) -> None:
        self.fail_with = fail_with
        self.upserted: list[dict[str, Any]] = []
        self.replaced: list[dict[str, Any]] = []

    async def upsert_item(self, doc: dict[str, Any]) -> dict[str, Any]:
        self.upserted.append(dict(doc))
        return dict(doc)

    async def replace_item(
        self, *, item: str, body: dict[str, Any], etag: str = "", match_condition: Any = None,
    ) -> dict[str, Any]:
        self.replaced.append(
            {"item": item, "etag": etag, "match_condition": match_condition, "body": dict(body)}
        )
        if self.fail_with is not None:
            raise self.fail_with
        return dict(body)


def _backend(container: _Container) -> store.CosmosBackend:
    """A real ``CosmosBackend`` whose only replaced part is the container lookup.

    ``_container`` is the single method that would need a credential and a socket.
    Everything the tests care about — the call shape, the ``except`` clauses, the type
    that comes out — is the backend's own code.
    """
    backend = store.CosmosBackend("https://example.invalid/", "unused")

    async def _lookup(_name: str) -> _Container:
        return container

    backend._container = _lookup  # type: ignore[method-assign]
    return backend


DOC = {"id": "crt-1", "userId": "shopper-1", "status": "active"}


# ── The SDK's 412, in the two shapes it can arrive in ────────────────────────────────


async def test_the_cosmos_precondition_failure_arrives_as_our_own_lost_race():
    """The defect itself: the real 412 class must not escape this module.

    Non-vacuity is not "the test failed before the fix" here — it is stronger. The
    assertion below records that the exception is *not* the type the first version
    caught, so a reader can see that the old handler could not have matched it.
    """
    failure = _sdk_412()
    assert not isinstance(failure, ResourceModifiedError)

    backend = _backend(_Container(fail_with=failure))

    with pytest.raises(store.PreconditionFailed) as caught:
        await backend.upsert("carts", DOC, if_match='"0001"')

    assert "changed since it was read" in str(caught.value)
    assert caught.value.__cause__ is failure


async def test_a_412_raised_without_its_own_class_is_still_a_lost_race():
    """The status is asked as well as the class, and one answer is enough.

    The SDK's item path raises the named class, but it is not the only place in the
    package that constructs a ``CosmosHttpResponseError``, and a retry or hedging layer
    that re-raises a status without reconstructing the subclass would otherwise walk
    through untranslated. This costs one ``or``.
    """
    failure = CosmosHttpResponseError(
        message="One of the specified pre-condition is not met",
        response=_Response(412, "Precondition Failed"),
    )
    backend = _backend(_Container(fail_with=failure))

    with pytest.raises(store.PreconditionFailed):
        await backend.upsert("carts", DOC, if_match='"0001"')


# ── The neighbours of 412, which must keep behaving as they did ──────────────────────


async def test_a_document_that_vanished_reaches_the_not_found_clause():
    """A 404 is a lost race too, and the *wording* proves which clause handled it.

    ``CosmosResourceNotFoundError`` inherits from both names the handler catches, and
    ``except`` clauses are exclusive, so their order decides. Asserting the message
    rather than only the type is what makes this a test of the ordering: if the status
    clause came first, the 404 would fail its check and be re-raised as an SDK type.
    """
    backend = _backend(_Container(fail_with=_sdk_404()))

    with pytest.raises(store.PreconditionFailed) as caught:
        await backend.upsert("carts", DOC, if_match='"0001"')

    assert "vanished between the read and the write" in str(caught.value)


async def test_an_unrelated_failure_is_not_dressed_up_as_a_lost_race():
    """A 500 must propagate.

    The caller's response to ``PreconditionFailed`` is to read again and retry, which is
    precisely the wrong thing to do to a server error — it would turn one outage into
    five attempts and then report the wrong cause.
    """
    failure = _sdk_500()
    backend = _backend(_Container(fail_with=failure))

    with pytest.raises(CosmosHttpResponseError) as caught:
        await backend.upsert("carts", DOC, if_match='"0001"')

    assert caught.value is failure


# ── The call the backend actually makes ──────────────────────────────────────────────


async def test_a_conditional_write_sends_the_token_as_an_access_condition():
    """``replace_item``, the caller's token, and ``IfNotModified`` — all three.

    Sending the token without the match condition is the failure that would make every
    other test in this file pass while the server accepted stale writes, because the
    exception under test would simply never be raised.
    """
    container = _Container()
    saved = await _backend(container).upsert("carts", DOC, if_match='"000000000001"')

    assert container.upserted == []
    assert len(container.replaced) == 1
    call = container.replaced[0]
    assert call["item"] == "crt-1"
    assert call["etag"] == '"000000000001"'
    assert call["match_condition"] is MatchConditions.IfNotModified
    assert saved["id"] == "crt-1"


async def test_an_ordinary_write_attaches_no_access_condition():
    """Without a token the write is an upsert, and cannot fail on a version.

    Almost every write in the application is this one. A cart edit losing to another
    cart edit is not a lost decision — both writers are the same shopper — and making
    them all conditional would add a retry loop to paths that have nothing to decide.
    """
    container = _Container()
    await _backend(container).upsert("carts", DOC)

    assert container.replaced == []
    assert len(container.upserted) == 1


# ── The assumption the fix rests on, pinned ──────────────────────────────────────────


def test_the_412_class_still_sits_where_this_module_expects_it():
    """A hierarchy assumption, asserted rather than believed.

    This is the test that would have caught the original defect at the moment it was
    written. It says out loud what the handler needs: the 412 is a
    ``CosmosHttpResponseError`` carrying that status, and it is *not* azure-core's
    ``ResourceModifiedError``. If a future SDK moves it, this fails with the reason,
    instead of deployment failing without one.
    """
    failure = _sdk_412()

    assert isinstance(failure, CosmosHttpResponseError)
    assert failure.status_code == 412
    assert not isinstance(failure, ResourceModifiedError)
    assert store._is_lost_race(failure)
    assert not store._is_lost_race(_sdk_404())
    assert not store._is_lost_race(_sdk_500())


def test_the_412_is_recognised_even_with_no_status_on_it():
    """The class half of the question, on its own.

    ``CosmosHttpResponseError`` derives its status from the response it is handed, and
    the SDK constructs these itself in more than one place — with no response, the
    status is ``0``. Nothing in the installed item path does that today; the point is
    that recognising the 412 does not *depend* on it not happening. Without this case
    the two halves of :func:`store._is_lost_race` would be indistinguishable, and half
    of it would be untested decoration.
    """
    assert store._is_lost_race(
        CosmosAccessConditionFailedError(message="One of the specified pre-condition is not met")
    )


# ── The other backend, which has to mean the same thing ──────────────────────────────


async def test_the_memory_backend_refuses_a_stale_token():
    """The offline backend's half of the same contract.

    It stamps an ``_etag`` on every write for this reason: code that depends on a
    document having a version then fails in tests rather than only in production.
    """
    backend = store.MemoryBackend()
    first = await backend.upsert("carts", dict(DOC))

    await backend.upsert("carts", dict(first) | {"status": "ordered"})

    with pytest.raises(store.PreconditionFailed):
        await backend.upsert("carts", dict(first) | {"status": "abandoned"}, if_match=first["_etag"])


async def test_the_memory_backend_accepts_the_current_token_and_moves_it_on():
    backend = store.MemoryBackend()
    first = await backend.upsert("carts", dict(DOC))

    second = await backend.upsert(
        "carts", dict(first) | {"status": "ordered"}, if_match=first["_etag"]
    )

    assert second["status"] == "ordered"
    assert second["_etag"] != first["_etag"]


async def test_a_token_for_a_document_that_is_not_there_is_not_a_create():
    """A conditional write is not an upsert that happens to check first.

    ``replace_item`` on Cosmos cannot resurrect a deleted document, and the fallback
    must not either — a caller holding a version wants to be told the world moved, not
    to have its stale copy reinstated.
    """
    backend = store.MemoryBackend()

    with pytest.raises(store.PreconditionFailed):
        await backend.upsert("carts", dict(DOC), if_match='"000000000001"')
