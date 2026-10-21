"""The HTTP contract.

Three things these tests care about, in order:

1. **The security properties hold at the boundary.** The shopper id cannot be set from
   the body; one session cannot see another shopper's cart; the activity feed cannot
   emit a field nobody allow-listed. These are the tests that would fail if someone
   "simplified" ``_user_of`` into reading the request body — a change that looks like a
   convenience and is an account-takeover primitive with a checkout button attached.
2. **The stream and the plain endpoint agree.** The UI uses one and every script uses
   the other; a divergence between them is a bug that only shows up in a demo.
3. **The response shape the UI is written against does not move.** Renaming
   ``pending_confirmation`` is a five-second edit here and a blank confirmation dialog
   there — on the one screen in the product where a blank dialog costs money.

Everything runs offline against the in-memory store, so the assertions are about this
code and not about a model's mood.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from shopping_concierge import api, offercache, telemetry
from shopping_concierge.agent import CLIENT_USER_HEADER

#: A discovery message that reliably returns a strip of products to point at later.
DISCOVER = "I need headphones for long flights, budget $300"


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


def _ids(products) -> list[str]:
    return [p["product_id"] for p in products or []]


# --------------------------------------------------------------------------------
# Health and configuration
# --------------------------------------------------------------------------------

def test_health_reports_mode_and_never_a_secret(client):
    body = client.get("/api/health").json()

    assert body["status"] == "ok"
    assert body["mode"] == "offline"
    assert body["solution"] == "shopping"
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
    # The feedback controls are described by the server so a client cannot offer a
    # scale the server would then reject.
    assert body["feedback"]


# --------------------------------------------------------------------------------
# The turn
# --------------------------------------------------------------------------------

def test_chat_returns_the_turn_contract(client):
    body = client.post("/api/chat", json={"message": DISCOVER}).json()

    assert body["reply"].strip()
    assert body["session_id"] and body["turn_id"]
    assert body["mode"] == "offline"
    assert body["simulated"] is True
    assert body["error"] == ""
    assert body["tool_calls"], "a discovery turn must call at least one tool"
    assert body["products"], "a discovery turn must return something to look at"
    assert set(body["metrics"]) >= {
        "duration_ms", "prompt_tokens", "completion_tokens",
        "total_tokens", "cost_usd_estimated", "tool_call_count",
    }
    assert body["metrics"]["tool_call_count"] == len(body["tool_calls"])
    # Nothing has been bought and nothing is waiting to be.
    assert body["cart"] is None
    assert body["order"] is None
    assert body["pending_confirmation"] is None


def test_every_product_the_api_returns_is_labelled_simulated(client):
    """The disclaimer in the header is not enough on its own.

    A product object travels: into the UI, into a screenshot, into a deck. The flag has
    to be on the thing itself, because that is the copy that outlives the page it was
    rendered on.
    """
    body = client.post("/api/chat", json={"message": DISCOVER}).json()

    assert all(p["simulated"] is True for p in body["products"])
    assert all(p["price_usd"] <= 300 for p in body["products"]), "the budget was ignored"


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

    A shopper mid-checkout who gets a JSON error page has lost the thread, and their
    cart with it as far as they can tell. A shopper who gets "something went wrong, here
    is the trace id" has not.
    """
    async def explode(self, text):
        raise RuntimeError("catalogue on fire")

    monkeypatch.setattr(
        "shopping_concierge.planner.Concierge._offline_turn", explode, raising=True,
    )
    response = client.post("/api/chat", json={"message": "show me headphones"})

    assert response.status_code == 200
    body = response.json()
    assert body["error"] == "RuntimeError"
    assert "catalogue on fire" not in body["reply"]
    assert body["turn_id"]


# --------------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------------

def _user_of_turn(turn_id: str) -> str:
    """Which shopper a turn actually ran as.

    Read from the telemetry record rather than from ``store.current_user()``: the
    current user is a ``ContextVar``, which is request-scoped on purpose, so the test
    thread would only ever see the default. The record is what the trace, the audit
    trail and the KPI report all see, which makes it the honest observation point.
    """
    records = telemetry.turn_events(turn_id)
    assert records, f"no telemetry for turn {turn_id}"
    users = {r.get("user_id") for r in records}
    assert len(users) == 1, f"a turn ran as more than one shopper: {users}"
    return users.pop()


