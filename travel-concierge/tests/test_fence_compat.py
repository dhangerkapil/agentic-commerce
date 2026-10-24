"""Fence compatibility in Travel: a fence at an itinerary's booking key is never a booking.

docs/13, "Releasing an authorization after an ambiguous write". This build creates no fence —
the producer is not built and ``provider.RELEASE_PROOFS`` is empty — so every fence here is
planted by the test, the way the producer would create it. What is under test is everything
else meeting one: each projection that reads bookings leaves it out; a writer that meets one,
late or for a later attempt, reports that nothing was written and never a receipt or a sale; a
later attempt is refused before it pays; nothing deletes the fence or a booking that replaced
one, and nothing lets it expire. Offline throughout: the in-memory store, and the Visa rail wired
to fakes.
"""

from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path

import pytest

from test_payment_booking import (  # noqa: F401 - Travel's payment fixtures and helpers
    SESSION, USER, _agree, _bookings, _confirm, _quote, _refused, _unrecorded, _visa_ready, client,
)
from travel_concierge import outcome, planner, store, telemetry
from travel_concierge.payments import fence, fence_producer, ledger, provider
from travel_concierge.tools import booking
from travel_concierge.tools import itinerary as itinerary_tools
from test_payments import Rail, keys, rail, tenant_env  # noqa: F401 - the Visa rail, wired to fakes

SOURCE = Path(booking.__file__).parents[1]


def _key(itinerary_id: str) -> str:
    return booking.booking_document_id(itinerary_id)


def _fence_for(itinerary_id: str, *, attempt: int = 1, token: str = "tok-release", owner: str = USER) -> dict:
    return fence.fence_document(container="bookings", purchase=_key(itinerary_id), owner=owner, attempt=attempt,
                                token=token, created_at=time.time())


def _plant(itinerary_id: str, **kw) -> dict:
    """A fence at the trip's booking key, created insert-if-absent as the producer would. Returns it as stored."""
    assert asyncio.run(store.create("bookings", _fence_for(itinerary_id, **kw)))
    return _row(itinerary_id)


def _row(itinerary_id: str, owner: str = USER) -> dict | None:
    return asyncio.run(store.read("bookings", _key(itinerary_id), owner))


def _sales() -> list[dict]:
    return [e for e in telemetry._recent if e.get("kind") == "business" and e.get("name") == "booking_completed"]


def _look(turn: str = "turn-look") -> None:
    store.set_current_user(USER)
    telemetry.bind_session(SESSION, USER, turn)


def _earlier_attempt_reversed(rail, itinerary_id: str) -> None:
    """Attempt 1 of this trip's purchase, authorized and then reversed while its booking was absent
    and its attempt stamped — which this build allows — so that a later approval is attempt 2."""
    payer = rail.bind(user=USER, session=SESSION)
    asyncio.run(rail.instruct(payer, hold="cnf-earlier", amount="10.00"))
    provider.set_provider(rail.provider)
    business_ref = _key(itinerary_id)
    purchase = provider.Purchase(
        domain="booking", business_ref=business_ref, hold_id="cnf-earlier", amount="10.00", currency="USD",
        description="1 trip", recovery={"id": business_ref, "userId": USER, "itineraryId": itinerary_id,
                                        "confirmationId": "cnf-earlier"})
    assert asyncio.run(rail.provider.execute(purchase)).status == "authorized"
    assert asyncio.run(rail.provider.reverse(business_ref))["reversed"] is True


# --------------------------------------------------------------------------------
# No projection shows, counts or resumes a fence as a booking
# --------------------------------------------------------------------------------

