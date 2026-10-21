"""Does a rating still find its turn when the replica that served it is gone?

``telemetry.owns_turn`` answers ownership from two tiers and both live in one process:
the ``_recent`` ring buffer in the interpreter, and the event log on the container's own
filesystem. The hosted deployment runs two replicas behind no session affinity and mounts
no volume, so a rating that arrives on a sibling replica -- or after a restart -- asks a
process that never saw the turn.

That was measured, not theorised. On 2026-09-30, eight ``GET /api/turn/{id}/trace`` calls
against one unchanged turn id on the deployed release answered found four times and
not-found four. The stored annotations from the same run carry ``correlated: false`` and
an empty ``turnId`` where the single-replica release before them carried a real one.

Every test here reproduces that with :func:`_new_replica`, which does what a second
replica does: empties the ring buffer and points the event log at a filesystem that has
never been written to, leaving the store alone. That models the *state* a fresh replica
starts from faithfully, because the store is the only thing a replica inherits. It does
not model concurrency and nothing here claims to.

The security property is tested in the same place as the feature, deliberately. Making a
turn findable across replicas is exactly the change that could make it findable by the
wrong person, and the two belong under one eye.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from travel_concierge import feedback, store, telemetry, turns

pytestmark = pytest.mark.usefixtures("clean_store")

#: Valid hex of the right lengths, so ``_annotating`` can build a real span context from
#: them. A turn whose ids are unusable is a different case and has its own test.
TRACE = "a1" * 16
SPAN = "b2" * 8


def _ctx(turn_id: str, user: str, *, session: str = "s-1",
         trace: str = TRACE, span: str = SPAN) -> SimpleNamespace:
    """What ``bind_trace`` leaves on the context by the time the note is written."""
    return SimpleNamespace(
        turn_id=turn_id, user_id=user, session_id=session,
        trace_id=trace, span_id=span,
    )


def _new_replica(tmp_path) -> None:
    """Both process-local tiers, emptied. The store is untouched.

    The event log has to be *repointed*, not just dropped: clearing the module global
    only makes the next call rebuild it, from ``AC_TELEMETRY_DIR``, against the same file
    that still holds the turn. A path that was never written to is what a container with
    no volume mounted actually starts with.
    """
    telemetry._recent.clear()
    telemetry.use_event_log(tmp_path / "replica-b" / "events.jsonl")


# --------------------------------------------------------------------------------
# The note survives the process boundary
# --------------------------------------------------------------------------------

async def test_ownership_survives_a_replica_that_never_served_the_turn(tmp_path):
    await turns.remember(_ctx("t-1", "traveller-a"))
    _new_replica(tmp_path)

    assert telemetry.owns_turn("t-1", owner="traveller-a") is False, (
        "the local tiers must actually be empty, or this test proves nothing about "
        "the store tier"
    )
    assert await turns.owns("t-1", owner="traveller-a") is True


async def test_trace_ids_survive_a_replica_that_never_served_the_turn(tmp_path):
    await turns.remember(_ctx("t-1", "traveller-a"))
    _new_replica(tmp_path)

    assert telemetry.turn_trace_ids("t-1", owner="traveller-a") == ("", "")
    assert await turns.trace_ids("t-1", owner="traveller-a") == (TRACE, SPAN)


async def test_a_turn_with_no_exporter_is_owned_but_has_no_span(tmp_path):
    """The offline demo default: a real turn, correctly owned, on no trace.

    ``owns`` and ``trace_ids`` are separate questions precisely because this case gives
    them different answers, and a half-resolved pair handed back here would read
    downstream as a correlated rating.
    """
    await turns.remember(_ctx("t-1", "traveller-a", trace="", span=""))
    _new_replica(tmp_path)

    assert await turns.owns("t-1", owner="traveller-a") is True
    assert await turns.trace_ids("t-1", owner="traveller-a") == ("", "")


async def test_a_note_holding_only_half_a_span_reference_resolves_to_neither(tmp_path):
    """A trace id with no span id cannot place an annotation on anything.

    Returning it anyway would put a correlation id on a row whose span reference is
    blank, which every reader downstream counts as a correlated rating.
    """
    await turns.remember(_ctx("t-1", "traveller-a", span=""))
    _new_replica(tmp_path)

    assert await turns.trace_ids("t-1", owner="traveller-a") == ("", "")
    assert await turns.owns("t-1", owner="traveller-a") is True


# --------------------------------------------------------------------------------
# It does not become findable by the wrong person
# --------------------------------------------------------------------------------

async def test_another_traveller_cannot_resolve_the_note(tmp_path):
    await turns.remember(_ctx("t-1", "traveller-a"))
    _new_replica(tmp_path)

    assert await turns.owns("t-1", owner="stranger-b") is False
    assert await turns.trace_ids("t-1", owner="stranger-b") == ("", "")


async def test_a_turn_that_never_existed_reads_the_same_as_one_that_is_not_yours(tmp_path):
    """The enumeration-oracle property, which the point read gives for free.

    Both are a miss in the caller's own partition. If these two ever diverge, the API
    above them starts answering "that turn is not yours" for ids that exist, which is
    the one bit an enumerating caller wants.
    """
    await turns.remember(_ctx("t-real", "traveller-a"))
    _new_replica(tmp_path)

    not_yours = await turns.owns("t-real", owner="stranger-b")
    never_was = await turns.owns("t-imaginary", owner="stranger-b")
    assert not_yours is False and never_was is False


@pytest.mark.parametrize("turn_id,owner", [("", "traveller-a"), ("t-1", ""), ("", "")])
async def test_blank_ids_are_refused_rather_than_looked_up(turn_id, owner):
    assert await turns.owns(turn_id, owner=owner) is False
    assert await turns.trace_ids(turn_id, owner=owner) == ("", "")


async def test_a_blank_identifier_writes_no_note(tmp_path):
    """A blank turn id would collide every turn onto one document.

    Which would then vouch for whoever wrote it last -- an ownership check returning
    True for turns the caller never took, arriving through the tier added to make
    ownership more reliable.
    """
    await turns.remember(_ctx("", "traveller-a"))
    await turns.remember(_ctx("t-1", ""))
    _new_replica(tmp_path)

    assert await turns.owns("", owner="traveller-a") is False
    assert await turns.owns("t-1", owner="") is False
    assert await turns.owns("t-1", owner="traveller-a") is False


# --------------------------------------------------------------------------------
# The cheap path is unchanged, and a broken store is not a denial
# --------------------------------------------------------------------------------

async def test_the_local_tier_still_answers_without_reading_the_store(monkeypatch):
    """The common case -- rating the reply in front of you -- must not start needing a read."""
    telemetry.bind_session("s-1", "traveller-a", "t-1")
    telemetry.business_event("turn_completed", mode="offline")

    reads: list[tuple] = []

    async def _tracked(*args, **kwargs):
        reads.append(args)
        return None

    monkeypatch.setattr(store, "read", _tracked)
    assert await turns.owns("t-1", owner="traveller-a") is True
    assert reads == [], "the store was consulted for a turn the in-memory tail remembers"


async def test_a_store_failure_is_not_an_ownership_denial(monkeypatch):
    """A transient read failure must not propagate out of a feedback request.

    It still answers False -- there is nothing else it can truthfully say -- but a
    raised exception here would turn a Cosmos blip into a 500 on thumbs-up.
    """
    async def _fail(*_a, **_k):
        raise RuntimeError("cosmos unavailable")

    monkeypatch.setattr(store, "read", _fail)
    assert await turns.owns("t-1", owner="traveller-a") is False
    assert await turns.trace_ids("t-1", owner="traveller-a") == ("", "")


async def test_a_write_failure_does_not_take_the_turn_down(monkeypatch):
    async def _fail(*_a, **_k):
        raise RuntimeError("cosmos unavailable")

    monkeypatch.setattr(store, "upsert", _fail)
    await turns.remember(_ctx("t-1", "traveller-a"))  # must not raise

    assert any(r.get("name") == "turn_note_failed" for r in telemetry._recent), (
        "a degraded write must be visible to an operator, not silent"
    )


async def test_the_failure_event_cannot_vouch_for_the_turn_it_failed_to_record(monkeypatch):
    """The guardrail row carries the turn's ids and must not count as evidence.

    ``is_ownership_evidence`` exists because a row written *about* a turn looks
    identical to one written *by* it once both are in the log. This row is the former,
    and says so at the point of emission rather than relying on a name list.
    """
    async def _fail(*_a, **_k):
        raise RuntimeError("cosmos unavailable")

    monkeypatch.setattr(store, "upsert", _fail)
    telemetry.bind_session("s-1", "traveller-a", "t-1")
    await turns.remember(_ctx("t-1", "traveller-a"))

    rows = [r for r in telemetry._recent if r.get("name") == "turn_note_failed"]
    assert rows and all(not telemetry.is_ownership_evidence(r) for r in rows)
    assert telemetry.owns_turn("t-1", owner="traveller-a") is False


# --------------------------------------------------------------------------------
# End to end: the rating keeps its turn
# --------------------------------------------------------------------------------

async def test_a_rating_filed_on_another_replica_stays_correlated(tmp_path):
    """The regression test for the measured defect.

    Before the store tier this returned ``correlated: false`` with an empty ``turn_id``
    -- the rating recorded, counted, and attached to nothing.
    """
    await turns.remember(_ctx("t-1", "traveller-a"))
    _new_replica(tmp_path)

    store.set_current_user("traveller-a")
    telemetry.bind_session("s-1", "traveller-a", "t-1")
    result = await feedback.record(
        metric_name="task_completion", score=1.0, turn_id="t-1",
        session_id="s-1", comment="", source="end_user",
    )

    assert result["correlated"] is True
    assert result["turn_id"] == "t-1"
    assert result["trace_id"] == TRACE


async def test_a_rating_naming_someone_elses_turn_still_loses_its_correlation(tmp_path):
    """The same end-to-end path, from the wrong caller. The gate has to still be there."""
    await turns.remember(_ctx("t-1", "traveller-a"))
    _new_replica(tmp_path)

    store.set_current_user("stranger-b")
    telemetry.bind_session("s-2", "stranger-b", "t-1")
    result = await feedback.record(
        metric_name="task_completion", score=1.0, turn_id="t-1",
        session_id="s-2", comment="", source="end_user",
    )

    assert result["correlated"] is False
    assert result["turn_id"] == ""
    assert result["trace_id"] == ""


# --------------------------------------------------------------------------------
# What the person is told back
# --------------------------------------------------------------------------------

async def test_an_uncorrelated_rating_is_not_told_it_landed_on_a_trace():
    """The acknowledgement claimed a trace the rating was not on.

    Same class of error as the ``sanitised`` flag beside it: a confident surface over a
    value that did not hold. It must still thank them -- the rating is genuinely kept
    and genuinely counted.
    """
    store.set_current_user("traveller-a")
    telemetry.bind_session("s-1", "traveller-a", "t-unknown")
    result = await feedback.record(
        metric_name="task_completion", score=1.0, turn_id="t-unknown",
        session_id="s-1", comment="", source="end_user",
    )

    assert result["correlated"] is False
    ack = result["acknowledgement"]
    assert "trace" not in ack.lower(), ack
    assert "could not tie" in ack.lower(), ack
    assert "thanks" in ack.lower(), ack


async def test_an_uncorrelated_thumbs_down_says_so_too_and_still_says_it_counts():
    """The other boolean branch, which did not name a trace but did overstate the rest.

    "This turn is now an evaluation case" is a promise about a turn, and there is no
    turn here. It has to still say the rating counts, because it does.
    """
    store.set_current_user("traveller-a")
    telemetry.bind_session("s-1", "traveller-a", "t-unknown")
    result = await feedback.record(
        metric_name="task_completion", score=0.0, turn_id="t-unknown",
        session_id="s-1", comment="", source="end_user",
    )

    assert result["correlated"] is False
    ack = result["acknowledgement"].lower()
    assert "trace" not in ack and "evaluation case" not in ack, ack
    assert "could not tie" in ack and "counts" in ack, ack


async def test_an_owned_turn_with_no_exporter_is_not_told_its_rating_floated_free():
    """The offline demo, which is most of the demos. This one I got wrong first.

    Gating the "could not tie this to that specific turn" sentence on ``correlated``
    reads naturally and is false here: no exporter means no span to annotate, not a
    rating with nowhere to go. The turn is owned, ``turnId`` is on the document, and
    every report joins on it. Withhold the word "trace"; do not withhold the turn.
    """
    telemetry.bind_session("s-1", "traveller-a", "t-1")
    telemetry.business_event("turn_completed", mode="offline")
    store.set_current_user("traveller-a")
    result = await feedback.record(
        metric_name="task_completion", score=1.0, turn_id="t-1",
        session_id="s-1", comment="", source="end_user",
    )

    assert result["correlated"] is False, "no exporter is configured in this suite"
    assert result["turn_id"] == "t-1", "the rating is on the turn, whatever the span says"
    ack = result["acknowledgement"].lower()
    assert "trace" not in ack, ack
    assert "could not tie" not in ack, ack
    assert "this turn" in ack, ack


async def test_a_correlated_rating_keeps_the_wording_it_had(tmp_path):
    await turns.remember(_ctx("t-1", "traveller-a"))
    _new_replica(tmp_path)

    store.set_current_user("traveller-a")
    telemetry.bind_session("s-1", "traveller-a", "t-1")
    result = await feedback.record(
        metric_name="task_completion", score=1.0, turn_id="t-1",
        session_id="s-1", comment="", source="end_user",
    )

    assert result["correlated"] is True
    assert "trace" in result["acknowledgement"].lower()
