"""An order from another conversation must not read as this conversation's.

`get_order` is owner-scoped on purpose — "when does my order arrive?" is asked in whatever
conversation the shopper happens to be in, rarely the one that placed the order. Called with
no reference it returns the shopper's most recent order across every session, which is the
right answer to that question and the wrong answer to "have I ordered this?".

The cost of that choice is a reply that mixes conversations, and for a while it mixed them
silently: every field described the order, none described when it was agreed. The Travel
equivalent of this tool is where that actually cost something — in run ``20260930-204439``,
an owner-scoped lookup returned a confirmed booking from a ten-hour-old session with nothing
in the row marking it as older, and the trip being planned was declined as already booked.
This tool had the same shape and the same silence; it was not exercised on the path that
would have exposed it.

These tests hold the field that closes it, in both directions:

1. An order from another session is still returned, and is marked as not belonging here —
   in the boolean, in the count, and in the sentence a caller is most likely to quote.
2. An order from this session is marked as belonging here.
3. With no session context, provenance reads as *unknown*, never as local.
"""

from __future__ import annotations

import pytest

from shopping_concierge import store, telemetry
from shopping_concierge.tools import checkout

THIS_SESSION = "ses-current"
OTHER_SESSION = "ses-from-last-week"
SHOPPER = "shopper-a"


async def _order(session_id: str, reference: str, placed_at: str) -> None:
    """One confirmed order, owned by SHOPPER, placed in ``session_id``."""
    await store.create(
        "orders",
        {
            "id": f"ord-{reference.lower().replace('-', '')}",
            "userId": SHOPPER,
            "sessionId": session_id,
            "orderReference": reference,
            "status": "confirmed",
            "orderTotalUsd": 401.34,
            "subtotalUsd": 380.0,
            "lines": [{"sku": "sku-1", "quantity": 1}],
            "estimatedDeliveryDate": "2026-10-07",
            "placedAt": placed_at,
        },
    )


@pytest.fixture
def bound(clean_store):
    # Two bindings. `telemetry.bind_session` carries the conversation and
    # `store.set_current_user` carries the shopper; they are separate ContextVars, and a
    # test that sets only the first queries as the demo user and gets an empty result —
    # which reads exactly like a passing isolation test.
    telemetry.bind_session(THIS_SESSION, SHOPPER)
    store.set_current_user(SHOPPER)
    yield


async def test_an_order_from_another_conversation_is_flagged_as_such(bound):
    await _order(OTHER_SESSION, "ORD-QBQ7S5", "2026-09-30T10:38:17+00:00")

    result = await checkout.get_order()

    # Still found: the shopper owns it and is entitled to ask about it.
    assert result["found"] is True
    assert result["order_reference"] == "ORD-QBQ7S5"
    # But not attributable to the conversation in progress.
    assert result["from_this_conversation"] is False
    assert result["session_id"] == OTHER_SESSION
    assert result["orders_in_this_conversation"] == 0
    # The sentence carries it too. A caller that reads one field reads this one.
    assert "earlier conversation" in result["message"]


async def test_an_order_placed_here_is_flagged_as_belonging_here(bound):
    await _order(THIS_SESSION, "ORD-QBQ7S5", "2026-09-30T10:38:17+00:00")

    result = await checkout.get_order()

    assert result["from_this_conversation"] is True
    assert result["session_id"] == THIS_SESSION
    assert result["orders_in_this_conversation"] == 1
    assert "earlier conversation" not in result["message"]


async def test_the_most_recent_order_may_be_someone_elses_conversation(bound):
    """The default path: no reference, so the newest order wins regardless of session.

    This is the shape that made the Travel failure possible. The newest order is the
    one returned, it is the one the caller reasons about, and its provenance is the
    thing that used to be missing from the reply.
    """
    await _order(THIS_SESSION, "ORD-OLDER00", "2026-09-29T09:00:00+00:00")
    await _order(OTHER_SESSION, "ORD-NEWER00", "2026-09-30T10:38:17+00:00")

    result = await checkout.get_order()

    assert result["order_reference"] == "ORD-NEWER00"
    assert result["from_this_conversation"] is False
    # One of the two orders is this conversation's, and the count says so even though
    # the order actually returned is not it.
    assert result["orders_placed"] == 2
    assert result["orders_in_this_conversation"] == 1


async def test_lookup_by_reference_carries_provenance_too(bound):
    await _order(OTHER_SESSION, "ORD-QBQ7S5", "2026-09-30T10:38:17+00:00")

    result = await checkout.get_order("ORD-QBQ7S5")

    assert result["from_this_conversation"] is False
    assert result["orders_in_this_conversation"] == 0


async def test_absent_session_context_reads_as_not_local(clean_store):
    """Unknown provenance must not default to "this conversation".

    Reporting an unknown as local would reintroduce the false claim in the case hardest
    to notice, because there is no second session to compare against.
    """
    telemetry.bind_session("", SHOPPER)
    store.set_current_user(SHOPPER)
    assert telemetry.current_context().session_id.startswith("anon-")

    await _order(OTHER_SESSION, "ORD-QBQ7S5", "2026-09-30T10:38:17+00:00")

    result = await checkout.get_order()

    assert result["from_this_conversation"] is False
    assert result["orders_in_this_conversation"] == 0


async def test_no_orders_at_all_still_reports_the_count(bound):
    """The empty reply carries the same field, so a caller never has to special-case it."""
    result = await checkout.get_order()

    assert result["found"] is False
    assert result["orders_placed"] == 0
    assert result["orders_in_this_conversation"] == 0
