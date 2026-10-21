"""Replace `03b-model-failover` with the degradation architecture this project has.

The independent review, F12: the failover view was not a
design that ran ahead of the code. It was the *root application's* policy, redrawn with
`shopping.model_primary` relabelled `ac.model_primary`. There is no tiering here, no 429
classifier and no second deployment -- `record_model_call` is invoked once per turn from
`agent.py` with no `retries=` argument, so `ac.model.retries` is always zero.

Relabelling three attributes would have left a diagram of a control loop that does not
run. So the view is replaced rather than corrected, by the thing the code does do and the
test suite already pins: two surfaces over one core, with deliberately opposite policies
when configuration is missing.

Every box below is a line of source. The left panel is `planner.concierge`, `store.backend`
and `Concierge.turn`; the right panel is the three `SystemExit` gates at the top of
`host.serve`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OLD = HERE / "03b-model-failover.drawio"
OUT = HERE / "03b-degradation-and-containment.drawio"
STYLE_SRC = HERE / "_03b-model-failover.styles.drawio"

#: Each row of the left panel: the axis, what triggers it, what happens, how it is said.
#: The fourth column is the one that matters -- a fallback nobody can see is a lie with
#: extra steps, and all three of these are visible on `/api/health`.
AXES = [
    (
        "The model",
        "planner.concierge cannot build the\nagent -- bad endpoint, no credential,\nno quota -- or AC_OFFLINE=1 is set",
        "offline: a deterministic rule-based\nplanner over the same tools, with\nno model and no network",
        "mode on every response, on /api/health and in the startup banner -- which prints the "
        "deployment name only in live mode, and \"rule-based planner\" otherwise. "
        "telemetry.set_execution_mode stamps the mode onto every span, so a number can never be "
        "attributed to the wrong system after the fact.",
    ),
    (
        "The state store",
        "store.backend cannot reach Cosmos",
        "MemoryBackend, in this process,\nfor this process's lifetime",
        "durable: false and database: \"(in-process)\" on /api/health. The fallback does not pretend "
        "to be durable, so nothing downstream reads a write that did not happen.",
    ),
    (
        "One turn",
        "any exception inside Concierge.turn,\nfrom a tool, the model or the store",
        "contained: the turn still returns a\nTurnResult, carrying the failure",
        "guardrail_event(\"turn_exception\", action=\"contained\"), which lands on the span as "
        "ac.guardrail and ac.guardrail.action. A contained turn is counted as a failure by the "
        "evaluation harness; containment keeps the surface up, it does not launder the result.",
    ),
]

#: The right panel: `host.serve` refuses, in this order, before it serves anything.
GATES = [
    ("AC_OFFLINE=1 is set", "Serving the rule-based planner from a hosted\nversion is the silent failure this whole view\nis about."),
    ("cfg.missing(for_live_agent=True)\nis non-empty", "Set from azure.yaml's env list for a hosted\nagent, or from .env locally."),
    ("cfg.foreign_names() is non-empty", "create_version upserts on the agent name\nacross the data plane. Starting under another\nworkload's name does not fail -- it replaces\ntheir deployed agent and looks like success."),
]


def build() -> str:
    if not STYLE_SRC.exists():
        STYLE_SRC.write_bytes(OLD.read_bytes())
    g = Graph(styles_of(STYLE_SRC))
    S = g.s

    red = re.search(r"strokeColor=(#[0-9A-Fa-f]{6})", S("q3")).group(1)
    red_box = re.sub(r"strokeColor=#[0-9A-Fa-f]{6}", f"strokeColor={red}", S("p-fail"))
    red_box = re.sub(r"fillColor=#[0-9A-Fa-f]{6}", "fillColor=#FDECEA", red_box)

    g.box("title", "title", "Degradation and containment: two surfaces, opposite policies", 20, 14, 1500, 40)
    g.box(
        "subtitle", "subtitle",
        "One agentic core is served two ways. The API degrades so that a laptop with no subscription can still run the "
        "UI; the hosted container refuses to start for the same reason, because nobody is watching it. Both choices are "
        "in the source, and both are visible from outside the process.",
        20, 56, 2000, 24,
    )

    # ------------------------------------------------- left: the API surface degrades
    g.box("deg-box", "tier-box", "The API surface degrades, and says so", 30, 120, 1240, 600)
    for i, (head, x, w) in enumerate((("Axis", 20, 190), ("When", 220, 250), ("Then", 490, 250), ("Said how", 760, 460))):
        g.box(f"deg-h{i}", f"tier-h{min(i + 1, 4)}", head, x, 46, w, 24, parent="deg-box")

    for i, (axis, when, then, said) in enumerate(AXES):
        y = 86 + i * 140
        g.box(f"d{i}-a", "t-0-a" if i == 0 else "t-1-a", axis, 20, y, 190, 80, parent="deg-box")
        g.box(f"d{i}-b", "t-1-b", when, 220, y, 250, 80, parent="deg-box")
        g.box(f"d{i}-c", "p-fail" if i < 2 else "p-ok", then, 490, y, 250, 80, parent="deg-box")
        g.box(f"d{i}-d", "t-0-d", said, 760, y + 2, 460, 120, parent="deg-box")
        g.edge(f"dq{i}-1", "q1", "", f"d{i}-a", f"d{i}-b", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
        g.edge(f"dq{i}-2", "q1", "", f"d{i}-b", f"d{i}-c", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")

    g.box(
        "deg-note", "claude-note",
        "None of these is the default and none of them is quiet. Every artefact produced under a degraded mode carries "
        "mode: \"offline\" or durable: false, and where a number in this repository came from such a run, the document "
        "reporting it says so. That is the whole difference between a fallback and a fiction.",
        30, 740, 1240, 60,
    )

    # ------------------------------------------------ right: the hosted surface refuses
    g.box("ref-box", "pol-box", "The hosted container refuses, before it serves anything", 1320, 120, 1010, 600)
    g.box("r-start", "p-start", "Container starts\nhost.serve", 40, 50, 260, 56, parent="ref-box")

    # The gate ladder and the "why" column share rows, so the ladder's pitch is what
    # decides where the closing note can start. 100 leaves the note a clear band below
    # the last reason instead of landing on top of it, which is where it landed first.
    for i, (cond, why) in enumerate(GATES):
        y = 136 + i * 100
        g.box(f"r-g{i}", "p-class", cond, 40, y, 260, 68, parent="ref-box")
        g.box(f"r-w{i}", "t-0-d", why, 620, y - 2, 360, 92, parent="ref-box")
        g.edge(f"rq-g{i}", "q3", "yes", f"r-g{i}", "r-exit",
               f"exitX=1;exitY=0.5;entryX=0;entryY={0.2 + i * 0.3};")
        prev = "r-start" if i == 0 else f"r-g{i - 1}"
        g.edge(f"rq-n{i}", "q1", "" if i == 0 else "no", prev, f"r-g{i}", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")

    g.box("r-exit", None, "SystemExit,\nwith a sentence naming\nwhat to unset or set", 350, 190, 230, 130,
          parent="ref-box", style=red_box)
    g.box("r-serve", "p-ok", "Serve the Responses\nprotocol, version 2.0.0", 40, 436, 260, 56, parent="ref-box")
    g.edge("rq-serve", "q2", "no", f"r-g{len(GATES) - 1}", "r-serve", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")

    g.box(
        "ref-note", "p-note",
        "Why the opposite policy: the difference is who is watching.\n\n"
        "A developer sees mode: \"offline\" on the screen and understands it. A hosted agent that quietly answers from a "
        "rule-based planner looks exactly like a working deployment -- the version registers, the health probe goes "
        "green, the Playground returns text -- while every quality number measured against it is measuring the wrong "
        "system. Failing the container start is loud; serving a shadow implementation is silent, and silent is worse.",
        350, 428, 630, 152, parent="ref-box",
    )

    g.box(
        "absent-note", "stamp-note",
        "Not drawn, because not implemented: model tiering, overflow deployments, per-call failover, 429 "
        "classification and bounded backoff. record_model_call is invoked once per turn and never with a retry count, "
        "so ac.model.retries is always zero. An earlier version of this view drew all of it; that policy belongs to a "
        "different application in this repository, and the independent review records how it arrived here as F12.",
        1320, 740, 1010, 80,
    )

    return g.render("Degradation and containment", "degradation-and-containment")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
