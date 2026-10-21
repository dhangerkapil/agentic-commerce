"""Continuous evaluation: the machine's half of the judgement people make by hand.

A person rates a handful of turns. Everything else goes unscored, and "satisfaction was
88%" over eleven annotations out of four thousand turns is a sentence that should never
be said. This module scores the rest — the same metric, the same event shape, the same
trace — with ``actor="automated"`` so the two can be compared and never conflated.

## What licenses it

The output is not trustworthy because a judge produced it. It is trustworthy to exactly
the degree :func:`feedback.agreement` says it is: on turns carrying both a human and a
machine verdict, how often do they match. That number is computed from this module's
own output against real annotations and is printed every time it runs. A judge at 90%
can be left to score the turns nobody rated; a judge at 55% is generating confident
noise, and the honest response is to stop publishing its scores rather than to average
them in.

## Why there is no model here

The obvious implementation calls a model. This one does not, and the reason is a
property of the system rather than a shortcut.

The event log records what the agent *did* — stages, tool calls, guardrails, outcomes —
and deliberately not what was said. There is no transcript in storage either: the
``sessions`` container holds a TTL'd offer cache, not a conversation. That was a
retention decision and it is a good one, but it means a continuous evaluator reading
retained traces has no text to ground a judgement in. A model handed a list of tool
names and asked how happy the traveller was would return a fluent number with nothing
behind it, and that number would then be compared against real human verdicts as though
it were evidence.

So this judge scores what is actually retained: whether the turn did the thing its own
trace says it set out to do. Deterministic, free, instant, and reproducible from a file
in the repository — which are the properties something that runs on a schedule wants
anyway. Content-based scoring (groundedness, relevance, whether the itinerary is any
good) belongs in the evaluation harness, which replays a turn and therefore has the
reply in front of it; see ``evaluations/``.

## What it will not score

``itinerary_quality`` — an opinion about a trip plan, on a five-point scale. Nothing in
a trace distinguishes a good itinerary from a plausible one, and a rule that mapped tool
success onto a rating would be inventing the number it was asked to measure. The case is
even clearer than the per-turn metric: itinerary quality is *session*-scoped precisely
because it is a judgement about an accumulated plan, and this module can only see one
turn at a time. It is left to people, and the summary reports its base honestly instead.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from . import feedback, kpi, telemetry
from .tools import SEARCH_CAPABILITIES

#: The one metric a trace can honestly answer for. See the module docstring.
METRIC = "task_completion"

#: Guardrails that mean the traveller did not get what they asked for. A refusal can be
#: entirely correct and still be a task the turn did not complete — the two questions
#: are different, and the reason code below is what keeps them apart for whoever reads
#: the failures.
BLOCKING_GUARDRAILS = {
    "turn_exception",
    "input_rejected",
    "booking_refused",
    "confirmation_rejected",
    # Fires when an already-booked itinerary is presented for booking again. Blocking
    # for the same reason as the rest: the turn ended with nothing new booked. The
    # reason code says which kind of nothing, which is the part an operator needs.
    "confirmation_double_spend",
}

#: Business events that are positive evidence, strongest first. Used only to pick the
#: reason on a passing turn, so that "why did this pass" is answerable without opening
#: the trace.
#:
#: The ordering is a claim about how much of the traveller's journey the turn moved,
#: not about how much work it did. Editing an itinerary outranks presenting offers
#: because the traveller committed to something; answering a budget question outranks
#: nothing at all but leaves the trip where it was.
ACHIEVEMENTS = (
    ("booking_completed", "booking_completed"),
    ("booking_requested", "booking_reached"),
    ("itinerary_item_added", "itinerary_advanced"),
    ("itinerary_item_removed", "itinerary_advanced"),
    ("itinerary_created", "itinerary_advanced"),
    ("offers_presented", "results_presented"),
    ("budget_exceeded", "budget_answered"),
    ("budget_checked", "budget_answered"),
    ("preference_saved", "preference_recorded"),
)


# --------------------------------------------------------------------------------
# Reading a turn out of the log
# --------------------------------------------------------------------------------

def signals(turn_id: str, events: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Everything observable about one turn, and nothing that was said during it.

    The shape of this dict is the judge's entire input, which is the point of building
    it explicitly rather than letting the rules reach into the event list: what the
    judge can see is reviewable in one place, and it is visibly content-free.
    """
    rows = [e for e in events if e.get("turn_id") == turn_id]
    completed = next(
        (e for e in reversed(rows)
         if e.get("kind") == "business" and e.get("name") == "turn_completed"),
        None,
    )
    tools = [
        {
            "name": str(e.get("name") or ""),
            "capability": str(e.get("capability") or ""),
            "status": str(e.get("status") or "ok"),
            "error_code": str(e.get("error_code") or ""),
            # ``offers_returned`` where a tool has it, ``count`` otherwise. Both are
            # in the allow-list the tool wrapper forwards; neither is always present.
            "results": e.get("offers_returned", e.get("count")),
        }
        for e in rows if e.get("kind") == "tool"
    ]
    guardrails = [
        {"name": str(e.get("name") or ""), "action": str(e.get("action") or "")}
        for e in rows if e.get("kind") == "guardrail"
    ]
    business = [
        str(e.get("name") or "") for e in rows
        if e.get("kind") == "business" and e.get("name") not in ("turn_started", "turn_completed")
    ]
    trace_id, span_id = telemetry.trace_ids_in(events, turn_id)
    head = completed or (rows[-1] if rows else {})

    return {
        "turn_id": turn_id,
        "session_id": str(head.get("session_id") or ""),
        "user_id": str(head.get("user_id") or ""),
        "trace_id": trace_id,
        "span_id": span_id,
        "execution_mode": str(head.get("execution_mode") or "unknown"),
        "prompt_variant": str(head.get("prompt_variant") or ""),
        "complete": completed is not None,
        "failed": bool(completed and completed.get("failed")),
        "duration_ms": float((completed or {}).get("duration_ms") or 0.0),
        "total_tokens": int((completed or {}).get("total_tokens") or 0),
        "tools": tools,
        "tools_ok": sum(1 for t in tools if t["status"] == "ok"),
        "tools_failed": sum(1 for t in tools if t["status"] != "ok"),
        # A search that found nothing. Restricted to the capabilities whose job is to
        # return things — a zero from ``get_booking`` is a lookup miss the tool reports
        # properly, not a turn that came up empty.
        "empty_searches": [
            t["name"] for t in tools
            if t["capability"] in SEARCH_CAPABILITIES
            and t["status"] == "ok"
            and isinstance(t["results"], (int, float))
            and int(t["results"]) == 0
        ],
        "guardrails": guardrails,
        "business": business,
    }


