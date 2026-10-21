"""The HTTP contract.

Three things these tests care about, in order:

1. **The security properties hold at the boundary.** The traveller id cannot be set
   from the body; one session cannot see another traveller's trip; the activity feed
   cannot emit a field nobody allow-listed. These are the tests that would fail if
   someone "simplified" ``_user_of`` into reading the request body.
2. **The stream and the plain endpoint agree.** The UI uses one and every script uses
   the other; a divergence between them is a bug that only shows up in a demo.
3. **The response shape the UI is written against does not move.** Renaming
   ``pending_confirmation`` is a five-second edit here and a blank confirmation dialog
   there.

Everything runs offline against the in-memory store, so the assertions are about this
code and not about a model's mood.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from travel_concierge import api, telemetry
from travel_concierge.agent import CLIENT_USER_HEADER


@pytest.fixture
def client(clean_store):
    with TestClient(api.create_app()) as c:
        yield c


def _sse(raw: str) -> list[tuple[str, dict]]:
    """Parse an SSE body into (event, data) pairs."""
    out: list[tuple[str, dict]] = []
    for block in raw.strip().split("\n\n"):
        event, data = "", ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        if event:
            out.append((event, json.loads(data) if data else {}))
    return out


# --------------------------------------------------------------------------------
# Health and configuration
# --------------------------------------------------------------------------------

def test_health_reports_mode_and_never_a_secret(client):
    body = client.get("/api/health").json()

    assert body["status"] == "ok"
    assert body["mode"] == "offline"
    assert body["solution"] == "travel"
    assert body["store"]["backend"] == "memory"

    # ``redacted()`` is the only thing between this endpoint and an ingestion key.
    flat = json.dumps(body).lower()
    for forbidden in ("instrumentationkey=", "accountkey=", "sharedaccesskey"):
        assert forbidden not in flat


def test_health_separates_what_was_configured_from_what_was_observed(client):
    """Two blocks, and this offline instance is the case that shows why.

    ``config.toolbox_active`` is false because an offline process will not try. That is
    a statement about a decision. ``composition.toolbox`` is ``not_built`` because this
    process has constructed no agent at all — a different fact, and the one a reviewer
    looking at a container that is serving but answering badly actually needs.

    Collapsing them was the defect: the endpoint published the settings predicate under
    wording that read as an outcome, so a toolbox that timed out on startup and one that
    was working produced identical health documents.
    """
    body = client.get("/api/health").json()

    assert body["config"]["toolbox_active"] is False
    assert body["config"]["memory_active"] is False
    assert body["composition"] == {
        "toolbox": "not_built",
        "toolbox_tools": [],
        "skills": "not_built",
        "memory": "not_built",
    }


def test_config_endpoint_is_honest_about_the_model_it_is_not_using(client):
    body = client.get("/api/config").json()

    assert body["simulated"] is True
    assert body["mode"] == "offline"
    # In offline mode naming a Foundry deployment would be a lie: no model ran.
    assert body["model"] == "rule-based planner"
    assert "no payment is taken" in body["disclaimer"]
    assert len(body["suggestions"]) >= 3


# --------------------------------------------------------------------------------
# The turn
# --------------------------------------------------------------------------------

def test_chat_returns_the_turn_contract(client):
    body = client.post(
        "/api/chat",
        json={"message": "Somewhere warm in March with good food, around $3,000 for two"},
    ).json()

    assert body["reply"].strip()
    assert body["session_id"] and body["turn_id"]
    assert body["mode"] == "offline"
    assert body["simulated"] is True
    assert body["error"] == ""
    assert body["tool_calls"], "a discovery turn must call at least one tool"
    assert set(body["metrics"]) >= {
        "duration_ms", "prompt_tokens", "completion_tokens",
        "total_tokens", "cost_usd_estimated", "tool_call_count",
    }
    assert body["metrics"]["tool_call_count"] == len(body["tool_calls"])


def test_a_session_id_is_minted_when_the_client_does_not_send_one(client):
    first = client.post("/api/chat", json={"message": "hello"}).json()
    second = client.post("/api/chat", json={"message": "hello"}).json()

    assert first["session_id"]
    assert first["session_id"] != second["session_id"]


def test_the_session_id_the_client_sends_is_the_one_it_gets_back(client):
    body = client.post(
        "/api/chat", json={"message": "hello", "session_id": "sess-fixed-1"},
    ).json()
    assert body["session_id"] == "sess-fixed-1"


def test_an_empty_message_is_rejected_before_it_reaches_the_agent(client):
    assert client.post("/api/chat", json={"message": ""}).status_code == 422
    assert client.post("/api/chat", json={"message": "x" * 5000}).status_code == 422


def test_a_turn_that_blows_up_still_returns_a_reply(client, monkeypatch):
    """The concierge contains its own failures; the API must not convert that into a 500.

    A traveller mid-booking who gets a JSON error page has lost the thread. A
    traveller who gets "something went wrong, here is the trace id" has not.
    """
    async def explode(self, text):
        raise RuntimeError("catalogue on fire")

    monkeypatch.setattr(
        "travel_concierge.planner.Concierge._offline_turn", explode, raising=True,
    )
    response = client.post("/api/chat", json={"message": "plan a trip"})

    assert response.status_code == 200
    body = response.json()
    assert body["error"] == "RuntimeError"
    assert "catalogue on fire" not in body["reply"]
    assert body["turn_id"]


# --------------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------------

def _user_of_turn(turn_id: str) -> str:
    """Which traveller a turn actually ran as.

    Read from the telemetry record rather than from ``store.current_user()``: the
    current user is a ``ContextVar``, which is request-scoped on purpose, so the test
    thread would only ever see the default. The record is what the trace, the audit
    trail and the KPI report all see, which makes it the honest observation point.
    """
    records = telemetry.turn_events(turn_id)
    assert records, f"no telemetry for turn {turn_id}"
    users = {r.get("user_id") for r in records}
    assert len(users) == 1, f"a turn ran as more than one traveller: {users}"
    return users.pop()


def test_user_id_in_the_body_is_ignored(client):
    """The body is attacker-controlled. Sending a user id there must change nothing."""
    response = client.post(
        "/api/chat",
        json={"message": "hello", "session_id": "s1", "user_id": "traveller-b"},
        headers={CLIENT_USER_HEADER: "traveller-a"},
    )
    assert response.status_code == 200
    assert _user_of_turn(response.json()["turn_id"]) == "traveller-a"


def test_a_body_only_user_id_does_not_escalate_past_the_demo_default(client):
    """No header at all. The body must not be able to name a traveller either."""
    response = client.post(
        "/api/chat", json={"message": "hello", "user_id": "traveller-b"},
    )
    from travel_concierge.config import settings

    assert _user_of_turn(response.json()["turn_id"]) == settings().demo_user_id


def test_the_header_identity_partitions_the_store(client):
    """Same session id, two travellers. Only the one who planned the trip sees it.

    The session id is deliberately the same on both reads: it is the traveller header
    and nothing else that is being tested here, so anything that could partition them
    *instead* of the identity has to be held constant.
    """
    client.post(
        "/api/chat",
        json={
            "message": "Plan a week in Barcelona from Lisbon in April for two, budget $4,500",
            "session_id": "s-a",
        },
        headers={CLIENT_USER_HEADER: "traveller-a"},
    )
    mine = client.get(
        "/api/session/s-a", headers={CLIENT_USER_HEADER: "traveller-a"},
    ).json()
    theirs = client.get(
        "/api/session/s-a", headers={CLIENT_USER_HEADER: "traveller-b"},
    ).json()

    assert mine["itinerary"] is not None
    assert theirs["itinerary"] is None, "a second traveller must not see the first's trip"


@pytest.mark.parametrize(
    ("status", "reference"),
    [("booked", "AC-SAVED1"), ("booked", None), ("draft", None)],
)
def test_reconnect_preserves_booking_reference_for_own_session(client, status, reference):
    from travel_concierge import store

    async def seed():
        store.set_current_user("saved-traveller")
        doc = {
            "id": "saved-itinerary",
            "userId": "saved-traveller",
            "sessionId": "saved-tab",
            "status": status,
            "destination_id": "EDI",
            "destination_city": "Edinburgh",
            "start_date": "2027-05-10",
            "end_date": "2027-05-14",
            "travellers": 1,
            "flights": [],
            "hotels": [],
            "activities": [],
        }
        if reference:
            doc["bookingReference"] = reference
        await store.upsert("itineraries", doc)

    client.portal.call(seed)
    head = {CLIENT_USER_HEADER: "saved-traveller"}
    response = client.get("/api/session/saved-tab", headers=head)
    assert response.status_code == 200
    trip = response.json()["itinerary"]
    assert trip["status"] == status
    assert trip.get("booking_reference") == reference
    assert client.get("/api/session/another-tab", headers=head).json()["itinerary"] is None
    assert client.get(
        "/api/session/saved-tab", headers={CLIENT_USER_HEADER: "another-traveller"},
    ).json()["itinerary"] is None


def test_two_sessions_for_one_traveller_plan_different_trips(client):
    """Two browser tabs. The regression for a trip that belonged to whoever asked last.

    Itineraries have carried a ``sessionId`` since they were first written, but every
    read ignored it and took the traveller's most recently touched trip instead. So
    ``GET /api/session/{id}`` returned the same itinerary whichever id was in the path,
    and a second tab's message edited the first tab's trip. In the default demo
    configuration — where an absent header falls back to one shared traveller id —
    that is every visitor on one itinerary.
    """
    head = {CLIENT_USER_HEADER: "two-tabs"}
    a = client.post("/api/chat", headers=head, json={
        "message": "Plan a week in Barcelona from Lisbon in April for two",
        "session_id": "tab-a",
    }).json()
    b = client.post("/api/chat", headers=head, json={
        "message": "Plan 5 days in Kyoto from Lisbon in November",
        "session_id": "tab-b",
    }).json()

    assert a["itinerary"]["destination"] == "Barcelona"
    assert b["itinerary"]["destination"] == "Kyoto"
    assert a["itinerary"]["itinerary_id"] != b["itinerary"]["itinerary_id"]

    # And on reconnect, each tab is handed back its own trip rather than the newer one.
    seen_a = client.get("/api/session/tab-a", headers=head).json()["itinerary"]
    seen_b = client.get("/api/session/tab-b", headers=head).json()["itinerary"]

    assert seen_a["itinerary_id"] == a["itinerary"]["itinerary_id"]
    assert seen_b["itinerary_id"] == b["itinerary"]["itinerary_id"]


def test_a_session_with_no_trip_reports_none_rather_than_someone_elses(client):
    """The failure this replaced was not an error — it was a confident wrong answer."""
    head = {CLIENT_USER_HEADER: "two-tabs"}
    client.post("/api/chat", headers=head, json={
        "message": "Plan a week in Barcelona from Lisbon in April for two",
        "session_id": "has-a-trip",
    })

    assert client.get("/api/session/never-used", headers=head).json()["itinerary"] is None


def test_absent_headers_fall_back_to_the_configured_demo_traveller(client):
    body = client.post("/api/chat", json={"message": "hello"}).json()

    from travel_concierge.config import settings

    assert _user_of_turn(body["turn_id"]) == settings().demo_user_id


def test_the_platform_header_is_accepted_when_the_client_header_is_absent(client):
    """``x-agent-user-id`` is what the Foundry gateway supplies. Both paths must work."""
    from travel_concierge.agent import PLATFORM_USER_HEADER

    body = client.post(
        "/api/chat", json={"message": "hello"},
        headers={PLATFORM_USER_HEADER: "traveller-platform"},
    ).json()
    assert _user_of_turn(body["turn_id"]) == "traveller-platform"


# --------------------------------------------------------------------------------
# Streaming
# --------------------------------------------------------------------------------

def test_stream_narrates_the_turn_then_delivers_the_same_object(client):
    with client.stream(
        "POST", "/api/chat/stream",
        json={"message": "Plan a week in Barcelona from Lisbon in April for two, budget $4,500"},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = _sse(response.read().decode())

    kinds = [k for k, _ in frames]
    assert kinds[0] == "accepted"
    assert kinds[-1] == "done"
    assert "activity" in kinds, "a multi-tool turn must narrate something"

    accepted = frames[0][1]
    done = frames[-1][1]
    assert done["turn_id"] == accepted["turn_id"]
    assert done["session_id"] == accepted["session_id"]
    # The stream's terminal frame is the /api/chat contract, unchanged.
    assert set(done) >= {"reply", "tool_calls", "itinerary", "metrics", "guardrails"}


def test_the_turn_id_is_known_before_the_turn_runs(client):
    """The whole reason ``turn()`` accepts a caller-supplied id.

    If ``accepted`` carried a different id from ``done``, the UI's trace panel would
    be subscribing to a turn that never existed.
    """
    with client.stream("POST", "/api/chat/stream", json={"message": "hello"}) as response:
        frames = _sse(response.read().decode())

    turn_id = frames[0][1]["turn_id"]
    for _, payload in frames:
        assert payload.get("turn_id", turn_id) == turn_id


def test_activity_frames_carry_only_allow_listed_fields(client):
    with client.stream(
        "POST", "/api/chat/stream",
        json={"message": "Plan a week in Barcelona from Lisbon in April for two, budget $4,500"},
    ) as response:
        frames = _sse(response.read().decode())

    permitted = api.PUBLIC_EVENT_FIELDS | {"ts", "turn_id", "arguments", "detail"}
    activity = [p for k, p in frames if k == "activity"]
    assert activity
    for payload in activity:
        assert set(payload) <= permitted, f"unexpected field: {set(payload) - permitted}"
        # Nothing that identifies the traveller travels to the browser in the feed.
        assert "user_id" not in payload
        assert "session_id" not in payload


def test_a_guardrail_frame_shows_a_traveller_sentence_not_an_exception(client):
    telemetry.bind_session("s-g", "traveller-a", "t-g")
    telemetry.guardrail_event(
        "tool_exception", action="contained",
        detail="KeyError: 'offer_id' at C:/Users/someone/secret/path.py:41",
    )
    payload = api._public_event(telemetry.turn_events("t-g")[0])

    assert payload["detail"] == "A tool failed unexpectedly and was contained."
    assert "KeyError" not in json.dumps(payload)


# --------------------------------------------------------------------------------
# Session state and traces
# --------------------------------------------------------------------------------

def test_session_state_returns_the_stored_itinerary_not_the_models_account_of_it(client):
    chat = client.post(
        "/api/chat",
        json={
            "message": "Plan a week in Barcelona from Lisbon in April for two, budget $4,500",
            "session_id": "s-state",
        },
    ).json()
    state = client.get("/api/session/s-state").json()

    assert state["itinerary"] == chat["itinerary"]
    assert state["activity"]


def test_resetting_a_session_does_not_delete_the_trip(client):
    """"Start over" means the conversation, not the traveller's booked plans."""
    client.post(
        "/api/chat",
        json={
            "message": "Plan a week in Barcelona from Lisbon in April for two, budget $4,500",
            "session_id": "s-reset",
        },
    )
    assert client.delete("/api/session/s-reset").json()["reset"] is True
    assert client.get("/api/session/s-reset").json()["itinerary"] is not None