def test_user_id_in_the_body_is_ignored(client):
    """The body is attacker-controlled. Sending a user id there must change nothing."""
    response = client.post(
        "/api/chat",
        json={"message": "hello", "session_id": "s1", "user_id": "shopper-b"},
        headers={CLIENT_USER_HEADER: "shopper-a"},
    )
    assert response.status_code == 200
    assert _user_of_turn(response.json()["turn_id"]) == "shopper-a"


def test_a_body_only_user_id_does_not_escalate_past_the_demo_default(client):
    """No header at all. The body must not be able to name a shopper either."""
    response = client.post(
        "/api/chat", json={"message": "hello", "user_id": "shopper-b"},
    )
    from shopping_concierge.config import settings

    assert _user_of_turn(response.json()["turn_id"]) == settings().demo_user_id


def test_absent_headers_fall_back_to_the_configured_demo_shopper(client):
    body = client.post("/api/chat", json={"message": "hello"}).json()

    from shopping_concierge.config import settings

    assert _user_of_turn(body["turn_id"]) == settings().demo_user_id


def test_the_platform_header_is_accepted_when_the_client_header_is_absent(client):
    """``x-agent-user-id`` is what the Foundry gateway supplies. Both paths must work."""
    from shopping_concierge.agent import PLATFORM_USER_HEADER

    body = client.post(
        "/api/chat", json={"message": "hello"},
        headers={PLATFORM_USER_HEADER: "shopper-platform"},
    ).json()
    assert _user_of_turn(body["turn_id"]) == "shopper-platform"


def test_the_header_identity_partitions_the_cart(client):
    """Same session id, two shoppers. Only the one who filled the cart sees it.

    The session id is deliberately the same on both reads: it is the shopper header and
    nothing else that is being tested here, so anything that could partition them
    *instead* of the identity has to be held constant. A guessed session id belonging to
    someone else must return that session's shape and none of their data.
    """
    head_a = {CLIENT_USER_HEADER: "shopper-a"}
    client.post("/api/chat", headers=head_a, json={"message": DISCOVER, "session_id": "s-a"})
    client.post(
        "/api/chat", headers=head_a,
        json={"message": "add the first one to my cart", "session_id": "s-a"},
    )

    mine = client.get("/api/session/s-a", headers=head_a).json()
    theirs = client.get(
        "/api/session/s-a", headers={CLIENT_USER_HEADER: "shopper-b"},
    ).json()

    assert mine["cart"] is not None
    assert theirs["cart"] is None, "a second shopper must not see the first's cart"


def test_two_sessions_for_one_shopper_fill_different_carts(client):
    """Two browser tabs, one shopper. Each tab must build the cart it is looking at.

    The failure this guards is not an error but a confident wrong answer: a read that
    took the shopper's most recently touched cart rather than this session's would let
    a second tab add to the first tab's cart. In the default demo configuration — where
    an absent header falls back to one shared shopper id — that is every visitor sharing
    one cart, and the first thing anyone notices is a stranger's laptop in their total.
    """
    head = {CLIENT_USER_HEADER: "two-tabs"}
    client.post("/api/chat", headers=head, json={"message": DISCOVER, "session_id": "tab-a"})
    a = client.post("/api/chat", headers=head, json={
        "message": "add the first one to my cart", "session_id": "tab-a",
    }).json()

    client.post("/api/chat", headers=head, json={
        "message": "show me laptops under $900", "session_id": "tab-b",
    })
    b = client.post("/api/chat", headers=head, json={
        "message": "add the first one to my cart", "session_id": "tab-b",
    }).json()

    assert a["cart"]["cart_id"] != b["cart"]["cart_id"]
    assert a["cart"]["item_count"] == 1, "a second tab's add landed in the first tab's cart"
    assert b["cart"]["item_count"] == 1

    # And on reconnect, each tab is handed back its own cart rather than the newer one.
    seen_a = client.get("/api/session/tab-a", headers=head).json()["cart"]
    seen_b = client.get("/api/session/tab-b", headers=head).json()["cart"]

    assert seen_a["cart_id"] == a["cart"]["cart_id"]
    assert seen_b["cart_id"] == b["cart"]["cart_id"]