def test_no_projection_shows_counts_or_resumes_a_fence_as_a_booking(client):
    """The booking lookup the model uses, the turn's outcome, a reloaded page, the trip's edit
    guard and the resume path all read the itinerary's booking key. A fence there is no booking in
    any of them, nothing is counted as a sale, and a booking elsewhere is still found and counted
    alone."""
    itinerary_id, hold_id, _ = _quote(client)
    planted = _plant(itinerary_id)
    _look()
    telemetry._recent.clear()
    nothing = asyncio.run(booking.get_booking())
    assert (nothing["count"], nothing["bookings"], nothing["bookings_in_this_conversation"]) == (0, [], 0)
    _refused(asyncio.run(booking.get_booking(booking_reference="AC-NONE")), "booking_not_found")
    assert asyncio.run(outcome.durable_booking(itinerary_id)) is None
    state, row = asyncio.run(outcome.reconcile(session_id=SESSION, user_id=USER, turn_id="turn-look"))
    assert row is None and state["state"] == "not_committed"
    assert asyncio.run(outcome.session_commerce(SESSION, USER))["booking"] is None
    trip = asyncio.run(store.read("itineraries", itinerary_id, USER))
    assert asyncio.run(itinerary_tools._refuse_if_booked(trip)) == trip, "still a draft, editable"
    assert asyncio.run(booking._resume_committed_booking(trip, itinerary_id, hold_id)) is None
    assert _sales() == [] and _row(itinerary_id) == planted

    elsewhere = {"id": _key("itn-elsewhere"), "userId": USER, "itineraryId": "itn-elsewhere",
                 "bookingReference": "AC-ELSE01", "createdAt": "2026-10-24T00:00:00+00:00", "totalUsd": 12.0,
                 "status": "confirmed"}
    assert asyncio.run(store.create("bookings", elsewhere))
    found = asyncio.run(booking.get_booking())
    assert (found["count"], [b["booking_reference"] for b in found["bookings"]]) == (1, ["AC-ELSE01"])


def test_on_the_simulated_rail_a_fenced_key_takes_no_booking_and_charges_nothing(client):
    """The simulated rail keeps no payment record, so nothing is asked before the redeem; its
    insert meets the fence and says so. Never "already booked", never a receipt or a sale."""
    itinerary_id, hold_id, _ = _quote(client)
    planted = _plant(itinerary_id)
    _agree()
    telemetry._recent.clear()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "booking_fenced")
    assert "takes no payment" in result["message"] and "plan a new trip" in result["remedy"]
    assert _bookings() == [planted] and _sales() == []
    assert asyncio.run(store.read("itineraries", itinerary_id, USER)).get("status") != "booked"


# --------------------------------------------------------------------------------
# A writer that meets a fence: never success, never a receipt
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "after-a-restart"])
def test_a_late_writer_of_the_fenced_attempt_never_reports_a_booking(client, rail, keys, monkeypatch, restart):
    """An authorized payment whose booking insert kept failing, then fenced the way the producer
    would: it takes the attempt's finalization claim over and creates the fence under it. After
    that the old writer's delayed insert cannot land; the same insert again reports "fenced"; the
    spent approval is told the money is held and needs follow-up; the recovery claims and writes
    nothing; and the reversal still refuses, with the money held and nothing sent. After a restart
    too: what is recognised is the stored fence, not anything a process remembers."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = _key(itinerary_id)
    rail.bind(user=USER, session=SESSION)
    taken = asyncio.run(rail.provider.claim_finalization(business_ref, attempt=1, by="release"))
    assert taken["state"] == "claimed"
    planted = _plant(itinerary_id, attempt=1, token=taken["token"])
    rails = [rail]
    if restart:
        rails.append(Rail(keys))
        provider.set_provider(rails[-1].provider)
        rail.bind(user=USER, session=SESSION)
    reversing = provider.get_provider()
    before = asyncio.run(ledger.read(business_ref, USER))
    sent = [r.sent() for r in rails]
    telemetry._recent.clear()

    late = {**before["recovery"], "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    assert asyncio.run(store.create("bookings", late)) is False, "the delayed insert cannot land"
    assert asyncio.run(booking._insert_booking(late)) == ("fenced", None)

    _agree("turn-again")
    again = _confirm(itinerary_id, hold_id)
    _refused(again, "payment_previous_attempt_authorized")
    assert again["payment_recoverable"] is False and "closed for good" in again["message"]
    assert asyncio.run(booking.recover_booking(itinerary_id)) == {
        "recovered": False, "state": "refused", "reason": "booking_fenced"}
    assert asyncio.run(reversing.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}

    after = asyncio.run(ledger.read(business_ref, USER))
    assert after["_etag"] == before["_etag"] and (after["state"], after["exposure"]) == ("authorized", "HELD")
    assert [r.sent() for r in rails] == sent and _sales() == []
    assert _row(itinerary_id) == planted and asyncio.run(booking.get_booking())["count"] == 0


def test_a_booking_whose_insert_meets_a_fence_reports_nothing_booked(client, rail, monkeypatch):
    """The fence lands between the booking's first insert, which raised, and its retry: the retry
    is refused by the store and finds the fence. The turn says nothing was booked and funds may be
    held; no receipt, no sale, the trip is not booked, the claim stays uncertain and the money
    stays held."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    real_create = store.create
    planted: dict = {}

    async def fenced_between_tries(container, doc):
        if container == "bookings" and not planted:
            planted["created"] = await real_create("bookings", _fence_for(itinerary_id))
            raise RuntimeError("offline injected booking store outage")
        return await real_create(container, doc)

    monkeypatch.setattr(store, "create", fenced_between_tries)
    _agree()
    telemetry._recent.clear()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "booking_fenced")
    assert planted == {"created": True}
    assert (result["payment_status"], result["payment_exposure"]) == ("authorized", "HELD")
    assert "not to confirm again" in result["remedy"]
    assert [fence.is_fence(r) for r in _bookings()] == [True] and _sales() == []
    assert asyncio.run(store.read("itineraries", itinerary_id, USER)).get("status") != "booked"
    business_ref = _key(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["state"], record["exposure"], record["finalization"]["state"]) == ("authorized", "HELD", "uncertain")
    sent = rail.sent()
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert asyncio.run(booking.recover_booking(itinerary_id))["reason"] == "booking_fenced"
    assert rail.sent() == sent