def test_trace_endpoint_returns_this_turns_events(client):
    turn_id = client.post("/api/chat", json={"message": "hello"}).json()["turn_id"]
    trace = client.get(f"/api/turn/{turn_id}/trace").json()

    assert trace["turn_id"] == turn_id
    assert trace["events"]
    assert all(e["turn_id"] == turn_id for e in trace["events"])


def test_an_unknown_turn_explains_where_the_trace_went(client):
    response = client.get("/api/turn/does-not-exist/trace")

    assert response.status_code == 404
    assert "Application Insights" in response.json()["detail"]


# --------------------------------------------------------------------------------
# Measurement
# --------------------------------------------------------------------------------

def test_kpi_endpoint_reads_the_same_log_the_reports_do(client):
    client.post("/api/chat", json={"message": "hello", "session_id": "s-kpi"})
    body = client.get("/api/kpi").json()

    assert body["provenance"]["sessions"] >= 1
    assert body["business_kpis"]["simulated"] is True
    assert body["roi"]["simulated"] is True

    markdown = client.get("/api/kpi/markdown").json()["markdown"]
    assert "simulated" in markdown.lower()


# --------------------------------------------------------------------------------
# Concurrency
# --------------------------------------------------------------------------------

async def test_two_turns_in_one_session_are_serialised():
    """Overlapping turns would interleave the two-step booking gate.

    Asserted on the lock itself rather than on a race, because a test that tries to
    observe a race is a test that passes on a fast machine and fails in CI.
    """
    import asyncio

    locks = api._SessionLocks()
    order: list[str] = []

    async def hold(tag: str) -> None:
        async with locks("same-session"):
            order.append(f"{tag}-in")
            await asyncio.sleep(0.01)
            order.append(f"{tag}-out")

    await asyncio.gather(hold("a"), hold("b"))

    assert order in (
        ["a-in", "a-out", "b-in", "b-out"],
        ["b-in", "b-out", "a-in", "a-out"],
    )