def test_a_session_with_no_cart_reports_none_rather_than_someone_elses(client):
    head = {CLIENT_USER_HEADER: "two-tabs"}
    client.post("/api/chat", headers=head, json={"message": DISCOVER, "session_id": "has-a-cart"})
    client.post("/api/chat", headers=head, json={
        "message": "add the first one to my cart", "session_id": "has-a-cart",
    })

    assert client.get("/api/session/never-used", headers=head).json()["cart"] is None


# --------------------------------------------------------------------------------
# Streaming
# --------------------------------------------------------------------------------

def test_stream_narrates_the_turn_then_delivers_the_same_object(client):
    with client.stream("POST", "/api/chat/stream", json={"message": DISCOVER}) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = _sse(response.read().decode())

    kinds = [k for k, _ in frames]
    assert kinds[0] == "accepted"
    assert kinds[-1] == "done"
    assert "activity" in kinds, "a tool-using turn must narrate something"

    accepted = frames[0][1]
    done = frames[-1][1]
    assert done["turn_id"] == accepted["turn_id"]
    assert done["session_id"] == accepted["session_id"]
    # The stream's terminal frame is the /api/chat contract, unchanged.
    assert set(done) >= {
        "reply", "tool_calls", "cart", "order", "products",
        "pending_confirmation", "metrics", "guardrails",
    }


def test_the_turn_id_is_known_before_the_turn_runs(client):
    """The whole reason ``turn()`` accepts a caller-supplied id.

    If ``accepted`` carried a different id from ``done``, the UI's trace panel would be
    subscribing to a turn that never existed.
    """
    with client.stream("POST", "/api/chat/stream", json={"message": "hello"}) as response:
        frames = _sse(response.read().decode())

    turn_id = frames[0][1]["turn_id"]
    for _, payload in frames:
        assert payload.get("turn_id", turn_id) == turn_id


def test_activity_frames_carry_only_allow_listed_fields(client):
    with client.stream("POST", "/api/chat/stream", json={"message": DISCOVER}) as response:
        frames = _sse(response.read().decode())

    permitted = api.PUBLIC_EVENT_FIELDS | {"ts", "turn_id", "arguments", "detail"}
    activity = [p for k, p in frames if k == "activity"]
    assert activity
    for payload in activity:
        assert set(payload) <= permitted, f"unexpected field: {set(payload) - permitted}"
        # Both of these are on every raw record, so their absence here is the filter
        # working rather than the field never having existed.
        assert "user_id" not in payload
        assert "session_id" not in payload


def test_the_feed_shows_the_tool_arguments_that_make_the_turn_legible(client):
    """The allow-list must not have quietly become "nothing useful".

    ``search_by_budget(headphones, <=$300)`` is the frame that makes the orchestration
    worth watching; a feed of bare tool names is a spinner with extra steps.
    """
    with client.stream("POST", "/api/chat/stream", json={"message": DISCOVER}) as response:
        frames = _sse(response.read().decode())

    tools = [p for k, p in frames if k == "activity" and p.get("kind") == "tool"]
    assert tools, "no tool frames were streamed"
    assert any(p.get("arguments") for p in tools)
    assert all(p.get("name") for p in tools)


def test_a_guardrail_frame_shows_a_shopper_sentence_not_an_exception(client):
    telemetry.bind_session("s-g", "shopper-a", "t-g")
    telemetry.guardrail_event(
        "tool_exception", action="contained",
        detail="KeyError: 'product_id' at C:/Users/someone/secret/path.py:41",
    )
    payload = api._public_event(telemetry.turn_events("t-g")[0])

    assert payload["detail"] == "A tool failed unexpectedly and was contained."
    assert "KeyError" not in json.dumps(payload)


# --------------------------------------------------------------------------------
# Session state and traces
# --------------------------------------------------------------------------------

def test_session_state_returns_the_stored_cart_not_the_models_account_of_it(client):
    client.post("/api/chat", json={"message": DISCOVER, "session_id": "s-state"})
    chat = client.post("/api/chat", json={
        "message": "add the first one to my cart", "session_id": "s-state",
    }).json()
    state = client.get("/api/session/s-state").json()

    assert state["cart"] == chat["cart"]
    assert state["activity"]
    assert state["simulated"] is True