def _blocking(sig: dict[str, Any]) -> str:
    for row in sig["guardrails"]:
        if row["name"] in BLOCKING_GUARDRAILS:
            return row["name"]
    return ""


def verdict(sig: dict[str, Any]) -> tuple[float, str, str]:
    """``(score, label, reason)`` for one turn, from its signals alone.

    First match wins, and the order is the order a person reading the trace would
    reach the same conclusion in: did it crash, was it refused, did the tools work, did
    they find anything, did anything happen.
    """
    if sig["failed"]:
        return 0.0, "fail", "turn_failed"

    blocked = _blocking(sig)
    if blocked:
        # Scored as a failure to *complete the task*, which is what the metric asks,
        # and not as a fault. A refusal that was right still left the traveller without
        # the thing they came for, and the reason code is what lets an operator
        # separate the two when reading the failures back.
        return 0.0, "fail", blocked

    if sig["tools"] and sig["tools_ok"] == 0:
        return 0.0, "fail", "every_tool_failed"

    if sig["empty_searches"] and not sig["business"]:
        # Empty-handed: every search the traveller asked for came back with nothing and
        # no other outcome was recorded. An empty result set is a legitimate answer —
        # see the tool layer, which refuses to raise for it — but a turn whose whole
        # observable output is "no flights on those dates" did not complete the
        # traveller's task.
        return 0.0, "fail", "no_results"

    for event, reason in ACHIEVEMENTS:
        if event in sig["business"]:
            return 1.0, "pass", reason

    if sig["tools_failed"]:
        # Some tools worked, some did not, and nothing was achieved. Not confident
        # enough to fail — the reply may well have been useful — but the reason records
        # that the pass is the weak kind.
        return 1.0, "pass", "partial_tool_failure"

    return 1.0, "pass", "turn_completed"


# --------------------------------------------------------------------------------
# Scoring a batch
# --------------------------------------------------------------------------------