async def test_session_locks_do_not_accumulate():
    """Session ids come from the client; a lock per id that is never freed is a leak."""
    import asyncio

    locks = api._SessionLocks()
    for i in range(50):
        async with locks(f"s-{i}"):
            await asyncio.sleep(0)

    assert locks._locks == {}
    assert locks._waiters == {}
# --------------------------------------------------------------------------------
# What the body is encoded in
# --------------------------------------------------------------------------------
#
# These exist because of a reported "HTTP 400 on non-ASCII bodies" that turned out not to
# be about non-ASCII at all. An application that genuinely mishandled accents and one
# whose caller was encoding them wrong look identical from outside: ASCII works,
# non-ASCII gets a 4xx. The first of these tests says which of the two this is, and the
# rest keep the answer from drifting.


@pytest.mark.parametrize(
    "label, text",
    [
        ("accented", "un séjour au bord de la mer — Québec"),
        ("cjk", "\u51ac\u5929\u7684\u6e29\u6696\u5916\u5957"),
        ("emoji", "something warm \U0001f9e5 for winter"),
        ("rtl", "\u0645\u0639\u0637\u0641 \u062f\u0627\u0641\u0626 \u0644\u0644\u0634\u062a\u0627\u0621"),
    ],
)
def test_a_non_ascii_message_is_accepted(client, label, text):
    """The application has no opinion about the alphabet somebody types in.

    Sent as explicit UTF-8 bytes rather than through ``json=``: the helper would encode
    it correctly whatever the application did, which is exactly the thing under test.
    """
    body = json.dumps({"message": text}, ensure_ascii=False).encode("utf-8")
    response = client.post(
        "/api/chat", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200, f"{label}: {response.text[:200]}"
    assert response.json()["reply"].strip()


def test_a_body_that_is_not_utf8_says_so(client):
    """The refusal names the cause instead of shrugging.

    ``cp1252`` is not an arbitrary choice: it is what a Windows shell hands a caller that
    did not ask for anything, and it is where the original report came from. The default
    answer here is FastAPI's "There was an error parsing the body", which is true of every
    malformed body ever sent and therefore points at nothing.
    """
    body = json.dumps({"message": "un séjour au bord de la mer — Québec"}, ensure_ascii=False).encode("cp1252")

    response = client.post(
        "/api/chat", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error"] == "body_not_utf8"
    assert "UTF-8" in detail["message"]


def test_other_refusals_keep_their_own_shape(client):
    """The handler that explains the encoding must not swallow everything else.

    It is registered for ``StarletteHTTPException``, which is every ``abort``-style
    refusal in the application, so the delegation path matters more than the branch it
    was added for.

    A known path with a method it does not serve, rather than an unknown path: the
    unknown one answers 404 here and would answer differently once the built frontend is
    mounted over the same prefix, and a test that changes its mind depending on whether
    somebody ran a frontend build is not evidence about exception handling.
    """
    response = client.request("DELETE", "/api/health")

    assert response.status_code == 405
    assert response.json() == {"detail": "Method Not Allowed"}
