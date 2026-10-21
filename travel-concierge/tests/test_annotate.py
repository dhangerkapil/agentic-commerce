"""What the annotation CLI shows an operator about a turn, and whose word it shows.

This script is the one surface that is *meant* to read across owners. It runs with an
operator's own credentials and a reviewer legitimately goes looking through everybody's
turns, so nothing here is about access. The question is narrower and is about display:
matched on the turn id alone, a rating somebody filed against a turn they never had was
presented as a rating *of that turn* — it appeared in that turn's ``rated`` column, took
the turn out of ``--unrated`` so nobody was offered it again, counted in the "N rated"
line, and triggered the already-scored warning against a verdict the turn's own
traveller never gave.

Each check below is paired: the foreign row must not be shown against the turn, and the
turn's own rating — including one a builder files through this same script — must still
be. The second half is the load-bearing one, because "show nothing" passes the first.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from travel_concierge import telemetry

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "annotate.py"

OWNER = "traveller-a"
STRANGER = "traveller-z"
TURN = "t-cli-0001"


def _module():
    """The script itself, loaded as written.

    Imported by path because it lives in ``scripts/`` and is invoked as a file, not as
    part of the package. It binds the same module objects the rest of the suite holds,
    so the conftest resets that isolate telemetry apply to it too.
    """
    spec = importlib.util.spec_from_file_location("ac_annotate_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


annotate = _module()


@pytest.fixture(autouse=True)
def _restore_configured():
    """``_add`` calls ``telemetry.configure``, which latches even when it declines.

    Offline there is no connection string, so it installs nothing and returns ``False``
    — but it still records that it ran, and that flag outlives the test. Snapshotted
    here so a test that annotates for real cannot change what a later one observes.
    """
    previous = telemetry._configured
    yield
    telemetry._configured = previous


def _event(**fields: Any) -> dict[str, Any]:
    base = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "solution": "travel", "env": "test", "execution_mode": "offline",
    }
    base.update(fields)
    return base


def _served_turn() -> list[dict[str, Any]]:
    """One finished turn belonging to ``OWNER``, as ``list`` reads them."""
    return [_event(
        kind="business", name="turn_completed", turn_id=TURN, user_id=OWNER,
        session_id="s-1", tool_calls=1, duration_ms=120.0,
    )]


def _rating(user_id: str, *, label: str = "pass", score: float = 1.0) -> dict[str, Any]:
    """A human rating of ``TURN``, filed under ``user_id``.

    Written literally rather than produced through ``feedback.record``. The rows this
    guards against reach the log from an older run, a replay, or a writer added later,
    and none of those is obliged to produce what ``record`` would.
    """
    return _event(
        kind="feedback", actor="human", name="task_completion", scale="boolean",
        score=score, label=label, source="end_user", turn_id=TURN,
        annotated_turn_id=TURN, user_id=user_id, session_id="s-1",
        explanation="", correlated=False,
    )


@pytest.fixture
def log(tmp_path):
    """Write an event log and return the path to pass as ``--events``."""
    path = tmp_path / "annotate-events.jsonl"

    def write(events: list[dict[str, Any]]) -> str:
        path.write_text(
            "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        return str(path)

    return write


def _run(path: str, argv: list[str], capsys) -> tuple[int, str, str]:
    code = annotate.main(["--events", path, *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --------------------------------------------------------------------------------
# list
# --------------------------------------------------------------------------------

def test_a_foreign_rating_is_not_displayed_as_this_turns_rating(log, capsys):
    path = log(_served_turn() + [_rating(STRANGER)])

    code, out, _ = _run(path, ["list"], capsys)

    assert code == 0
    assert "task=up" not in out, (
        "a verdict this turn's own traveller never gave was shown in its rated column"
    )
    assert "1 turns in the log, 0 rated." in out
    assert "1 further annotation target not matched here" in out, (
        "the rating vanished instead of being reported as unmatched; it is a real "
        "annotation and dropping it silently is its own wrong number"
    )


def test_the_turns_own_rating_is_still_displayed_against_it(log, capsys):
    path = log(_served_turn() + [_rating(OWNER)])

    code, out, _ = _run(path, ["list"], capsys)

    assert code == 0
    assert "task=up" in out, "the owner's own verdict stopped being shown"
    assert "1 turns in the log, 1 rated." in out
    assert "further annotation target" not in out, (
        "a rating that matched its own turn was reported as unmatched"
    )


# --------------------------------------------------------------------------------
# list --unrated
# --------------------------------------------------------------------------------

def test_unrated_still_offers_a_turn_only_a_stranger_rated(log, capsys):
    """The consequence with the longest tail: a turn quietly stops being reviewable.

    ``--unrated`` is how a reviewer finds work. A foreign row removing a turn from it
    means nobody is ever offered that turn again, and unlike a wrong count there is
    nothing on screen to notice.
    """
    path = log(_served_turn() + [_rating(STRANGER)])

    code, out, _ = _run(path, ["list", "--unrated"], capsys)

    assert code == 0
    assert TURN in out


def test_unrated_hides_a_turn_its_owner_already_rated(log, capsys):
    path = log(_served_turn() + [_rating(OWNER)])

    code, out, err = _run(path, ["list", "--unrated"], capsys)

    assert code == 1, "an already-rated turn was offered for review again"
    assert TURN not in out
    assert "No turns in the event log" in err


# --------------------------------------------------------------------------------
# add
# --------------------------------------------------------------------------------

def test_the_already_scored_warning_does_not_fire_on_a_strangers_verdict(log, capsys):
    path = log(_served_turn() + [_rating(STRANGER)])

    code, _, err = _run(
        path,
        ["add", "--turn", TURN, "--metric", "task_completion", "--score", "down",
         "--dry-run"],
        capsys,
    )

    assert code == 0
    assert "already scored" not in err, (
        "a reviewer was warned they were duplicating a verdict nobody with this turn "
        "had given, which invites them not to file the one that was wanted"
    )


def test_the_already_scored_warning_still_fires_on_the_turns_own_verdict(log, capsys):
    path = log(_served_turn() + [_rating(OWNER)])

    code, _, err = _run(
        path,
        ["add", "--turn", TURN, "--metric", "task_completion", "--score", "down",
         "--dry-run"],
        capsys,
    )

    assert code == 0
    assert "already scored up on this turn" in err


def test_a_builders_own_annotation_files_under_the_turn_and_comes_straight_back(
        log, capsys, clean_store):
    """The half that has to survive the fix, and the reason it does.

    ``cmd_add`` resolves the turn's owner out of the log and binds it before recording,
    so a builder's verdict carries the same pair the turn does. Keying the display on
    the pair therefore costs legitimate builder attribution nothing — which is worth a
    test rather than a comment, because the cheap way to stop showing foreign ratings
    is to stop showing ratings that did not come from the turn's own traveller, and that
    would silently delete this entire path.
    """
    path = log(_served_turn())

    code, _, _ = _run(
        path,
        ["add", "--turn", TURN, "--metric", "task_completion", "--score", "down",
         "--comment", "recommended a flight to Lisbon that misses the stated constraint"],
        capsys,
    )
    assert code == 0

    code, out, _ = _run(path, ["list"], capsys)
    assert code == 0
    assert "task=down" in out, "a builder's own annotation did not come back"
    assert "1 turns in the log, 1 rated." in out
    assert "further annotation target" not in out

    code, out, _ = _run(path, ["list", "--unrated"], capsys)
    assert code == 1, "the turn a builder just annotated was offered again as unrated"