def candidates(
    events: Sequence[dict[str, Any]],
    *,
    rescore: bool = False,
    only_rated: bool = False,
) -> list[str]:
    """Turn ids this run should score, oldest first.

    Already-scored turns are skipped by default. Annotations append and Foundry keeps
    every one, so re-running would not corrupt anything — but a scheduled job that
    doubles its own sample every hour makes ``machine_scores`` a count of how often the
    schedule fired rather than of how many turns were judged.
    """
    # Owner-keyed, like every other join on an annotated turn id. ``only_rated`` is the
    # mode that lets a person's thumbs-down decide what the judge spends money scoring,
    # so a rating naming a turn the rater never had would otherwise steer this run onto
    # somebody else's conversation. The id alone is what leaves here, because ids are
    # unique per turn; the pair is only how membership is decided.
    complete = [
        (str(e.get("user_id") or ""), str(e.get("turn_id") or "")) for e in events
        if e.get("kind") == "business" and e.get("name") == "turn_completed"
    ]
    scored = {
        (str(r.get("user_id") or ""), str(r.get("annotated_turn_id") or ""))
        for r in feedback.machine_scores(events)
        if r.get("name") == METRIC
    }
    rated = {
        (str(r.get("user_id") or ""), str(r.get("annotated_turn_id") or ""))
        for r in feedback.annotations(events)
    }

    out: list[str] = []
    seen: set[str] = set()
    for key in complete:
        turn = key[1]
        if not turn or turn in seen:
            continue
        seen.add(turn)
        if only_rated and key not in rated:
            continue
        if key in scored and not rescore:
            continue
        out.append(turn)
    return out


