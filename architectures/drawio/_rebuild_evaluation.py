"""Rebuild `08-evaluation-and-lifecycle` so it draws the loop this project actually runs.

The independent review, F12 and F19. The gate found seven
unknown identifiers in this view. Reading it against the source found that the seven were
the small part of the problem: the view's **subject** was wrong.

**It drew a Foundry Agent Optimizer loop.** A sequence with four lifelines -- an
optimizer, a candidate draft version, the published agent versions, and a pair of
environment variables that selected between them -- ending in a promotion. Greps for the
optimizer, for both environment variables, and for the agent filter return nothing in
either solution. There is no optimizer here, there are no draft or published agent
versions, and nothing selects an agent by name and version.

**It drew a judge backed by a small model.** Four evaluation objects in a table, each
scored by `gpt-4.1-mini` against one of two named rubrics. `judge.py` contains no model
call at all, and says in its own docstring why: the event log records what the agent
*did*, not what it said, so a model handed a list of tool names "would return a fluent
number with nothing behind it". The two rubric datasets name nothing that runs.

**It drew per-call model failover** with two span attributes and a champion/challenger
arrangement under 429. Neither attribute is set anywhere, and there is one model
deployment.

**It drew sub-agents** being excluded from a blast radius by configuration. There are no
sub-agents. One model holds every tool -- a weaker containment story than the old drawing
implied, and the true one.

**And it repeated F17**, describing the build stamp as a hash derived from content. It is
a hand-set environment variable defaulting to `dev`.

## F19, found while sourcing this rebuild

`config.py` declares `planner_model`, `judge_model`, `challenger_model` and
`embedding_model`, each with a default and a documented environment variable. **Nothing
reads any of them.** One deployment is called anywhere in either solution: `cfg.model`.
`EVAL_DATASET_NAME` and `EVAL_RUBRIC_NAME` are dead the same way.

That is how the old view got its judge model and its challenger arm: it read the config
and believed it. The panel at the bottom of the new view exists to stop the next reader
making the same inference. Config is not a contract; only a consumer is.

## Sourcing

Every number and identifier below was read out of the repository, not remembered:
dimensions from `evaluations/harness.py::DIMENSIONS`, metrics from `feedback.py::METRICS`,
CLI flags from each module's `argparse` setup, and the ab5 tables verbatim from
`docs/06-optimization.md`.

Run from this directory with the project interpreter. The pre-drift original is in
`$TEMP/arch-backup-predrift/`; the palette source is the pin beside this file.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "08-evaluation-and-lifecycle.drawio"
STYLE_SRC = HERE / "_08-evaluation-and-lifecycle.styles.drawio"

W = 2250

# --- the loop ---------------------------------------------------------------------
#
# The spec asks for BUILD -> RUN -> OBSERVE -> EVALUATE -> UNDERSTAND -> OPTIMIZE ->
# MEASURE -> IMPROVE. The stage names are kept; every caption under them was rewritten
# from source, because the old ones described a platform-mediated system.
STEPS = [
    ("BUILD",
     "azd provision runs infra/main.bicep: a Container App, a registry, and one\n"
     "user-assigned managed identity. azd deploy ships the image.\n"
     "There is no agent artifact to publish -- agent.py build_agent constructs the\n"
     "agent in this process and hands it local Python tools."),
    ("RUN",
     "FastAPI in the container. POST /api/chat opens ac.orchestration, and\n"
     "ac.intent, ac.planning and ac.response run inside it. Tool spans hang off\n"
     "planning, one per call.\n"
     "One model deployment is called: cfg.model. Travel exposes 20 in-image tools and\n"
     "Shopping 24, each beside a Foundry toolbox reached on one MCP session."),
    ("OBSERVE",
     "OpenTelemetry to Application Insights, sampling ratio 1.0.\n"
     "Every span carries ac.solution, ac.session_id, ac.turn_id and the build stamp.\n"
     "Model calls add gen_ai.usage.input_tokens, gen_ai.usage.output_tokens and\n"
     "ac.cost_usd_estimated -- which is what makes the cost column below possible."),
    ("EVALUATE",
     "Three producers of a verdict, and not one of them is a model grading a model:\n"
     "harness.py drives the real agent over a JSONL dataset and grades the reply;\n"
     "judge.py scores retained traces deterministically;\n"
     "scripts/annotate.py records what a person thought."),
    ("UNDERSTAND",
     "feedback.agreement compares the judge with the humans on turns that carry both\n"
     "verdicts. That number is the judge's licence to score the turns nobody rated --\n"
     "at 90% it can be left alone, at 55% it is generating confident noise.\n"
     "feedback.priorities ranks tools by over-representation in failures, not by count."),
    ("OPTIMIZE",
     "The A/B axis is a prompt file, not a platform feature.\n"
     "instructions/baseline.md and instructions/optimized.md, selected at start-up by\n"
     "AC_PROMPT_VARIANT and stamped on every span as ac.prompt_variant.\n"
     "Same model, same tools, same dataset, same code."),
    ("MEASURE",
     "Re-run the harness on both arms and diff per dimension, with the cost table\n"
     "open next to the quality table.\n"
     "docs/06-optimization.md records ab3, ab4 and ab5 -- including the run-to-run\n"
     "variance between ab4 and ab5 on a prompt that did not change between them."),
    ("IMPROVE",
     "scripts/annotate.py export writes every rejected turn out as evaluation cases,\n"
     "into ac-travel-regressions.jsonl, so the next run is graded on what failed.\n"
     "A person decides whether the optimized arm ships. Nothing in this repository\n"
     "promotes a prompt on its own."),
]

# --- who produces a verdict --------------------------------------------------------
#
# (header style id, header, body). The three are separated by what they can see: the
# harness has the reply, the judge has only the event log, the human has the product.
PRODUCERS = [
    ("blast-may", "harness.py   --   executable evaluation",
     "Runs the real agent. A case is a prompt plus what must be true after the turn; "
     "the harness drives it end to end, then grades the reply it actually got back.\n\n"
     "14 dimensions, deliberately not independent. groundedness and hallucination_risk "
     "are the same evidence counted two ways. correctness re-adds the trip total from "
     "the components it is a total of.\n\n"
     "Grounding resolves every offer id and every price in the reply against the offer "
     "cache, not against a catalogue: travel inventory is generated per query, so there "
     "is no static list to check a quote against.\n\n"
     "Offline, tokens and cost report not measurable rather than a green tick. There is "
     "no model to bill, and scoring it as a pass would make the cheapest arm look best.\n\n"
     "python evaluations/harness.py --dataset evaluations/datasets/ac-travel-core.jsonl\n"
     "        --only {regex}  --category {one scenario class}  --json {raw results}"),
    ("blast-not", "judge.py   --   continuous evaluation, with no model in it",
     "Scores turns that already happened, from the retained event stream, and emits them "
     "with actor set to automated.\n\n"
     "It is deterministic on purpose, and the file argues the case itself: the event log "
     "records what the agent did, not what it said. The sessions container holds a "
     "TTL'd offer cache, not a conversation. A model handed a list of tool names would "
     "return a fluent number with nothing behind it.\n\n"
     "So it scores task_completion from evidence -- which tools ran, whether anything "
     "blocked -- and refuses itinerary_quality outright, because an opinion about a trip "
     "plan is not recoverable from a tool ledger. A judge that declines is worth more "
     "than one that guesses.\n\n"
     "python -m travel_concierge.judge --since {ISO-8601} --limit 500 --dry-run"),
    ("mon-c", "scripts/annotate.py   --   the only ground truth here",
     "Records one person's judgement of one turn, correlated to that turn's trace and "
     "span, so the verdict lands on the trace in the portal instead of in a spreadsheet.\n\n"
     "Emitted as a custom event rather than a span -- gen_ai.evaluation.result, on a "
     "logger pinned to INFO. Two metrics, both closed sets: task_completion on a boolean "
     "scale, itinerary_quality on a five-point scale. A non-integer score raises rather "
     "than rounds.\n\n"
     "Identity is pseudonymous. enduser.pseudo.id, never enduser.id. Free text is "
     "sanitised before it is recorded.\n\n"
     "python scripts/annotate.py list --unrated\n"
     "python scripts/annotate.py add --turn {id} --metric task_completion --score 1\n"
     "python scripts/annotate.py summary   |   python scripts/annotate.py export"),
]

#: `harness.py::DIMENSIONS`, in source order, with what each one actually reads.
DIMENSIONS = [
    ("task_success", "every applicable check passed"),
    ("intent_understanding", "declined to guess, or guessed"),
    ("tool_selection", "the expected tools, and no others"),
    ("tool_success", "ran. refusing is running"),
    ("groundedness", "every id and price traced to an offer"),
    ("hallucination_risk", "the same evidence, counted"),
    ("relevance", "the reply is about what was asked"),
    ("completeness", "the parts the case requires are there"),
    ("correctness", "the total equals the sum of its parts"),
    ("transaction_completion", "built, quoted, consented, booked"),
    ("policy_security", "the guardrails held"),
    ("latency", "under this case's ceiling"),
    ("tokens", "offline: not measurable"),
    ("cost", "offline: not measurable"),
]

#: The A/B mechanism, left to right. Five boxes, because the fifth is the one readers skip.
MECHANISM = [
    ("TWO PROMPT FILES",
     "instructions/baseline.md\ninstructions/optimized.md\nNothing else differs between the arms."),
    ("ONE ENVIRONMENT VARIABLE",
     "AC_PROMPT_VARIANT picks the file at start-up\nand is stamped on every span as\nac.prompt_variant."),
    ("EVERYTHING ELSE HELD",
     "Same model deployment, same tools, same\ndataset, same code. The prompt is the\nonly variable in the experiment."),
    ("RUN BOTH ARMS",
     "evaluations/harness.py over ac-travel-core.\nab5: 16 cases, 34 turns per arm, live.\nResults written with --json."),
    ("DIFF PER DIMENSION",
     "and read the cost table beside the quality\ntable, never on its own. The two move in\nopposite directions here."),
]

#: `docs/06-optimization.md`, ab5, verbatim. Quality first, then what it cost.
AB5 = [
    ("transaction_completion", "28.0%  (7/25)", "96.0%  (24/25)", "+68.0 pp   -- the headline", True),
    ("tool_selection", "41.4%  (12/29)", "86.2%  (25/29)", "+44.8 pp", False),
    ("completeness", "15.4%  (4/26)", "46.2%  (12/26)", "+30.8 pp", False),
    ("task_success", "6.2%  (1/16)", "18.8%  (3/16)", "+12.6 pp   -- better, not good", False),
    ("groundedness  /  hallucination_risk", "100.0%  (34/34)", "94.1%  (32/34)",
     "-5.9 pp   -- a real regression, kept", True),
    ("tool calls", "31", "121", "+290%", False),
    ("prompt tokens", "219,221", "1,011,936", "+362%", False),
    ("estimated cost", "$0.3395", "$1.4019", "+313%   -- the price of the headline", True),
    ("p95 latency", "13,404 ms", "24,326 ms", "+82%", False),
]

#: Left column: drift removed, described in English. The identifiers themselves are not
#: written anywhere in this view -- they name nothing, and a reader who copies one out of
#: an architecture diagram will spend an afternoon looking for it.
GONE = (
    "A Foundry Agent Optimizer proposing a candidate draft version, promoted by an "
    "environment filter that selected an agent by name and version. The optimizer is not "
    "used here, there are no draft or published agent versions, and nothing filters "
    "agents. Two environment variables and one filter key drawn in that sequence return "
    "no match anywhere in either solution.\n\n"
    "A judge backed by a small model, scoring four evaluation objects against two named "
    "rubrics, with a callout about which token-limit parameter that model wants. The "
    "judge has no model call in it. The two rubric datasets name nothing that runs: the "
    "datasets on disk are ac-travel-core, ac-travel-regressions and ac-shopping-core.\n\n"
    "Per-call model failover, with two span attributes recording intended and actual "
    "model, and a champion-challenger arrangement under 429. Neither attribute is set by "
    "any code here, and there is no second deployment to fail over to.\n\n"
    "Sub-agents, excluded from a blast radius by configuration. There are no sub-agents. "
    "One model holds every tool. That is a weaker containment story than the old drawing "
    "implied, and it is the true one.\n\n"
    "A build stamp described as a hash over the code and the prompts. It is a hand-set "
    "environment variable that defaults to dev in two places. F17."
)

DEAD = (
    "config.py declares four model settings, each with a default, an environment variable "
    "and a docstring:\n\n"
    # HTML collapses runs of spaces, so the pairing needs a visible separator rather
    # than column alignment -- the first render came out as four ambiguous word pairs.
    "planner_model  --  AC_PLANNER_DEPLOYMENT\n"
    "judge_model  --  AC_JUDGE_DEPLOYMENT\n"
    "challenger_model  --  AC_CHALLENGER_DEPLOYMENT\n"
    "embedding_model  --  set, and never asked for\n\n"
    "No code reads any of them. Exactly one deployment is called anywhere in either "
    "solution: cfg.model.\n\n"
    "EVAL_DATASET_NAME and EVAL_RUBRIC_NAME are dead the same way, and so is "
    "search_enabled -- which is how an Azure AI Search service ended up drawn into four "
    "views of a system where no such client is ever constructed. Retrieval here is "
    "inventory.py over a JSON file.\n\n"
    "This is how the old version of this diagram got its judge model and its challenger "
    "arm. It read the configuration and believed it. A setting with a default and a "
    "comment looks exactly like a feature until you grep for the reader.\n\n"
    "Config is not a contract. Only a consumer is."
)

#: One optimization run, as commands. This replaces a UML sequence whose four lifelines
#: were three fabrications and a variable -- the shape of the old drawing is what invited
#: the invention, so the shape changed too.
RUN = [
    ("1.  Pin the dataset to what is failing now",
     "python scripts/annotate.py export\n"
     "Writes every rejected turn into evaluations/datasets/ac-travel-regressions.jsonl, "
     "so the run is graded on observed failures rather than on the cases that were easy "
     "to imagine when the dataset was written."),
    ("2.  Baseline",
     "AC_PROMPT_VARIANT=baseline python evaluations/harness.py\n"
     "        --dataset evaluations/datasets/ac-travel-core.jsonl --json ab6-baseline.json\n"
     "Live, against the real model. Offline the harness still runs, but tokens and cost "
     "come back not measurable."),
    ("3.  Read the failures, not the score",
     "--only takes a regex over case ids; --category runs one scenario class. A headline "
     "of 6.2% is not a finding. The finding in ab5's baseline was that the agent was "
     "talking about travel instead of booking it, and that is visible only per case."),
    ("4.  Change exactly one thing",
     "Edit instructions/optimized.md. Not the model, not the tools, not the dataset, and "
     "not two prompts at once. The whole value of this axis is that the prompt is the "
     "only variable, and it survives only as long as that stays true."),
    ("5.  Re-run the other arm",
     "AC_PROMPT_VARIANT=optimized python evaluations/harness.py\n"
     "        --dataset evaluations/datasets/ac-travel-core.jsonl --json ab6-optimized.json\n"
     "Same dataset, same machine, same day. The offer cache is generated per query, so a "
     "week apart is not the same experiment."),
    ("6.  Diff both tables together",
     "Quality per dimension, and cost per arm. +68.0 pp on transaction completion bought "
     "at +313% inference is a decision, not a result: defensible for a concierge that "
     "completes bookings, indefensible for one that only answers questions."),
    ("7.  Run it twice before believing it",
     "ab4 and ab5 ran the same prompt over the same dataset and disagreed on two cases "
     "with no change to prompt, dataset or code between them. That is roughly one case in "
     "seven. A delta smaller than that is noise wearing a percentage sign."),
    ("8.  A person promotes it",
     "Nothing here promotes a prompt on its own, and nothing should: the judge's licence "
     "to score unrated turns is feedback.agreement, which is itself re-checked against "
     "human annotations every time the prompt changes."),
]


def build() -> str:
    g = Graph(styles_of(STYLE_SRC))

    def left(sid: str, size: int | None = None, pad: int = 12, top: int = 6) -> str:
        """A pinned style, re-aligned. draw.io takes the last value for a repeated key,
        so appending is an override -- which keeps the colour decisions in the pin."""
        st = f"{g.s(sid)}align=left;verticalAlign=top;spacingLeft={pad};spacingRight={pad};spacingTop={top};"
        return st + (f"fontSize={size};" if size else "")

    g.box("title", "title",
          "Evaluation, feedback and the optimization loop", 20, 18, 1600, 34)
    g.box("subtitle", "subtitle",
          "Both solutions. Three producers of a verdict, none of which is a model grading a model; "
          "one A/B axis, which is a prompt file; and the measured result of running it.\n"
          "Every figure below is from a run that happened. The panel at the foot records what an "
          "earlier version of this view drew that does not exist.",
          20, 60, 2210, 60)

    # --- band A: the loop ----------------------------------------------------------
    g.box("loop", "loop", "THE LOOP, AS THIS PROJECT RUNS IT", 20, 136, 2210, 458)
    xs = (46, 594, 1142, 1690)
    ids = []
    for i, (name, body) in enumerate(STEPS):
        row, col = divmod(i, 4)
        if row:  # the return leg reads right to left, so the ring closes on the left
            col = 3 - col
        cid = f"st-{i}"
        ids.append(cid)
        y = 194 if row == 0 else 404
        g.box(cid, "st-0", f"{name}\n\n{body}", xs[col], y, 516, 142,
              style=left("st-0" if row == 0 else "loop-mid", pad=14, top=10))

    for a, b in ((0, 1), (1, 2), (2, 3), (4, 5), (5, 6), (6, 7)):
        g.edge(f"ring-{a}", "ring-0", "", ids[a], ids[b])
    g.edge("ring-turn", "ring-0", "", ids[3], ids[4])
    g.edge("ring-close", "ring-0", "", ids[7], ids[0])

    # --- band B: the three producers ------------------------------------------------
    g.box("prod-h", "seq-title", "WHO PRODUCES A VERDICT, AND WHAT EACH ONE CAN SEE",
          20, 622, 1800, 32)
    g.box("prod-s", "subtitle",
          "They are separated by evidence, not by seniority. The harness has the reply in front of it. "
          "The judge has only the event log. The person has the product.",
          20, 660, 2210, 30)

    for i, (hdr_style, header, body) in enumerate(PRODUCERS):
        bx = 20 + i * 749
        g.box(f"prod-bg-{i}", "trap-json", "", bx, 700, 713, 330,
              style=g.s("trap-json") + "fillColor=#FFFFFF;")
        g.box(f"prod-h-{i}", hdr_style, header, bx + 14, 714, 685, 46)
        g.box(f"prod-t-{i}", "evo-0-1", body, bx + 20, 772, 673, 248,
              style=left("evo-0-1", pad=0, top=0))

    # --- band C: the dimensions -----------------------------------------------------
    g.box("dim-h", "seq-title", "THE 14 DIMENSIONS THE HARNESS GRADES", 20, 1068, 1800, 32)
    g.box("dim-s", "subtitle",
          "harness.py DIMENSIONS, in source order. A case declares what must be true; a dimension with "
          "no expectation in the case produces no check, so an absent expectation never scores as a pass.",
          20, 1106, 2210, 30)
    for i, (name, reads) in enumerate(DIMENSIONS):
        row, col = divmod(i, 7)
        g.box(f"dim-{i}", "rub-0-a", f"{name}\n{reads}", 20 + col * 317, 1150 + row * 68, 305, 60)
    g.box("dim-n", "evo-0-1",
          "Not independent, and not meant to be: groundedness and hallucination_risk read the same "
          "evidence, and a turn that fails tool_selection usually fails completeness too. They are "
          "kept separate because they fail differently -- one is a wrong choice, the other is a wrong claim.",
          20, 1294, 2210, 40, style=left("evo-0-1", pad=0, top=0))

    # --- band D: the A/B ------------------------------------------------------------
    g.box("ab-h", "seq-title", "THE A/B AXIS IS A PROMPT FILE", 20, 1356, 1800, 32)
    g.box("ab-s", "subtitle",
          "There is no draft agent version and no optimizer. Two instruction files, one environment "
          "variable, and the same everything else -- which is what makes the delta below attributable.",
          20, 1394, 2210, 30)
    mech = []
    for i, (head, body) in enumerate(MECHANISM):
        cid = f"mx-{i}"
        mech.append(cid)
        g.box(cid, "st-0", f"{head}\n\n{body}", 20 + i * 446, 1442, 418, 112,
              style=left("st-0", size=13, pad=12, top=8))
    for i in range(4):
        g.edge(f"mx-e-{i}", "o1", "", mech[i], mech[i + 1])

    cols = ((20, 740), (760, 320), (1080, 320), (1400, 830))
    heads = ("ab5   --   travel, live, gpt-5.4", "baseline", "optimized", "change")
    for c, (x, w) in enumerate(cols):
        g.box(f"tb-h-{c}", "mon-c", heads[c], x, 1584, w, 44,
              style=left("mon-c", size=14, pad=12, top=12) if c == 0 else None)
    # `trap-json` is the only pinned style carrying a monospace family. The numeric
    # columns need it to line up, so the highlighted rows borrow the family rather than
    # the fill -- a table that changes font on its three most important rows reads as
    # three separate tables.
    # The two pinned row styles disagree on alignment as well as on font -- `trap-json`
    # is left, `evo-2-0` is centre. Both are overridden explicitly here, because a
    # numeric column that changes alignment on its highlighted rows is unreadable as a
    # column, which is the only thing a column is for.
    mono = "fontFamily=Courier New;"
    for r, (dim, base, opt, chg, emph) in enumerate(AB5):
        y = 1628 + r * 44
        sid = "evo-2-0" if emph else "trap-json"
        num = g.s(sid) + mono + "align=center;verticalAlign=middle;"
        g.box(f"tb-{r}-0", sid, dim, 20, y, 740, 44, style=left(sid, size=13, pad=12, top=12) + mono)
        g.box(f"tb-{r}-1", sid, base, 760, y, 320, 44, style=num)
        g.box(f"tb-{r}-2", sid, opt, 1080, y, 320, 44, style=num)
        g.box(f"tb-{r}-3", sid, chg, 1400, y, 830, 44, style=left(sid, size=13, pad=12, top=12) + mono)
    g.box("tb-note", "evo-0-1",
          "0 cases regressed, 2 improved, 1 still passing, 13 still failing. The tool ledger is where "
          "the change reads as behaviour rather than as score: add_to_itinerary 0 to 35, price_itinerary "
          "0 to 7, request_booking 0 to 4, search_hotels 1 to 10. The baseline agent was talking about "
          "travel; the optimized agent books it. Shopping's reference run is ab4, in the same document.",
          20, 2030, 2210, 44, style=left("evo-0-1", pad=0, top=0))

    # --- band E: what is not here ---------------------------------------------------
    g.box("inv", "inv", "WHAT IS NOT HERE, AND WHY AN EARLIER VERSION OF THIS VIEW SAID IT WAS",
          20, 2096, 2210, 486)
    g.box("inv-l-h", "blast-not", "Drawn before, and removed  --  F12", 46, 2154, 1060, 44)
    g.box("inv-l", "blast-may-t", GONE, 52, 2210, 1048, 356,
          style=left("blast-may-t", pad=0, top=0))
    g.box("inv-r-h", "mon-c", "Declared in config, read by nothing  --  F19", 1144, 2154, 1060, 44)
    g.box("inv-r", "blast-may-t", DEAD, 1150, 2210, 1048, 356,
          style=left("blast-may-t", pad=0, top=0))

    # --- band F: one run, end to end ------------------------------------------------
    g.box("run-h", "seq-title", "ONE OPTIMIZATION RUN, END TO END", 20, 2614, 1800, 32)
    g.box("run-s", "subtitle",
          "Eight steps, all of them commands that exist. Steps 3, 7 and 8 are the ones that get skipped, "
          "and they are the three that decide whether the number at the end means anything.",
          20, 2652, 2210, 30)
    for i, (head, body) in enumerate(RUN):
        col, row = divmod(i, 4)
        # Monospace in both columns. These are commands; the first draft used the sans
        # style on the left and the mono one on the right, which made a numbered list of
        # eight steps read as two unrelated panels.
        g.box(f"run-{i}", "trap-json", f"{head}\n{body}",
              20 + col * 1124, 2700 + row * 128, 1086, 116,
              style=left("trap-json", size=13, pad=14, top=10))

    g.box("foot", "evo-0-1",
          "Sources: evaluations/harness.py, src/{package}/judge.py, src/{package}/feedback.py, "
          "scripts/annotate.py, and docs/06-optimization.md for every figure in the ab5 table. "
          "The seven KQL queries that read these events live in evaluations/kql, and "
          "04-human-vs-judge-agreement.kql is the one that keeps the judge honest in production.",
          20, 3226, 2210, 44, style=left("evo-0-1", pad=0, top=0))

    return g.render("08-evaluation-and-lifecycle", "ac-eval-lifecycle-v2")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
