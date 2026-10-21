"""What may leave the process, and what may not.

Guardrail records carry two audiences in one object. The ``detail`` an operator needs
in a trace — ``"ValueError: unhashable type at /app/src/travel_concierge/..."`` — is
the same field a traveller would be shown in the browser, and the two requirements are
opposites: the operator wants the exception verbatim, and the traveller must never see
it.

The sanitiser for this existed and covered one of the two ways out. ``/api/chat/stream``
projected each record through an allow-list and replaced ``detail`` with a written
description; ``TurnResult.guardrails`` — the same records, returned by ``/api/chat``
and by the stream's own ``done`` frame — copied ``detail`` straight off the record.
A tool raising an unexpected exception put its type and message into the HTTP response
body. These tests pin both paths to the same rule.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, policy, telemetry

PLAN = "Plan a week in Barcelona from Lisbon in April for two, budget 4500"


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


# --------------------------------------------------------------------------------
# The sanitiser itself
# --------------------------------------------------------------------------------

def test_every_guardrail_the_code_can_emit_has_a_traveller_facing_description():
    """A guardrail with no written description is a guardrail nobody explained.

    Enumerated from the source rather than from the table, so adding a
    ``guardrail_event`` call without adding a line to ``_GUARDRAIL_TEXT`` fails here
    rather than shipping "A safety check fired." to a customer demo.
    """
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src" / "travel_concierge"
    emitted: set[str] = set()
    for path in src.rglob("*.py"):
        if path.name == "policy.py":
            continue
        for match in re.finditer(
            r"guardrail_event\(\s*[\"']([a-z_]+)[\"']", path.read_text(encoding="utf-8")
        ):
            emitted.add(match.group(1))

    assert emitted, "found no guardrail_event call sites — the pattern has drifted"
    undescribed = sorted(n for n in emitted if n not in policy._GUARDRAIL_TEXT)
    assert undescribed == [], f"guardrails with no traveller-facing text: {undescribed}"


def test_an_unknown_guardrail_gets_a_bland_answer_not_the_raw_detail():
    assert policy.describe_guardrail("something_new") == "A safety check fired."


def test_public_guardrails_replaces_the_operator_detail():
    records = [
        {
            "name": "tool_exception",
            "action": "contained",
            "detail": "KeyError: 'offer_id' at /app/src/travel_concierge/tools/flights.py:88",
        }
    ]
    out = policy.public_guardrails(records)
    assert out == [
        {
            "name": "tool_exception",
            "action": "contained",
            "detail": "A tool failed unexpectedly and was contained.",
        }
    ]


def test_public_guardrails_keeps_name_and_action_because_those_are_the_signal():
    """The description is for the traveller; the name is what an evaluation counts.

    Sanitising the name too would make the policy-behaviour evaluation blind, which is
    the opposite of the point.
    """
    out = policy.public_guardrails(
        [{"name": "confirmation_required", "action": "blocked", "detail": "internal"}]
    )
    assert out[0]["name"] == "confirmation_required"
    assert out[0]["action"] == "blocked"


# --------------------------------------------------------------------------------
# Both paths out of the process
# --------------------------------------------------------------------------------

def test_a_tool_exception_does_not_reach_the_http_response(client, monkeypatch):
    """The regression, taken at the boundary a browser actually reads.

    A tool is made to raise with an unmistakable message. If any part of it appears
    anywhere in the response body, something is copying operator detail outward —
    which is precisely what ``TurnResult.guardrails`` used to do.
    """
    from travel_concierge import inventory

    secret = "SECRET-PATH-/app/internal/creds.json"

    def boom(*args, **kwargs):
        raise RuntimeError(secret)

    # Patched on ``inventory``, one level *below* the tool, so the failure surfaces
    # inside ``@travel_tool``'s wrapper and takes the ``tool_exception`` containment
    # path — the one a genuine bug in a tool would take. Replacing the tool itself
    # would bypass the wrapper and test a different code path than the one at issue.
    monkeypatch.setattr(inventory, "search_flights", boom)

    res = client.post("/api/chat", json={"message": PLAN, "session_id": "s-hygiene"})
    assert res.status_code == 200

    body = res.text
    assert secret not in body
    assert "RuntimeError" not in body

    # Non-vacuous in the other direction: the failure has to have actually happened,
    # or this test is asserting that an absent string is absent.
    data = res.json()
    assert any(g["name"] == "tool_exception" for g in data["guardrails"]), (
        f"the injected failure never fired; guardrails={data['guardrails']}"
    )
    assert any(t["status"] != "ok" for t in data["tool_calls"])


def test_the_confirmation_guardrail_is_described_in_the_turn_result(client):
    """Non-vacuous: a guardrail that fires normally still arrives, described.

    Without this the test above would pass just as well if ``guardrails`` were always
    empty, which would be a different bug with the same green tick.
    """
    client.post("/api/chat", json={"message": PLAN, "session_id": "s-gate"})
    res = client.post("/api/chat", json={"message": "book it", "session_id": "s-gate"})
    guardrails = res.json()["guardrails"]

    names = [g["name"] for g in guardrails]
    assert "confirmation_required" in names
    held = next(g for g in guardrails if g["name"] == "confirmation_required")
    assert held["detail"] == "Held for your confirmation before anything is booked."


def test_the_stream_projection_uses_the_same_sanitiser():
    """``_public_event`` and ``public_guardrails`` must not drift apart."""
    from travel_concierge.api import _public_event

    record = {
        "kind": "guardrail",
        "name": "turn_exception",
        "action": "contained",
        "detail": "ZeroDivisionError: division by zero",
        "ts": "2026-09-26T10:00:00Z",
        "turn_id": "t1",
    }
    out = _public_event(record)
    assert out["detail"] == policy.describe_guardrail("turn_exception")
    assert "ZeroDivisionError" not in repr(out)


# --------------------------------------------------------------------------------
# The other thing a failed tool says out loud
# --------------------------------------------------------------------------------

def test_a_failed_tool_reports_its_written_message_not_its_error_code(client):
    """``summary`` is a sentence for a person; ``error_code`` is a token for a machine.

    ``_tool_summary`` was written to prefer ``message`` and fall back to the code, but
    nothing ever put ``message`` on the telemetry record, so the fallback was the only
    path. The UI rendered the code twice — once in the status pill, once as the result
    text — which reads as a bug in the UI rather than a missing field on the server.
    """
    client.post("/api/chat", json={"message": PLAN, "session_id": "s-summary"})
    client.post("/api/chat", json={"message": "book it", "session_id": "s-summary"})
    client.post("/api/chat", json={"message": "confirm", "session_id": "s-summary"})

    # A second confirmation on an itinerary that is already booked: a refusal with an
    # authored message, taken through the real path rather than constructed.
    res = client.post("/api/chat", json={"message": "confirm", "session_id": "s-summary"})
    calls = [t for t in res.json()["tool_calls"] if t["status"] == "error"]
    assert calls, f"expected a refused tool call; got {res.json()['tool_calls']}"

    call = calls[0]
    assert call["error_code"] == "already_booked"
    assert call["summary"] == "This itinerary has already been booked."
    assert call["summary"] != call["error_code"]


def test_an_unexpected_exception_summarises_without_naming_the_exception(client, monkeypatch):
    """The containment path gets a message too — but not the one in the traceback."""
    from travel_concierge import inventory

    def boom(*args, **kwargs):
        raise RuntimeError("SECRET-PATH-/app/internal/creds.json")

    monkeypatch.setattr(inventory, "search_flights", boom)

    res = client.post("/api/chat", json={"message": PLAN, "session_id": "s-summary-exc"})
    failed = [t for t in res.json()["tool_calls"] if t["status"] == "error"]
    assert failed, "the injected failure never fired"

    summary = failed[0]["summary"]
    assert summary == "search_flights failed unexpectedly."
    assert "RuntimeError" not in summary
    assert "SECRET-PATH" not in summary


def test_the_tool_message_stays_off_the_streamed_activity_feed():
    """Allow-list, not deny-list. A field added to a record is invisible by default.

    ``message`` is safe to show, and the turn result does show it — but it arrives at
    the stream by a different route, and the reason the stream is safe is that it names
    what it permits rather than what it forbids.
    """
    from travel_concierge.api import PUBLIC_EVENT_FIELDS, _public_event

    assert "message" not in PUBLIC_EVENT_FIELDS
    out = _public_event(
        {"kind": "tool", "name": "search_flights", "status": "error",
         "message": "search_flights failed unexpectedly.", "ts": "t", "turn_id": "t1"}
    )
    assert "message" not in out


def test_the_operator_still_gets_the_verbatim_detail_in_telemetry():
    """The whole point of sanitising one path is that the other one keeps the truth.

    If this ever fails, the fix above has been applied one layer too low and the trace
    has lost the only copy of what actually went wrong.
    """
    telemetry.bind_session("s-operator", "u-operator", "t-operator")
    telemetry.guardrail_event(
        "tool_exception", action="contained", detail="ValueError: bad offer id"
    )
    records = telemetry.turn_events("t-operator", kinds=("guardrail",))
    assert records, "guardrail_event did not record anything"
    assert records[-1]["detail"] == "ValueError: bad offer id"