async def score_turn(turn_id: str, events: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Score one turn and emit the annotation onto its own trace."""
    sig = signals(turn_id, events)
    score, label, reason = verdict(sig)

    # The mode and the session belong to the turn being judged, not to this process.
    # A nightly job running offline that stamped ``offline`` on a live production turn
    # would put the single largest confound in this dataset on the wrong side of it.
    telemetry.set_execution_mode(sig["execution_mode"])
    telemetry.bind_session(sig["session_id"], sig["user_id"], turn_id)

    record = telemetry.human_evaluation(
        metric=METRIC,
        score=score,
        scale="boolean",
        # A reason code, not prose. It is a closed vocabulary so it can be grouped,
        # counted and compared between runs — which free text cannot be.
        explanation=reason,
        trace_id=sig["trace_id"],
        span_id=sig["span_id"],
        actor="automated",
        conversation_id=sig["session_id"],
        evaluation_id=f"auto-{turn_id}-{METRIC}",
        tags={
            "prompt_variant": sig["prompt_variant"],
            "execution_mode": sig["execution_mode"],
            "judge": "trace_rules_v1",
        },
    )
    return {
        "turn_id": turn_id,
        "score": score,
        "label": label,
        "reason": reason,
        "correlated": bool(record["correlated"]),
        "trace_id": sig["trace_id"],
        "execution_mode": sig["execution_mode"],
    }


async def run(
    events: Sequence[dict[str, Any]],
    *,
    limit: int = 500,
    rescore: bool = False,
    only_rated: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Score every unjudged turn, then report how far it agreed with the people.

    Nothing here is persisted to the store. A human annotation is expensive and cannot
    be regenerated; a machine score can be recomputed from the same log by running this
    again, so it lives in the trace and the event log and nowhere else.
    """
    turns = candidates(events, rescore=rescore, only_rated=only_rated)[:limit]

    if dry_run:
        rows = []
        for turn in turns:
            sig = signals(turn, events)
            score, label, reason = verdict(sig)
            rows.append({"turn_id": turn, "label": label, "reason": reason,
                         "correlated": bool(sig["trace_id"] and sig["span_id"])})
        return {"scored": 0, "would_score": len(rows), "results": rows, "agreement": {}}

    telemetry.configure()
    results = [await score_turn(turn, events) for turn in turns]
    telemetry.flush()

    # Agreement is measured over the combined stream — the log as it was, plus what
    # this run just emitted — because the machine scores that pair with the existing
    # human ones are precisely the ones that did not exist a moment ago.
    combined = list(events) + [
        r for r in telemetry._recent if r.get("kind") == "feedback" and r.get("actor") == "automated"
    ]
    return {
        "scored": len(results),
        "skipped": len(candidates(events, rescore=False)) - len(turns),
        "passed": sum(1 for r in results if r["label"] == "pass"),
        "failed": sum(1 for r in results if r["label"] == "fail"),
        "uncorrelated": sum(1 for r in results if not r["correlated"]),
        "by_reason": _count(r["reason"] for r in results),
        "results": results,
        "agreement": feedback.agreement(combined),
        "disagreements": _disagreements(combined),
    }


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for value in values:
        out[value] = out.get(value, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _disagreements(events: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turns where the judge and a person reached opposite verdicts.

    The most useful output in this module. A false pass is a defect the automated score
    would have hidden; a false fail is a rule that is too strict and will manufacture
    regression cases nobody wanted. Both are how the judge gets better, and neither is
    visible in an agreement percentage.
    """
    # Owner-keyed, like ``candidates`` above and every join in ``feedback``. Each row
    # here reads as "a person and the judge reached opposite verdicts about this turn",
    # and it is acted on: a false pass becomes a rule the judge is missing, a false fail
    # a rule to relax. Paired on the turn id alone, a rating naming a turn its rater
    # never had disagreed with whoever actually had it, and the judge would then have
    # been tuned against a verdict nobody gave it.
    human = {
        (str(r.get("user_id") or ""), str(r.get("annotated_turn_id") or "")): r
        for r in feedback.annotations(events)
        if r.get("name") == METRIC and r.get("annotated_turn_id")
    }
    machine = {
        (str(r.get("user_id") or ""), str(r.get("annotated_turn_id") or "")): r
        for r in feedback.machine_scores(events)
        if r.get("name") == METRIC and r.get("annotated_turn_id")
    }
    out = []
    for key in sorted(set(human) & set(machine)):
        if human[key].get("label") == machine[key].get("label"):
            continue
        out.append({
            # The id alone leaves here; the pair was only how membership was decided.
            "turn_id": key[1],
            "human": human[key].get("label"),
            "human_source": human[key].get("source"),
            "human_comment": human[key].get("explanation", ""),
            "machine": machine[key].get("label"),
            "machine_reason": machine[key].get("explanation", ""),
            "trace_id": human[key].get("trace_id", ""),
        })
    return out


# --------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------

def render(data: dict[str, Any]) -> str:
    lines = [
        f"scored {data['scored']} turns "
        f"({data['passed']} pass, {data['failed']} fail)",
    ]
    if data.get("uncorrelated"):
        lines.append(
            f"{data['uncorrelated']} could not be attached to a trace — scored anyway"
        )
    if data.get("by_reason"):
        lines.append("")
        lines.append("reasons:")
        lines += [f"  {reason:<24} {count:>4}" for reason, count in data["by_reason"].items()]

    pact = data.get("agreement") or {}
    lines.append("")
    if not pact.get("compared"):
        lines.append(
            "agreement: not measurable — no turn carries both a human and a machine "
            "score. Rate some turns and run again; until then these scores are "
            "unvalidated."
        )
    else:
        lines.append(
            f"agreement: {pact['agreement_pct']}% over {pact['compared']} "
            f"turn{'' if pact['compared'] == 1 else 's'} scored both ways"
        )
        if pact.get("note"):
            lines.append(f"  ({pact['note']})")

    if data.get("disagreements"):
        lines.append("")
        lines.append("disagreements — where the judge needs work:")
        for row in data["disagreements"]:
            lines.append(
                f"  {row['turn_id']}  human={row['human']:<4} machine={row['machine']:<4} "
                f"({row['machine_reason']})"
            )
            if row.get("human_comment"):
                lines.append(f"      they said: {row['human_comment'][:100]}")
    return "\n".join(lines)


# --------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m travel_concierge.judge",
        description=(
            "Score finished turns automatically and report how far the judge agrees "
            "with the people who rated the same turns by hand."
        ),
    )
    parser.add_argument("--events", help="Path to a *-events.jsonl file. Defaults to this solution's log.")
    parser.add_argument("--since", help="ISO-8601 cutoff.")
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--rescore", action="store_true", help="Re-score turns already judged.")
    parser.add_argument(
        "--only-rated", action="store_true",
        help="Only turns a person has already judged — the fastest way to measure agreement.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show the verdicts and emit nothing.")
    parser.add_argument("--json", dest="json_out", help="Write the full result here.")
    args = parser.parse_args(argv)

    since = None
    if args.since:
        try:
            since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
        except ValueError:
            print(f"--since is not ISO-8601: {args.since!r}", file=sys.stderr)
            return 2

    if args.events:
        # Same file in and out, for the same reason the annotation CLI does it: a score
        # written to a different log than the one it was computed from can never be
        # compared against the human verdict it is supposed to be validated by.
        telemetry.use_event_log(args.events)

    events = kpi.load_events(args.events, since=since)
    if not events:
        print("No events to score.", file=sys.stderr)
        return 1

    data = asyncio.run(run(
        events,
        limit=args.limit,
        rescore=args.rescore,
        only_rated=args.only_rated,
        dry_run=args.dry_run,
    ))

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")

    if args.dry_run:
        for row in data["results"]:
            print(f"{row['turn_id']}  {row['label']:<4} {row['reason']}"
                  + ("" if row["correlated"] else "  (no trace)"))
        print(f"\nwould score {data['would_score']} turns; nothing emitted")
        return 0

    if data["scored"] == 0:
        print(
            "Every turn in this window has already been scored. Use --rescore to "
            "judge them again.",
            file=sys.stderr,
        )
        return 1

    print(render(data))
    return 0


__all__ = [
    "ACHIEVEMENTS",
    "BLOCKING_GUARDRAILS",
    "METRIC",
    "candidates",
    "render",
    "run",
    "score_turn",
    "signals",
    "verdict",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
