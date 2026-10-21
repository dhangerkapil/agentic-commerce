"""Annotate a finished turn from the command line — the *builder* half of the loop.

Foundry recognises two people who can judge an agent turn. A **traveller** reacts to
their own trip and clicks a thumb in the app; that path lives in the API and the
web UI. A **builder** is somebody on the team reading a trace they went looking for,
and that is this script. The two are kept apart under
``microsoft.gen_ai.human_evaluation.source`` all the way through, because pooling them
produces a satisfaction number that is neither: a builder's thumbs-down is a bug report
filed against a turn chosen *because* it looked wrong, and averaging it with customer
sentiment understates satisfaction and overstates defect rate in one move.

Two ways to name the turn:

``--turn <id>``
    The normal case. The trace and root-span ids are read out of this solution's event
    log, so a reviewer only ever types the short id they can see in ``list`` output, a
    KPI report or a browser footer.

``--trace <32 hex> --span <16 hex>``
    For a trace found in the portal on a run this machine has no event log for — a
    deployed environment, a colleague's session. Nothing is resolved locally and the
    ids are taken at face value, which is safe here and would not be safe over HTTP:
    this script runs with an operator's own credentials, and the API endpoint runs with
    whatever a browser sent it.

Examples::

    python scripts/annotate.py list --limit 15
    python scripts/annotate.py add --turn 76c29a6e5feb --score down \\
        --comment "priced a 6-night stay against a 4-night trip, ignored the return date"
    python scripts/annotate.py add --turn 76c29a6e5feb --metric itinerary_quality --score 4
    python scripts/annotate.py add --trace 89235891d99f7399802dd391a7b9ea1f \\
        --span 1a2b3c4d5e6f7081 --score up
    python scripts/annotate.py summary
    python scripts/annotate.py export --out evaluations/datasets/ac-travel-regressions.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from travel_concierge import feedback, kpi, store, telemetry  # noqa: E402
from travel_concierge.config import settings  # noqa: E402

#: Words a person actually types for a thumb, mapped onto the boolean scale. The scale
#: itself is 0.0/1.0 and stays that way on the wire; this is only the keyboard.
VERDICTS = {
    "up": 1.0, "yes": 1.0, "pass": 1.0, "good": 1.0, "+": 1.0,
    "down": 0.0, "no": 0.0, "fail": 0.0, "bad": 0.0, "-": 0.0,
}


# --------------------------------------------------------------------------------
# Reading the log
# --------------------------------------------------------------------------------

def _turns(events: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Every turn the log knows about, keyed by id, oldest first.

    Built from ``turn_completed`` rather than from the first event carrying a turn id,
    so a turn that crashed halfway and never completed is absent. That is deliberate:
    an incomplete turn has no outcome to judge, and offering one for annotation invites
    a thumbs-down that duplicates an error already recorded as an error.
    """
    out: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "business" or event.get("name") != "turn_completed":
            continue
        turn = str(event.get("turn_id") or "")
        if turn:
            out[turn] = event
    return out


def _resolve(turn_id: str, events: Sequence[dict[str, Any]]) -> tuple[str, str, dict[str, Any]]:
    """``(trace_id, span_id, turn_record)`` for a turn id, from the log on disk."""
    record = _turns(events).get(turn_id)
    if record is None:
        # Fall back to any record at all carrying the id. A turn whose ``turn_completed``
        # event is missing is unusual rather than impossible — an abandoned stream, a
        # process killed mid-turn — and a reviewer who has the id in front of them
        # should not be told it does not exist.
        for event in reversed(events):
            if event.get("turn_id") == turn_id:
                record = event
                break
    if record is None:
        return "", "", {}
    trace_id, span_id = telemetry.trace_ids_in(events, turn_id)
    return trace_id, span_id, record