# --------------------------------------------------------------------------------
# A later attempt: refused before it pays, and never replaces the fence
# --------------------------------------------------------------------------------

def test_a_later_attempt_is_refused_before_it_pays_when_its_key_holds_a_fence(client, rail):
    """Attempt 1 was reversed and its key fenced. A new approval for the same trip reuses the same
    booking key, so its booking could never be written there: it is refused before the redeem,
    with the approval kept, nothing recorded on the itinerary, no payment attempt and nothing sent."""
    itinerary_id, hold_id, total = _quote(client)
    _earlier_attempt_reversed(rail, itinerary_id)
    planted = _plant(itinerary_id, attempt=1, token="tok-earlier-release")
    _visa_ready(rail, hold_id, total)
    before = asyncio.run(ledger.read(_key(itinerary_id), USER))
    _agree()
    sent = rail.sent()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "booking_place_fenced")
    assert rail.sent() == sent
    assert asyncio.run(store.read("confirmations", hold_id, USER)) is not None, "the approval was not used"
    assert booking._real_rail_attempts(asyncio.run(store.read("itineraries", itinerary_id, USER))) == []
    assert asyncio.run(ledger.read(_key(itinerary_id), USER))["_etag"] == before["_etag"]
    assert outcome.commitment_steps("turn-yes", USER) == (True, True), "refused before the redeem: settled"
    assert _row(itinerary_id) == planted


def test_a_later_attempt_that_meets_a_fence_after_paying_keeps_its_money_held_and_writes_nothing(
    client, rail, monkeypatch,
):
    """The fence appears after the check before paying — the backstop. Attempt 2 is authorized,
    its insert meets attempt 1's fence, and replacing a fence is not built: nothing is written,
    attempt 2's claim stays uncertain and its money held, the recovery refuses and the reversal
    refuses. The fence is exactly as it was."""
    itinerary_id, hold_id, total = _quote(client)
    _earlier_attempt_reversed(rail, itinerary_id)
    _visa_ready(rail, hold_id, total)
    real_execute = rail.provider.execute
    planted: dict = {}

    async def fenced_while_paying(purchase):
        paid = await real_execute(purchase)
        assert await store.create("bookings", _fence_for(itinerary_id, attempt=1, token="tok-earlier-release"))
        planted["row"] = await store.read("bookings", _key(itinerary_id), USER)
        return paid

    monkeypatch.setattr(rail.provider, "execute", fenced_while_paying)
    _agree()
    telemetry._recent.clear()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "booking_fenced")
    business_ref = _key(itinerary_id)
    record = asyncio.run(ledger.read(business_ref, USER))
    assert (record["attempt"], record["state"], record["exposure"]) == (2, "authorized", "HELD")
    assert (record["finalization"]["attempt"], record["finalization"]["state"]) == (2, "uncertain")
    sent = rail.sent()
    assert asyncio.run(booking.recover_booking(itinerary_id))["reason"] == "booking_fenced"
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and _sales() == []
    assert _row(itinerary_id) == planted["row"] and fence.provenance(_row(itinerary_id))["attempt"] == 1