@pytest.mark.parametrize("cold", [False, True])
def test_a_reconnect_gets_the_same_products_in_the_same_order(client, cold):
    """What "the first one" refers to must survive a page reload.

    The shown products come from the offer cache rather than a re-run search, and that
    is the whole point: re-searching would be a different result set, so "add the first
    one" would mean one product before the refresh and another after it. A shopper
    cannot see that happen — they just get a thing they did not choose.
    """
    chat = client.post("/api/chat", json={"message": DISCOVER, "session_id": "s-reload"}).json()
    if cold:
        offercache.reset()
    state = client.get("/api/session/s-reload").json()

    assert _ids(state["products"]) == _ids(chat["products"])
    assert _ids(state["products"]), "the reconnect returned an empty strip"


def test_resetting_a_session_does_not_delete_the_order(client):
    """"Start over" means the conversation, not the thing the shopper already bought."""
    client.post("/api/chat", json={"message": DISCOVER, "session_id": "s-reset"})
    client.post("/api/chat", json={
        "message": "add the first one to my cart", "session_id": "s-reset",
    })
    client.post("/api/chat", json={"message": "check out", "session_id": "s-reset"})
    order = client.post("/api/chat", json={
        "message": "yes, place the order", "session_id": "s-reset",
    }).json()["order"]
    assert order["confirmed"] is True

    assert client.delete("/api/session/s-reset").json()["reset"] is True

    after = client.get("/api/session/s-reset").json()["cart"]
    assert after is not None, "the record of a completed purchase was destroyed"
    assert after["cart_status"] == "ordered"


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
# The checkout gate, over HTTP
# --------------------------------------------------------------------------------

def test_the_confirmation_gate_is_visible_in_the_response(client):
    """The UI cannot render a dialog for a field it does not receive.

    ``pending_confirmation`` is the entire contract between a two-step gate in the
    planner and a button in the browser. It carries the total *as quoted*, because the
    number the shopper agrees to has to be the number they were shown.
    """
    client.post("/api/chat", json={"message": DISCOVER, "session_id": "s-gate"})
    client.post("/api/chat", json={
        "message": "add the first one to my cart", "session_id": "s-gate",
    })
    pending = client.post("/api/chat", json={
        "message": "check out", "session_id": "s-gate",
    }).json()

    gate = pending["pending_confirmation"]
    assert gate["awaiting_user_confirmation"] is True
    assert gate["order_total_usd"] == pending["cart"]["order_total_usd"]
    assert pending["order"] is None, "checkout placed an order without being confirmed"


def test_no_order_is_placed_without_a_turn_that_confirms_one(client):
    """A cart is not an order, however far down the funnel the session is.

    Asserted over HTTP rather than in the planner because this is the boundary an
    integration would actually cross, and a state-changing action that can be reached by
    accident is worth one test per surface that can reach it.
    """
    client.post("/api/chat", json={"message": DISCOVER, "session_id": "s-nogate"})
    body = client.post("/api/chat", json={
        "message": "add the first one to my cart", "session_id": "s-nogate",
    }).json()

    assert body["order"] is None
    assert body["cart"]["cart_status"] == "draft"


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
    """Overlapping turns would interleave the two-step checkout gate.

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


async def test_two_sessions_are_not_serialised_against_each_other():
    """The lock is per session, and the non-vacuous half of the test above.

    A single global lock would also pass that one, and would make every shopper wait
    behind every other shopper's turn.
    """
    import asyncio

    locks = api._SessionLocks()
    order: list[str] = []

    async def hold(tag: str) -> None:
        async with locks(tag):
            order.append(f"{tag}-in")
            await asyncio.sleep(0.01)
            order.append(f"{tag}-out")

    await asyncio.gather(hold("a"), hold("b"))

    assert order == ["a-in", "b-in", "a-out", "b-out"]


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
        ("accented", "a warm coat for winter — café"),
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
    body = json.dumps({"message": "a warm coat for winter — café"}, ensure_ascii=False).encode("cp1252")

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