def _existing(events: Sequence[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Annotations already recorded, grouped by the owner *and* turn they judge.

    Keyed on the pair rather than the turn. Access is not the question here — this
    script runs as an operator who legitimately reads every owner's turns, and it is
    meant to. The question is whether a rating somebody filed against a turn they never
    had gets *presented as a rating of that turn*, and matched on the turn alone it did:
    the row appeared in that turn's ``rated`` column, removed it from ``--unrated``, and
    counted in the "N rated" line under somebody else's name.

    Legitimate builder and machine annotations are unaffected. ``cmd_add`` files them
    under the turn's own owner (see ``owner`` there), so they carry the same pair the
    turn does and still associate.
    """
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in feedback.annotations(events):
        turn = str(row.get("annotated_turn_id") or "")
        if turn:
            out.setdefault((str(row.get("user_id") or ""), turn), []).append(row)
    return out


def _mark_key(turn: str, record: dict[str, Any]) -> tuple[str, str]:
    """The key a turn's own annotations sit under in :func:`_existing`."""
    return str(record.get("user_id") or ""), turn


# --------------------------------------------------------------------------------
# list
# --------------------------------------------------------------------------------

def cmd_list(args: argparse.Namespace) -> int:
    events = kpi.load_events(args.events)
    turns = _turns(events)
    annotated = _existing(events)

    rows = list(turns.items())
    if args.unrated:
        rows = [(t, r) for t, r in rows if _mark_key(t, r) not in annotated]
    if args.session:
        rows = [(t, r) for t, r in rows if r.get("session_id") == args.session]
    rows = rows[-args.limit:]

    if not rows:
        print(
            "No turns in the event log"
            + (f" at {args.events}" if args.events else "")
            + ". Run the agent first, or point --events at a log that has some.",
            file=sys.stderr,
        )
        return 1

    print(f"{'when':<9} {'turn':<14} {'session':<16} {'mode':<8} "
          f"{'tools':>5} {'ms':>7}  {'rated':<24} trace")
    for turn, record in rows:
        marks = annotated.get(_mark_key(turn, record), [])
        rated = ", ".join(
            f"{_short_metric(m.get('name'))}={_verdict(m)}" for m in marks
        ) or "—"
        when = str(record.get("ts") or "")[11:19]
        trace, _ = telemetry.trace_ids_in(events, turn)
        print(
            f"{when:<9} {turn:<14} {str(record.get('session_id') or '')[:16]:<16} "
            f"{str(record.get('execution_mode') or '?'):<8} "
            f"{int(record.get('tool_calls') or 0):>5} "
            f"{float(record.get('duration_ms') or 0):>7.0f}  "
            f"{rated:<24} {trace[:16] or '(not exported)'}"
            + ("  FAILED" if record.get("failed") else "")
        )

    print()
    # Intersected for the same reason ``feedback.summary`` intersects: annotations can
    # name turns this log does not contain, and "3 turns, 4 rated" is the kind of line
    # that makes a reader stop trusting the rest of the output. On the pair, so that a
    # rating filed against a turn its rater never had is counted as unmatched rather
    # than added to this log's tally under somebody else's name.
    turn_keys = {_mark_key(t, r) for t, r in turns.items()}
    rated_here = set(annotated) & turn_keys
    print(f"{len(turns)} turns in the log, {len(rated_here)} rated.")
    elsewhere = len(set(annotated) - turn_keys)
    if elsewhere:
        print(
            f"{elsewhere} further annotation target"
            f"{'' if elsewhere == 1 else 's'} not matched here — a turn from another "
            "run, a portal trace annotated directly, or a rating filed against a turn "
            "this log holds under a different owner."
        )
    return 0


def _short_metric(name: Any) -> str:
    """``itinerary_quality`` → ``itinerar``, so the column stays one line wide.

    The first word only. The rubric is a closed set of two and the two first words do
    not collide, so the truncation is lossless in practice. Keeping the whole name by
    truncating each word instead produced ``tas_com``, which is not a thing anybody can
    read back to a metric.
    """
    return str(name or "?").split("_")[0][:8]


def _verdict(row: dict[str, Any]) -> str:
    if row.get("scale") == "boolean":
        return "up" if row.get("label") == "pass" else "down"
    return f"{row.get('score')}"


# --------------------------------------------------------------------------------
# add
# --------------------------------------------------------------------------------

def _parse_score(raw: str, scale: str) -> float:
    """Turn what somebody typed into a score on ``scale``.

    Words are only accepted on the boolean scale. ``--score pass`` on a five-point
    question has no defensible reading — is a pass a 3 or a 5? — and guessing would put
    a number nobody chose into the satisfaction average.
    """
    text = raw.strip().lower()
    if text in VERDICTS:
        if scale != "boolean":
            raise ValueError(
                f"--score {raw!r} is a thumb, and this metric is scored on the "
                f"{scale!r} scale. Give a number instead."
            )
        return VERDICTS[text]
    try:
        return float(text)
    except ValueError as exc:
        raise ValueError(
            f"--score {raw!r} is neither a number nor one of {sorted(VERDICTS)}"
        ) from exc


async def _add(args: argparse.Namespace) -> int:
    spec = feedback.metric(args.metric)
    try:
        score = _parse_score(args.score, spec.scale)
    except ValueError as exc:
        # A mistyped flag, not a fault. A stack trace here teaches a reviewer that the
        # tool is fragile, which is the fastest way to stop them using it.
        print(str(exc), file=sys.stderr)
        return 2

    events = kpi.load_events(args.events)
    turn_id = args.turn
    trace_id, span_id = args.trace, args.span
    record: dict[str, Any] = {}

    if turn_id:
        trace_id, span_id, record = _resolve(turn_id, events)
        if not record:
            print(
                f"turn {turn_id!r} is not in the event log. It will still be recorded, "
                "and it will not be attached to a trace — pass --trace/--span if you "
                "have them from the portal.",
                file=sys.stderr,
            )
        elif not (trace_id and span_id):
            print(
                f"turn {turn_id!r} ran without an exporter, so it has no trace to "
                "annotate. The score is recorded; the portal drill-down is not.",
                file=sys.stderr,
            )
    elif not trace_id:
        print("give either --turn, or --trace with --span", file=sys.stderr)
        return 2
    else:
        # Annotating a portal trace with no local record. The turn id is synthesised
        # from the span so the annotation still groups with any later one against the
        # same span, and is visibly not a turn id this system issued.
        turn_id = f"trace:{span_id or trace_id}"[:32]

    # Both of these describe the turn being judged, not the process doing the judging.
    # A builder annotating a live production turn from a laptop running offline would
    # otherwise stamp ``offline`` on it, and the mode is the single largest confound in
    # this data — see ``feedback._mode``.
    telemetry.set_execution_mode(str(record.get("execution_mode") or "unknown"))
    owner = str(record.get("user_id") or "") or _builder(args)
    session_id = args.session or str(record.get("session_id") or "")

    # The annotation belongs to the turn, and the turn is partitioned under its traveller.
    # Filing a builder's verdict anywhere else would make "everything recorded about
    # this conversation" a cross-partition fan-out. The write is legitimate because
    # this script runs as an operator; the same write from the HTTP surface would not
    # be, which is why that endpoint cannot choose a partition at all.
    store.set_current_user(owner)
    telemetry.bind_session(session_id, owner, turn_id)

    already = [
        row for row in _existing(events).get((owner, turn_id), [])
        if row.get("name") == spec.name
    ]
    if already and not args.again:
        # A warning and not a refusal. Annotations append and Foundry keeps the
        # history, so a reviewer revising their verdict is a supported act and the
        # sequence is the interesting part. What deserves a word is the accidental
        # double-enter, which looks identical until you read the count.
        last = already[-1]
        print(
            f"note: {spec.name} was already scored {_verdict(last)} on this turn "
            f"at {str(last.get('ts') or '')[:19]}. Appending a second annotation "
            "(--again silences this).",
            file=sys.stderr,
        )

    if args.dry_run:
        # Sanitised through the same helper the real path uses rather than echoed back.
        # A dry run that prints the comment as typed answers "did the flag parse", when
        # the question a reviewer is actually asking is "what will end up in the trace"
        # — and those two differ exactly when the text trips a guardrail, which is the
        # one case worth a dry run. It also means an over-length comment fails here
        # instead of after the annotation has been written.
        preview, findings = args.comment, []
        if args.comment:
            try:
                preview, findings = feedback._clean_comment(args.comment)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 2
        print(json.dumps({
            "would_record": {
                "metric": spec.name, "scale": spec.scale, "score": score,
                "turn_id": turn_id, "trace_id": trace_id, "span_id": span_id,
                "session_id": session_id, "source": "builder",
                "execution_mode": telemetry.execution_mode(),
                "comment": preview,
                "comment_findings": findings,
            }
        }, indent=2))
        return 0

    # Configured before the emit and flushed after it. A CLI is the one caller that
    # reliably exits before the batching exporter's next tick, so an annotation that is
    # correct in every other respect is dropped on the way out unless both happen.
    telemetry.configure()
    try:
        receipt = await feedback.record(
            metric_name=spec.name,
            score=score,
            turn_id=turn_id,
            session_id=session_id,
            comment=args.comment,
            source="builder",
            trace_id=trace_id,
            span_id=span_id,
            annotator=_builder(args),
            # Stated, because this is the one caller allowed to name a turn it does not
            # own. The owner was resolved out of the log a few lines up and bound before
            # this call, so the annotation is filed under the turn's traveller rather than
            # under the reviewer -- which is what keeps the owner-keyed joins in
            # ``feedback`` pairing it with the right turn. It also covers the
            # ``--trace``/``--span`` form, whose synthesised turn id is in no log and
            # would otherwise be dropped as unverifiable.
            target_owned=True,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        telemetry.flush()
        await store.close()

    print(json.dumps(receipt, indent=2))
    if not receipt["correlated"]:
        print(
            "recorded without trace correlation — it counts in the satisfaction "
            "numbers and cannot be clicked through to in the portal.",
            file=sys.stderr,
        )
    return 0


def _builder(args: argparse.Namespace) -> str:
    """Who is annotating. Hashed downstream; never stored as typed.

    Defaults to the OS user so that two reviewers on two machines produce two stable
    pseudonymous ids without anybody having to remember a flag — which is the whole
    difference between "three reviewers agreed" and "there were three annotations".
    """
    if args.by:
        return args.by
    try:
        return os.environ.get("AC_ANNOTATOR") or getpass.getuser()
    except Exception:  # noqa: BLE001 — getuser() raises on a stripped container
        return "builder"


# --------------------------------------------------------------------------------
# summary / export
# --------------------------------------------------------------------------------

def cmd_summary(args: argparse.Namespace) -> int:
    events = kpi.load_events(args.events, since=_since(args))
    data = feedback.summary(events)
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    if data["responses"] == 0:
        print("No annotations in this window.", file=sys.stderr)
        return 1
    print(json.dumps(data, indent=2, default=str))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Write the rejected turns out as an evaluation dataset.

    This is the handoff that makes the loop a loop rather than a dashboard: every turn
    a person marked as failing becomes a row the evaluation harness replays, so the
    regression suite grows from what people actually disliked instead of from what
    whoever wrote the fixtures imagined they would dislike.
    """
    events = kpi.load_events(args.events, since=_since(args))
    rows = feedback.regressions(events, limit=args.limit)
    if not rows:
        print(
            "No rejected turns in this window — nothing to regress against yet.",
            file=sys.stderr,
        )
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    print(f"{len(rows)} rejected turns → {out}")
    ranked = feedback.priorities(events)
    if ranked:
        print("\nover-represented in rejected turns:")
        print(f"  {'tool':<22} {'rejected':>9} {'accepted':>9} {'gap':>7}")
        for row in ranked:
            accepted = row["accepted_share_pct"]
            print(
                f"  {row['tool']:<22} {row['rejected_share_pct']:>8.1f}% "
                f"{(f'{accepted:.1f}%' if accepted is not None else '—'):>9} "
                f"{row['over_represented']:>+6.1f}"
            )
        print(
            "\nSuspects, not causes: a tool that runs in most turns will lead this "
            "table whatever it did."
        )
    return 0


def _since(args: argparse.Namespace) -> datetime | None:
    if not getattr(args, "since", None):
        return None
    return datetime.fromisoformat(args.since.replace("Z", "+00:00"))


# --------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    cfg = settings()
    parser = argparse.ArgumentParser(
        prog="python scripts/annotate.py",
        description=(
            "Record and read builder annotations on "
            f"{cfg.solution_title} turns. Annotations append; nothing is overwritten."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--events", help="Path to a *-events.jsonl file. Defaults to this solution's log.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="Recent turns, with whatever has already been said about them.")
    p_list.add_argument("--limit", type=int, default=25)
    p_list.add_argument("--session", default="", help="Only turns from this session.")
    p_list.add_argument("--unrated", action="store_true", help="Only turns nobody has judged yet.")
    p_list.set_defaults(func=cmd_list)

    p_add = sub.add_parser("add", help="Annotate one turn as a builder.")
    p_add.add_argument("--turn", default="", help="Turn id, as shown by `list`.")
    p_add.add_argument("--trace", default="", help="32-hex trace id, for a turn this machine has no log for.")
    p_add.add_argument("--span", default="", help="16-hex root span id, required with --trace.")
    p_add.add_argument(
        "--metric", default="task_completion",
        choices=sorted(feedback.METRICS),
        help="What is being judged.",
    )
    p_add.add_argument(
        "--score", required=True,
        help="A number on the metric's scale, or one of " + ", ".join(sorted(VERDICTS)) + " for a thumb.",
    )
    p_add.add_argument("--comment", default="", help="Why. Sanitised before it is recorded.")
    p_add.add_argument("--session", default="", help="Override the session the annotation groups under.")
    p_add.add_argument("--by", default="", help="Who is annotating. Hashed; defaults to the OS user.")
    p_add.add_argument("--again", action="store_true", help="Suppress the already-rated warning.")
    p_add.add_argument("--dry-run", action="store_true", help="Show what would be recorded and stop.")
    p_add.set_defaults(func=lambda a: asyncio.run(_add(a)))

    p_sum = sub.add_parser("summary", help="Satisfaction over the log, by metric, source and prompt variant.")
    p_sum.add_argument("--since", help="ISO-8601 cutoff.")
    p_sum.add_argument("--json", dest="json_out", help="Also write the summary here.")
    p_sum.set_defaults(func=cmd_summary)

    p_exp = sub.add_parser("export", help="Write rejected turns out as an evaluation dataset.")
    p_exp.add_argument("--out", default="evaluations/datasets/ac-travel-regressions.jsonl")
    p_exp.add_argument("--since", help="ISO-8601 cutoff.")
    p_exp.add_argument("--limit", type=int, default=200)
    p_exp.set_defaults(func=cmd_export)

    args = parser.parse_args(argv)
    if args.events:
        # Read and write the same file. Without this, `--events` steers only the read
        # and the annotation goes to the default log — so `list` would keep reporting
        # the turn as unrated no matter how many times somebody rated it.
        telemetry.use_event_log(args.events)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