# --------------------------------------------------------------------------------
# Nothing deletes a fenced key, and nothing lets it expire
# --------------------------------------------------------------------------------

def test_no_void_deletes_a_fence_or_a_booking_that_replaced_one_whichever_rail_paid(clean_store):
    """The consent guardrail's void reads the booking at the trip's key and, on the simulated rail,
    deleted what it found unless it named another booking — a fence names none. Now a fence is no
    booking to delete and stays; a booking carrying fence lineage holds its key for good and stays,
    simulated, paid or neither; and an ordinary simulated booking is deleted as before."""
    store.set_current_user(USER)
    planted = _plant("itn-fenced")
    asyncio.run(planner._void_booking("itn-fenced", "TC-ANY"))
    assert _row("itn-fenced") == planted
    for paid in ({"provider": "simulated", "simulated": True, "status": "authorized"},
                 {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}, None):
        asyncio.run(store.delete("bookings", _key("itn-heir"), USER))
        heir = {"id": _key("itn-heir"), "userId": USER, "itineraryId": "itn-heir", "bookingReference": "TC-HEIR",
                fence.LINEAGE: [fence.provenance(planted)]}
        if paid:
            heir["payment"] = paid
        assert asyncio.run(store.create("bookings", heir))
        assert asyncio.run(planner._void_booking("itn-heir", "TC-HEIR")) == (
            "the booking holds a fenced key, so it is not deleted")
        assert _row("itn-heir")["bookingReference"] == "TC-HEIR"
    assert asyncio.run(store.create("bookings", {"id": _key("itn-plain"), "userId": USER, "itineraryId": "itn-plain",
                                                 "bookingReference": "TC-PLAIN", "payment": {"simulated": True}}))
    asyncio.run(planner._void_booking("itn-plain", "TC-PLAIN"))
    assert _row("itn-plain") is None


def test_a_void_never_deletes_a_fence_that_took_the_bookings_place_after_its_read(clean_store, monkeypatch):
    """Between the void's read of an ordinary booking and its delete, the booking goes and the key
    is fenced. The delete is conditional on the version read, so the fence is not removed on that
    older read; the void says nothing was deleted."""
    store.set_current_user(USER)
    key = _key("itn-race")
    assert asyncio.run(store.create("bookings", {"id": key, "userId": USER, "itineraryId": "itn-race",
                                                 "bookingReference": "TC-RACE", "payment": {"simulated": True}}))
    real_read = store.read
    swapped: dict = {}

    async def fenced_after_the_read(container, item_id, user_id=None):
        row = await real_read(container, item_id, user_id)
        if container == "bookings" and item_id == key and not swapped:
            await store.delete("bookings", key, USER)
            swapped["created"] = await store.create("bookings", _fence_for("itn-race"))
        return row

    monkeypatch.setattr(store, "read", fenced_after_the_read)
    problem = asyncio.run(planner._void_booking("itn-race", "TC-RACE"))
    monkeypatch.setattr(store, "read", real_read)
    assert swapped == {"created": True}
    assert problem == "the booking changed while it was being reversed, so nothing was deleted"
    assert fence.is_fence(_row("itn-race"))


def test_a_fence_never_expires_so_its_key_never_reopens(clean_store, monkeypatch):
    """A fence carries ``ttl`` -1, which never expires whatever the container's default. Ten
    years on it is still there and the key still refuses a create. The contrast is why: a fence
    that could expire would let the delayed create it stopped land after all."""
    store.set_current_user(USER)
    planted = _plant("itn-old")
    mortal = {**_fence_for("itn-mortal"), "ttl": 1}
    assert asyncio.run(store.create("bookings", mortal))
    later = time.time() + 10 * 365 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert _row("itn-old") == planted
    assert asyncio.run(store.create("bookings", {"id": _key("itn-old"), "userId": USER, "bookingReference": "TC-LATE"})) is False
    assert _row("itn-mortal") is None
    assert asyncio.run(store.create("bookings", {"id": _key("itn-mortal"), "userId": USER, "bookingReference": "TC-LATE"}))


