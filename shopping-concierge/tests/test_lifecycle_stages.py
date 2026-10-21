"""Every lifecycle stage this solution declares is one it actually emits.

``telemetry.STAGES`` is not documentation. Its names are the values of the ``ac.stage``
span attribute, dashboards group by them, and the architecture views draw a box per
stage. So the list has exactly one failure mode worth a test file, and this project
shipped it: for the whole life of the module, **three of the eight names were never
emitted by anything**. ``tool_selection``, ``memory`` and ``transaction`` were declared,
commented, drawn in the lifecycle diagram, and absent from every trace.

That is worse than an undeclared stage. An operator building a dashboard from
``ac.stage`` would have got a lifecycle with a hole in it, and nothing anywhere would
have said so — the query returns five rows, five rows render, and the two stages where
this project's optimization work produced its largest measured gain are the ones missing.

The fix was to emit them. This file is the reason it cannot silently stop being true:
:func:`test_every_declared_stage_is_emitted_by_a_real_conversation` drives a whole
conversation and compares what came out against :data:`telemetry.STAGES` **in both
directions** — a stage that is declared and not emitted fails, and so does a stage that
is emitted and not declared.
"""

from __future__ import annotations

import pytest

from shopping_concierge import planner, telemetry

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


#: A conversation chosen to reach every stage, and annotated with which one each turn is
#: there for. Not a synthetic sequence of tool calls: the stages have to survive the
#: planner's own routing, so the test says what a shopper would say and lets ``classify``
#: decide what runs. If a rewording breaks routing, this fails loudly with the stage that
#: went missing rather than quietly measuring nothing.
#:
#: The cart turn earns its place even though it adds no stage of its own — without it
#: there is nothing to check out, and the confirmation gate the last turn answers is
#: never armed.
CONVERSATION: tuple[tuple[str, str], ...] = (
    ("Remember that I only buy Kestrel", "memory"),
    ("I need running shoes under 120 dollars", "planning"),
    ("Add the first one to my cart", "orchestration"),
    ("Check out", "transaction"),
    ("Yes", "transaction"),
)


async def _stages_of_conversation(concierge: planner.Concierge) -> dict[str, set[str]]:
    """Run the conversation. Returns ``turn text -> stage names emitted by that turn``.

    Reads the ``stage`` field off every record regardless of kind, rather than the
    ``name`` of records whose kind is ``"stage"``. The two are not the same set, and the
    difference is the point: ``tool_execution`` is emitted by ``telemetry.tool_call``
    under kind ``"tool"``, so a test that looked only at stage-kind records would report
    the one stage this project has always emitted as missing. Every record now carries
    the same ``stage`` value its span carries in ``ac.stage``, which is what makes
    "group a turn by lifecycle stage" the same query in the portal and in the event log.
    """
    by_turn: dict[str, set[str]] = {}
    for message, _ in CONVERSATION:
        result = await concierge.turn(message, session_id="lifecycle", user_id="lifecycle-user")
        by_turn[message] = {
            str(record["stage"])
            for record in telemetry.turn_events(result.turn_id)
            if record.get("stage")
        }
    return by_turn


async def test_every_declared_stage_is_emitted_by_a_real_conversation(clean_store):
    """The whole point of the file. Both directions, one assertion each."""
    by_turn = await _stages_of_conversation(planner.Concierge())
    emitted: set[str] = set().union(*by_turn.values())

    missing = sorted(set(telemetry.STAGES) - emitted)
    assert not missing, (
        f"declared in telemetry.STAGES and emitted by nothing: {missing}. "
        f"A dashboard grouping on ac.stage would render a lifecycle with a hole in it. "
        f"Stages seen: {sorted(emitted)}"
    )

    undeclared = sorted(emitted - set(telemetry.STAGES))
    assert not undeclared, (
        f"emitted but not in telemetry.STAGES: {undeclared}. The list is what the "
        f"architecture views and the KQL are written against; a stage that exists only "
        f"in the traces is invisible to both."
    )


async def test_the_three_stages_that_were_missing_come_from_where_they_claim_to(clean_store):
    """Pin the *source* of each repaired stage, not just its presence.

    Without this, the previous test could be satisfied by emitting all three from one
    convenient place — which would pass, and would put ``transaction`` on turns that
    transact nothing. Each of the three is asserted against the turn it belongs to.
    """
    by_turn = await _stages_of_conversation(planner.Concierge())

    # tool_selection: every turn selects, because every turn routes an utterance to a
    # handler. This is the one stage that should be on all of them.
    for message in by_turn:
        assert "tool_selection" in by_turn[message], (
            f"no tool_selection stage on {message!r}: the offline planner chose a "
            f"handler without recording that it had chosen"
        )

    # memory: only the turn that touches durable shopper context.
    assert "memory" in by_turn["Remember that I only buy Kestrel"]

    # transaction: the two turns that move money, and none of the three that do not.
    assert "transaction" in by_turn["Check out"]
    assert "transaction" in by_turn["Yes"]
    for quiet in ("Remember that I only buy Kestrel", "I need running shoes under 120 dollars"):
        assert "transaction" not in by_turn[quiet], (
            f"{quiet!r} reported a transaction stage — the capability map has drifted, "
            f"and the funnel would count an order that did not happen"
        )


async def test_the_test_above_can_actually_fail(clean_store):
    """Non-vacuity: prove the comparison notices a stage that stops being emitted.

    The cheapest way to make this file green forever is for ``turn_events`` to return
    nothing — an empty set is a subset of everything, and the two-directional assertion
    above would still pass against ``set()`` only because ``STAGES`` would then be
    reported missing. That is the arm being checked here: with one name added to the
    declared list that nothing emits, the comparison must fail.
    """
    by_turn = await _stages_of_conversation(planner.Concierge())
    emitted: set[str] = set().union(*by_turn.values())

    assert emitted, "no stage events at all — the rest of this file is measuring nothing"

    pretend = set(telemetry.STAGES) | {"reconciliation"}
    assert sorted(pretend - emitted) == ["reconciliation"], (
        "adding an unemitted name to the declared set did not show up as missing, so "
        "the comparison in this file cannot detect the bug it exists for"
    )


async def test_a_memory_stage_carries_the_outcome_of_the_tool_beneath_it(clean_store):
    """The stage span records whether its tool succeeded, not merely that it ran.

    An expected tool failure is caught inside ``tools._execute`` and returned as a
    value, so the stage context manager exits cleanly either way. Without the outcome
    being copied onto it, a declined checkout and a completed one would be
    indistinguishable at the stage level — which is the level a lifecycle dashboard
    reads.
    """
    from shopping_concierge.tools import CAPABILITY_STAGE, memory

    assert CAPABILITY_STAGE["memory"] == "memory"
    assert CAPABILITY_STAGE["transaction"] == "transaction"

    concierge = planner.Concierge()
    result = await concierge.turn(
        "Remember that I only buy Kestrel", session_id="lifecycle", user_id="lifecycle-user"
    )
    stages = [
        r for r in telemetry.turn_events(result.turn_id, kinds=("stage",))
        if r.get("stage") == "memory"
    ]
    assert stages, "no memory stage on a turn that wrote a durable preference"
    assert all(r.get("status") == "ok" for r in stages)

    # And the map covers every capability that claims one, rather than a hand-picked
    # pair: a new memory-capability tool inherits the stage by registration.
    assert "remember_preference" in memory.__dict__
    from shopping_concierge import tools as tools_pkg
    tools_pkg.tool_names()
    memory_tools = {n for n, c in tools_pkg.CAPABILITY.items() if c == "memory"}
    assert len(memory_tools) >= 3, memory_tools
