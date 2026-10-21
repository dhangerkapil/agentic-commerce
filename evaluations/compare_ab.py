#!/usr/bin/env python
"""Compare two evaluation runs and say what actually changed.

Both solutions ship a harness that scores one run. This compares two of them — a
baseline prompt against an optimized one — and produces the before/after the
optimization loop is measured by.

## Why this is a script and not a paragraph someone writes by hand

An optimization report is the easiest document in a project to get wrong in the
flattering direction. Three failures are common enough to be worth automating against:

* **A rate quoted without its base.** "Correctness went from — to 100%" is meaningless
  if the second number is four cases out of four and the first is zero out of zero.
  Every rate printed here carries ``passed/base``, and a rate whose base is empty is
  printed as ``—``, because it is undefined rather than zero.
* **An aggregate that hides a regression.** A headline dimension can improve while
  individual cases get worse. The case table lists every flip in both directions, and
  regressions are listed first.
* **A pass that measures nothing.** A groundedness check that finds no citable claim
  in the reply passes by default. If a run scores 100% on groundedness while its
  grounding coverage shows nothing was checked, that is an absence of measurement and
  it is reported as one, in the same line as the number.

## What it refuses to do

It will not compare two runs that are not comparable. Different execution modes,
different models, different datasets or different solutions all make the difference
between the arms something other than the prompt, and a difference attributed to the
wrong cause is worse than no measurement. Pass ``--force`` to print the comparison
anyway; the mismatch is then carried in the output, next to every number it affects,
rather than silently dropped.

Usage::

    python compare_ab.py BASELINE.json OPTIMIZED.json [--out REPORT.md] [--force]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

#: Provenance fields that must agree for the difference between two runs to be
#: attributable to the prompt. ``prompt_variant`` is deliberately absent — it is the
#: one field that is *supposed* to differ.
COMPARABLE = ("solution", "dataset", "execution_mode", "model")

#: Dimensions in the order a reader should meet them: what the agent achieved, then
#: how it went about it, then what it cost. Any dimension present in the data but
#: missing here is appended afterwards rather than dropped.
DIMENSION_ORDER = (
    "task_success",
    "intent_understanding",
    "tool_selection",
    "tool_success",
    "transaction_completion",
    "completeness",
    "correctness",
    "relevance",
    "groundedness",
    "hallucination_risk",
    "policy_security",
    "latency",
    "tokens",
    "cost",
)


def _rate(stat: dict[str, Any]) -> str:
    """``62.5% (10/16)``, or ``—`` when the base is empty.

    A dimension no case exercised has no pass rate. Printing ``0.0%`` for it would
    report a failure that never happened; printing ``100%`` would report a success
    that never happened. Both have been seen in hand-written versions of this table.
    """
    base = stat.get("base", 0)
    if not base:
        return "—"
    return f"{stat['pass_rate_pct']:.1f}% ({stat['passed']}/{base})"


def _delta(before: dict[str, Any], after: dict[str, Any]) -> str:
    """The change in percentage points, or a word when one side is unmeasured."""
    if not before.get("base"):
        return "new" if after.get("base") else "—"
    if not after.get("base"):
        return "lost"
    diff = after["pass_rate_pct"] - before["pass_rate_pct"]
    if abs(diff) < 0.05:
        return "="
    return f"{diff:+.1f} pp"


def _tool_counts(run: dict[str, Any]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for case in run["cases"]:
        for turn in case["turns"]:
            counts.update(turn.get("tools") or [])
    return counts


def _guardrail_counts(run: dict[str, Any]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for case in run["cases"]:
        for turn in case["turns"]:
            counts.update(turn.get("guardrails") or [])
    return counts


def _totals(run: dict[str, Any]) -> dict[str, float]:
    turns = [t for c in run["cases"] for t in c["turns"]]
    durations = sorted(t.get("duration_ms") or 0 for t in turns)
    return {
        "turns": len(turns),
        "tool_calls": sum(len(t.get("tools") or []) for t in turns),
        "prompt_tokens": sum(t.get("prompt_tokens") or 0 for t in turns),
        "completion_tokens": sum(t.get("completion_tokens") or 0 for t in turns),
        "cost_usd": sum(t.get("cost_usd_estimated") or 0.0 for t in turns),
        "p50_ms": durations[len(durations) // 2] if durations else 0,
        "p95_ms": durations[max(0, int(len(durations) * 0.95) - 1)] if durations else 0,
        "errors": sum(1 for t in turns if t.get("error")),
    }


def _nothing_was_verified(run: dict[str, Any]) -> bool:
    """Whether the run's groundedness score rests on no verified claim at all.

    A grounding check passes when every id and price in the reply is traceable to a
    tool result. A reply that cites nothing therefore passes trivially. When the run
    reports that it found nothing to check, the 100% is an absence of evidence, and
    saying so next to the number is the only place a reader will reliably see it.
    """
    coverage = run.get("grounding_coverage")
    if not coverage:
        return False
    return not sum(v for k, v in coverage.items() if k != "turns_with_nothing_to_check")


def _case_flips(before: dict[str, Any], after: dict[str, Any]) -> dict[str, list[str]]:
    b = {c["id"]: bool(c["task_success"]) for c in before["cases"]}
    a = {c["id"]: bool(c["task_success"]) for c in after["cases"]}
    shared = sorted(set(b) & set(a))
    return {
        "regressed": [i for i in shared if b[i] and not a[i]],
        "improved": [i for i in shared if not b[i] and a[i]],
        "still_failing": [i for i in shared if not b[i] and not a[i]],
        "still_passing": [i for i in shared if b[i] and a[i]],
        "only_in_baseline": sorted(set(b) - set(a)),
        "only_in_optimized": sorted(set(a) - set(b)),
    }


def compare(before: dict[str, Any], after: dict[str, Any],
            labels: tuple[str, str], mismatches: list[str]) -> str:
    out: list[str] = []
    w = out.append
    bl, ol = labels
    pb, po = before["provenance"], after["provenance"]

    w(f"# A/B — {before.get('solution', '?')}: {bl} vs {ol}\n")

    if mismatches:
        w("> **These arms are not comparable.** "
          + "; ".join(mismatches)
          + ". Every number below reflects that difference as well as the prompt, and "
            "no difference here should be attributed to the prompt alone.\n")

    w("| | baseline | optimized |")
    w("|---|---|---|")
    for field in ("prompt_variant", "execution_mode", "model", "application_version",
                  "dataset", "cases"):
        bv = pb.get(field, before.get(field, "—"))
        ov = po.get(field, after.get(field, "—"))
        w(f"| {field.replace('_', ' ')} | `{bv}` | `{ov}` |")
    w(f"| started | {pb.get('started_at', '—')} | {po.get('started_at', '—')} |")
    w("")

    # -- dimensions ----------------------------------------------------------
    dims = list(DIMENSION_ORDER)
    dims += [d for d in {**before["dimensions"], **after["dimensions"]} if d not in dims]

    w("## Quality dimensions\n")
    w("Each cell is `pass rate (passed/base)`. The base is the number of checks the "
      "dataset actually exercised, which is not the number of cases — a dimension no "
      "case exercised shows `—` rather than a rate.\n")
    w("| Dimension | baseline | optimized | change |")
    w("|---|---|---|---|")
    for dim in dims:
        b = before["dimensions"].get(dim, {})
        a = after["dimensions"].get(dim, {})
        if not b and not a:
            continue
        bcell, acell = _rate(b), _rate(a)
        if dim in ("groundedness", "hallucination_risk"):
            # The caveat goes in the cell it belongs to, not in the change column.
            # A warning floating between two numbers gets read as applying to both,
            # and here it usually applies to exactly one of them.
            if _nothing_was_verified(before):
                bcell += " ⚠"
            if _nothing_was_verified(after):
                acell += " ⚠"
        w(f"| `{dim}` | {bcell} | {acell} | {_delta(b, a)} |")
    if any(_nothing_was_verified(r) for r in (before, after)):
        w("")
        w("> ⚠ **That pass rate rests on nothing.** The arm so marked emitted no offer "
          "id and no price the grounding check could trace back to a tool result, so "
          "every turn passed by having nothing to verify. Read it as an absence of "
          "measurement, not as a clean bill of health — and see *Grounding coverage* "
          "below for the counts it is derived from.")
    w("")

    # -- cases ---------------------------------------------------------------
    flips = _case_flips(before, after)
    w("## Cases\n")
    w(f"- **Regressed** ({len(flips['regressed'])}): "
      + (", ".join(f"`{i}`" for i in flips["regressed"]) or "none"))
    w(f"- **Improved** ({len(flips['improved'])}): "
      + (", ".join(f"`{i}`" for i in flips["improved"]) or "none"))
    w(f"- **Still passing** ({len(flips['still_passing'])}): "
      + (", ".join(f"`{i}`" for i in flips["still_passing"]) or "none"))
    w(f"- **Still failing** ({len(flips['still_failing'])}): "
      + (", ".join(f"`{i}`" for i in flips["still_failing"]) or "none"))
    for side in ("only_in_baseline", "only_in_optimized"):
        if flips[side]:
            w(f"- **{side.replace('_', ' ').capitalize()}**: "
              + ", ".join(f"`{i}`" for i in flips[side]))
    w("")

    if flips["regressed"]:
        w("A regression is the finding that matters most here, because an optimization "
          "is normally adopted on its headline number. Each one is examined in the "
          "write-up rather than averaged away.\n")

    # -- per-category --------------------------------------------------------
    cats = sorted(set(before.get("by_category", {})) | set(after.get("by_category", {})))
    if cats:
        w("## By category\n")
        w("| Category | baseline | optimized |")
        w("|---|---|---|")
        for cat in cats:
            b = before.get("by_category", {}).get(cat, {})
            a = after.get("by_category", {}).get(cat, {})
            bs = f"{b.get('passed', 0)}/{b.get('total', 0)}" if b else "—"
            as_ = f"{a.get('passed', 0)}/{a.get('total', 0)}" if a else "—"
            w(f"| {cat} | {bs} | {as_} |")
        w("")

    # -- behaviour -----------------------------------------------------------
    tb, ta = _tool_counts(before), _tool_counts(after)
    w("## Tool use\n")
    w("How the agent went about it, as distinct from whether it succeeded. A prompt "
      "change that alters the score without altering this has usually changed the "
      "wording rather than the behaviour.\n")
    w("| Tool | baseline | optimized | change |")
    w("|---|---|---|---|")
    for tool in sorted(set(tb) | set(ta)):
        d = ta[tool] - tb[tool]
        w(f"| `{tool}` | {tb[tool]} | {ta[tool]} | {f'{d:+d}' if d else '='} |")
    w(f"| **total** | **{sum(tb.values())}** | **{sum(ta.values())}** | "
      f"**{sum(ta.values()) - sum(tb.values()):+d}** |")
    w("")

    gb, ga = _guardrail_counts(before), _guardrail_counts(after)
    if gb or ga:
        w("## Guardrails fired\n")
        w("| Guardrail | baseline | optimized |")
        w("|---|---|---|")
        for name in sorted(set(gb) | set(ga)):
            w(f"| `{name}` | {gb[name]} | {ga[name]} |")
        w("")

    # -- cost ----------------------------------------------------------------
    bt, at = _totals(before), _totals(after)
    w("## Cost and latency\n")
    w("| Measure | baseline | optimized | change |")
    w("|---|---|---|---|")
    for key, fmt in (("turns", "{:,.0f}"), ("tool_calls", "{:,.0f}"),
                     ("prompt_tokens", "{:,.0f}"), ("completion_tokens", "{:,.0f}"),
                     ("cost_usd", "${:,.4f}"), ("p50_ms", "{:,.0f} ms"),
                     ("p95_ms", "{:,.0f} ms"), ("errors", "{:,.0f}")):
        b, a = bt[key], at[key]
        change = "=" if b == a else (f"{(a - b) / b * 100:+.1f}%" if b else "new")
        w(f"| {key.replace('_', ' ')} | {fmt.format(b)} | {fmt.format(a)} | {change} |")
    w("")
    w("> Estimated cost is computed from token counts and published per-token prices. "
      "It is an estimate of inference spend for these runs only, and is not a bill.\n")

    # -- grounding coverage --------------------------------------------------
    if before.get("grounding_coverage") or after.get("grounding_coverage"):
        w("## Grounding coverage\n")
        w("Not a score — the number of claims there *were* to verify. It is printed "
          "because the groundedness dimension cannot distinguish a reply whose every "
          "figure checks out from a reply that stated no figures at all.\n")
        w("| | baseline | optimized |")
        w("|---|---|---|")
        keys = sorted(set(before.get("grounding_coverage", {}))
                      | set(after.get("grounding_coverage", {})))
        for key in keys:
            w(f"| {key.replace('_', ' ')} | "
              f"{before.get('grounding_coverage', {}).get(key, '—')} | "
              f"{after.get('grounding_coverage', {}).get(key, '—')} |")
        w("")

    w("---\n")
    w(f"Generated by `evaluations/compare_ab.py` from `{bl}` and `{ol}`. "
      "Inventory, prices and transactions in both runs are simulated.")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("baseline", type=Path)
    ap.add_argument("optimized", type=Path)
    ap.add_argument("--out", type=Path, help="write markdown here instead of stdout")
    ap.add_argument("--force", action="store_true",
                    help="compare runs whose provenance does not match")
    args = ap.parse_args(argv)

    before = json.loads(args.baseline.read_text(encoding="utf-8"))
    after = json.loads(args.optimized.read_text(encoding="utf-8"))

    mismatches = []
    for field in COMPARABLE:
        bv = before["provenance"].get(field, before.get(field))
        ov = after["provenance"].get(field, after.get(field))
        if bv != ov:
            mismatches.append(f"{field} differs ({bv!r} vs {ov!r})")

    if mismatches and not args.force:
        print("refusing to compare: " + "; ".join(mismatches), file=sys.stderr)
        print("the difference between these runs is not the prompt. Re-run the arms "
              "under identical conditions, or pass --force to print the comparison "
              "with the mismatch carried in it.", file=sys.stderr)
        return 2

    report = compare(before, after, (args.baseline.stem, args.optimized.stem), mismatches)
    if args.out:
        args.out.write_text(report + "\n", encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(report)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