# --------------------------------------------------------------------------------
# A key that cannot be read is never taken as "no fence, no booking"
# --------------------------------------------------------------------------------

def test_a_key_unreadable_before_paying_is_left_to_the_insert_which_refuses_the_fence(client, rail, monkeypatch):
    """The check before paying is best effort: a key it cannot read is not called fenced, and the
    payment goes ahead — the insert then meets the fence and refuses, as the backstop does."""
    itinerary_id, hold_id, total = _quote(client)
    _visa_ready(rail, hold_id, total)
    _plant(itinerary_id, token="tok-earlier-release")
    real_read = store.read
    failed: dict = {}

    async def first_key_read_fails(container, item_id, user_id=None):
        if container == "bookings" and not failed:
            failed["once"] = True
            raise RuntimeError("offline injected store outage")
        return await real_read(container, item_id, user_id)

    monkeypatch.setattr(store, "read", first_key_read_fails)
    _agree()
    result = _confirm(itinerary_id, hold_id)
    _refused(result, "booking_fenced")
    assert failed == {"once": True} and _sales() == []


def test_an_insert_whose_key_cannot_be_read_is_unrecorded_not_fenced_absent_or_booked(clean_store, monkeypatch):
    """When the store refuses the create and every read of the key fails, what is there is not
    known: ``unrecorded``, never ``fenced``, ``absent`` or ``exists``."""
    store.set_current_user(USER)

    async def refused(container, doc):
        return False

    async def unreadable(container, item_id, user_id=None):
        raise RuntimeError("offline injected store outage")

    monkeypatch.setattr(store, "create", refused)
    monkeypatch.setattr(store, "read", unreadable)
    row = {"id": _key("itn-dark"), "userId": USER, "confirmationId": "cnf-dark"}
    assert asyncio.run(booking._insert_booking(row)) == ("unrecorded", None)


# --------------------------------------------------------------------------------
# The inventory: every reader and deleter of bookings tells a fence from a booking
# --------------------------------------------------------------------------------

#: Each function in this application that reads, writes or deletes the bookings container by name.
#: A new one fails the test below until it has been made to tell a fence from a booking.
_REVIEWED = {
    "outcome.py": {"durable_booking"},
    "planner.py": {"_void_booking"},
    "tools/itinerary.py": {"_refuse_if_booked"},
    "tools/booking.py": {"_insert_booking", "_booking_key_fenced", "_resume_committed_booking", "recover_booking",
                         "get_booking"},
}


def _booking_store_calls() -> dict[str, dict[str, str]]:
    """{module: {function: source}} for each innermost function calling ``store.<op>("bookings", ...)``."""
    found: dict[str, dict[str, str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        stack: list[ast.AST] = []

        class Visit(ast.NodeVisitor):
            def _function(self, node):
                stack.append(node)
                self.generic_visit(node)
                stack.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = _function

            def visit_Call(self, node):
                target = node.func
                if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                        and target.value.id == "store" and node.args and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == "bookings" and stack):
                    fn = stack[-1]
                    found.setdefault(path.relative_to(SOURCE).as_posix(), {})[fn.name] = ast.get_source_segment(text, fn)
                self.generic_visit(node)

        Visit().visit(ast.parse(text))
    return found


def test_every_function_that_reads_or_deletes_bookings_tells_a_fence_from_a_booking():
    """The bookings container is read, written or deleted by name in exactly the reviewed functions,
    and each of them consults the fence module. (The payment provider reads it through
    ``BUSINESS_RECORDS``; its fence handling is tested in test_payments.py.)"""
    found = _booking_store_calls()
    assert {module: set(functions) for module, functions in found.items()} == _REVIEWED
    unaware = [f"{module}:{name}" for module, functions in found.items() for name, source in functions.items()
               if "fence." not in source]
    assert unaware == []


def _reaches_the_producer(text: str) -> bool:
    """Whether a module imports the producer, or names it in any string but a docstring."""
    tree = ast.parse(text)
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(alias.name for alias in node.names)]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            names = [node.value] if "fence_producer" in node.value else []
        else:
            continue
        if any(name.split(".")[-1] == "fence_producer" or "fence_producer" in name for name in names):
            return True
    return False


def test_no_application_path_reaches_the_producer_or_opens_the_release_gate():
    """The producer is built, offline only, and reachable from nowhere in the application: only it
    and the fence module build a fence document, no module imports or names it outside a docstring,
    nothing writes fence lineage, and no release proof kind is accepted."""
    assert provider.RELEASE_PROOFS == frozenset() and fence_producer.OFFLINE_ONLY is True
    texts = {path.relative_to(SOURCE).as_posix(): path.read_text(encoding="utf-8") for path in SOURCE.rglob("*.py")}
    assert sorted(name for name, text in texts.items() if "fence_document(" in text) == [
        "payments/fence.py", "payments/fence_producer.py"]
    assert [name for name, text in texts.items()
            if name != "payments/fence_producer.py" and _reaches_the_producer(text)] == []
    assert [name for name, text in texts.items() if "fence.LINEAGE" in text] == []


def test_a_row_rewritten_never_to_expire_keeps_no_earlier_deadline(clean_store, monkeypatch):
    """Cosmos DB reads an item's ttl afresh on every write, and the in-memory store now does too. A row
    first written to expire and then rewritten with ttl -1 — as a replacement of a fence would have to
    be — no longer expires on the old deadline."""
    store.set_current_user(USER)
    key = _key("itn-ttl")
    asyncio.run(store.upsert("bookings", {"id": key, "userId": USER, "ttl": 1}))
    asyncio.run(store.upsert("bookings", {"id": key, "userId": USER, "ttl": fence.NEVER_EXPIRES}))
    later = time.time() + 10 * 365 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert _row("itn-ttl") is not None


def test_a_fence_the_producer_made_stops_the_real_writer_the_recovery_and_the_void(client, rail, monkeypatch):
    """The offline producer, run on a payment the real booking left held with its booking unwritten:
    it takes over exactly the writer's uncertain claim and fences the key. Then the booking's own
    insert reports "fenced", the recovery refuses, the consent guardrail's void leaves the fence, the
    lookup shows no booking, and the reversal stays refused — nothing sent beyond the authorization."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    business_ref = _key(itinerary_id)
    rail.bind(user=USER, session=SESSION)
    writer = asyncio.run(ledger.read(business_ref, USER))["finalization"]
    assert writer["state"] == "uncertain"
    sent = rail.sent()
    telemetry._recent.clear()
    made = asyncio.run(fence_producer.start(rail.provider, business_ref, attempt=1, take_over=writer["token"]))
    assert made["stage"] == "proven"
    row = _row(itinerary_id)
    assert fence.provenance(row)["token"] == made["token"] and row["ttl"] == fence.NEVER_EXPIRES
    late = {**asyncio.run(ledger.read(business_ref, USER))["recovery"],
            "payment": {"provider": "visa_sandbox", "simulated": False, "status": "authorized"}}
    assert asyncio.run(booking._insert_booking(late)) == ("fenced", None)
    assert asyncio.run(booking.recover_booking(itinerary_id)) == {
        "recovered": False, "state": "refused", "reason": "booking_fenced"}
    asyncio.run(planner._void_booking(itinerary_id, "TC-ANY"))
    assert _row(itinerary_id) == row
    _look()
    assert asyncio.run(booking.get_booking())["count"] == 0
    assert asyncio.run(rail.provider.reverse(business_ref)) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and _sales() == []


def test_ordinary_booking_recovery_and_reversal_never_produce_a_fence(client, rail, monkeypatch):
    """Nothing in the application reaches the producer: a booking whose insert failed, its
    recovery, and the reversal's refusal leave no fence at the key and no producer stage on the
    payment record."""
    itinerary_id, hold_id, result = _unrecorded(client, rail, monkeypatch)
    _refused(result, "booking_record_unknown")
    rail.bind(user=USER, session=SESSION)
    assert asyncio.run(booking.recover_booking(itinerary_id))["state"] == "committed"
    business_ref = _key(itinerary_id)
    assert asyncio.run(rail.provider.reverse(business_ref))["reason"] == "order_recorded"
    rows = asyncio.run(store.query("bookings", USER, limit=50))
    assert rows and [fence.is_fence(r) for r in rows] == [False] * len(rows)
    assert "fence" not in asyncio.run(ledger.read(business_ref, USER))["finalization"]
