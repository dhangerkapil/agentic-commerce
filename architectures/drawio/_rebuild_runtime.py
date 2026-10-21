"""Rebuild `03-agent-runtime-architecture` so it draws the container that exists.

The independent review, F11 and F12. The old view drew a
`SkillsProvider`, a `FoundryToolbox` client speaking MCP, four sub-agents behind `ask_*`
delegation tools, a scoped `find_tool` / `use_tool` pair, and a
`RateLimitFailoverMiddleware`. None of those had a line of code in this project, and most
of them were the *root* application's objects.

## Two of those five came true, and that is not a vindication

`FoundryToolbox` and a skills provider are now real here: `agent.py` constructs both, and
a memory provider beside them. The sub-agents, the `ask_*` tools, the `find_tool` /
`use_tool` pair and the failover middleware are still fabrications. A diagram that names
five things, gets two right by accident eight months early and cannot tell you which two,
is not a diagram -- and the two it got right are drawn here in a different place, with
different contents, doing a different job.

What the correction then got wrong was its own shelf life: "no tool protocol, no skills
service" survived the day it stopped being true, because a denial names the capability it
denies and so reads to the identifier gate as a supported token. `DENIABLE` in
`check_diagrams.py` is the arm that now catches that.

Two of the fabrications were near-miss renames rather than inventions, which is the kind
this project's gate was blind to until it grew a CamelCase arm:

    RequestScopeMiddleware         ->  UserScopeMiddleware
    SolutionIdentitySpanProcessor  ->  SolutionSpanProcessor

Everything below is a statement about `host.py`, `agent.py` and `tools/__init__.py`. The
cold-start list is `serve()` read top to bottom; the three refusals are its three
`SystemExit` gates; the tool counts come from `tools.REGISTRY`.

The gateway survives the rewrite, re-scoped. It is real for the *hosted* lane -- the
platform does front this container, and `agent.py` names the headers that survive the hop
-- but the API surface in views 01 and 02 never crosses it, and drawing the two lanes as
one chain was the root topology.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "03-agent-runtime-architecture.drawio"
STYLE_SRC = HERE / "_03-agent-runtime-architecture.styles.drawio"

COLD_START = """1. telemetry.configure() - OTel to App
    Insights, SolutionSpanProcessor installed
2. Refuse to start if AC_OFFLINE=1
3. Refuse if cfg.missing() is non-empty
4. Refuse if cfg.foreign_names() is non-empty
5. build_agent() - managed identity,
    FoundryChatClient, instructions.load(),
    20 travel / 24 shopping tools, then the
    toolbox, its skills and the memory store
6. ResponsesHostServer(agent), version
    registered
7. add_middleware(UserScopeMiddleware)
8. /health and /ready; flush on SIGTERM
9. run_async on the platform's port"""

#: Left to right inside the agent zone. Each is a fact about `agent.py` or `tools/`.
AGENT_ROW = [
    ("agt-plan", "agt-plan", "Instructions\ninstructions.load(AC_PROMPT_VARIANT)\nthe axis the optimization loop moves", 30, 460),
    ("agt-tools", "agt-local", "Tool registry - plain async functions\n20 travel / 24 shopping, schemas derived\nfrom the Python signatures", 520, 460),
    ("agt-cap", "agt-plan", "CAPABILITY map\ndiscovery, cart, budget, transaction,\nmemory - what tool selection is scored on", 1010, 440),
]

#: The four guarantees the registration decorator applies to every call, in one place so
#: that a new tool gets them by virtue of being registered rather than by remembering.
WRAPPER = ("One decorator, every call: telemetry.tool_call opens the span and writes the event - "
           "policy.scan_payload scans the result before it re-enters the model's context - "
           "a ToolError becomes a structured remedy and an unexpected exception is contained as "
           "tool_exception - AC_FAULT_TOOLS makes any named tool fail on demand.")

CLIENTS = [
    ("cli-0", "cli-0", "FoundryChatClient + TelemetryMiddleware\nprices every model call, including the ones\ninside the tool-calling loop"),
    ("cli-1", "cli-1", "FoundryToolbox + as_skills_provider\n+ memory provider - one MCP session,\nopened once on the exit stack"),
    ("cli-2", "cli-2", "Cosmos store layer\nuser id read from a context variable,\nnever from a tool argument"),
    ("cli-3", "cli-3", "SolutionSpanProcessor\nstamps ac.solution, ac.agent and ac.env\nat on_start"),
]

OUTSIDE = [("out-0", "out-0", "Model deployment"),
           ("out-1", "out-1", "Foundry toolbox, skills, memory store"),
           ("out-2", "out-2", "Azure Cosmos DB"),
           ("out-3", "out-3", "Application Insights")]


def build() -> str:
    if not STYLE_SRC.exists():
        STYLE_SRC.write_bytes(OUT.read_bytes())
    g = Graph(styles_of(STYLE_SRC))

    g.box("title", "title", "Agent runtime architecture: inside the hosted agent container", 20, 14, 1600, 40)
    g.box(
        "subtitle", "subtitle",
        "One runtime shape, two solutions. Only the instructions and the tool set differ. There is one agent per "
        "solution and it has no sub-agents; between the model and the work sit the framework's function-calling seam "
        "and, for the governed half of the tool surface, one MCP session to a versioned toolbox.",
        20, 56, 2100, 24,
    )

    # ------------------------------------------------------------- left: the caller chain
    g.box("caller", "caller", "Responses-protocol caller\nFoundry Playground or an SDK client", 30, 150, 300, 80)
    g.box("gw", "gw", "Foundry platform gateway\nResponses protocol 2.0.0", 30, 270, 300, 72)
    g.box(
        "gw-note", "gw-note",
        "This is the hosted lane. The API surface in 01 and 02 never crosses this gateway - it calls the same "
        "planner inside its own process.\n\n"
        "The gateway forwards only the headers it knows about, plus anything with the x-client- prefix. A custom "
        "header without that prefix arrives empty, which reads as a default rather than as an error.",
        30, 356, 300, 160,
    )

    g.box("cold", "cold", "Cold start, in order", 30, 540, 300, 400)
    g.box("cold-list", "cold-list", COLD_START, 14, 42, 280, 250, parent="cold")
    g.box(
        "cold-warn", "cold-warn",
        "Steps 2-4 are the load-bearing ones. create_version upserts on the agent name across the data plane: "
        "starting under another workload's name does not fail, it replaces their deployed agent and looks like a "
        "successful deploy.",
        14, 300, 280, 88, parent="cold",
    )

    g.box("key", "key", "Key", 30, 960, 300, 142)
    # The first swatch is the fill the tool registry carries, and that box is the one
    # thing this view exists to correct, so the key names it rather than the whole zone.
    for i, text in enumerate(("Tool registry - functions in this image", "Process-wide client",
                              "Outside the container")):
        g.box(f"key-s{i}", f"key-s{i}", "", 12, 44 + i * 32, 18, 12, parent="key")
        g.box(f"key-t{i}", f"key-t{i}", text, 38, 38 + i * 32, 250, 28, parent="key")

    # ------------------------------------------------------------------- the process
    g.box("box", "box", "Hosted agent container - one per solution", 370, 130, 1560, 720)
    g.box("box-icon", "box-icon", "", 10, 8, 34, 34, parent="box")

    g.box("rhs", "rhs", "ResponsesHostServer\nagent-framework, Foundry hosting", 40, 60, 360, 76, parent="box")
    g.box("mw", "mw", "UserScopeMiddleware - ASGI\nbinds the user and the session id", 440, 60, 420, 76, parent="box")
    g.box(
        "mw-note", "mw-note",
        "Bound here, once per request, and read from a context variable by the store layer. A user id the model "
        "could supply as a tool argument would be an account-takeover primitive.",
        900, 62, 620, 70, parent="box",
    )

    g.box("agt", "agt", "Concierge agent - Microsoft Agent Framework", 40, 180, 1480, 330, parent="box")
    for cid, style_id, text, x, w in AGENT_ROW:
        g.box(cid, style_id, text, x, 50, w, 80, parent="agt")
    g.box("agt-wrap", "agt-note", WRAPPER, 30, 152, 1420, 78, parent="agt")
    g.box(
        "agt-plain", "agt-note",
        "There are no sub-agents. The tools arrive from two places: 20 travel / 24 shopping async functions compiled "
        "into this image, and a versioned Foundry toolbox resolved over one MCP session opened while the agent is "
        "being constructed, whose four skills the model pulls on demand. In-image tools are listed first, so a "
        "toolbox publishing a colliding name loses. "
        "agent.py is the only module in the solution that imports the framework at all - which is what lets the "
        "tests, the evaluation harness and the offline planner exercise the same in-image tools offline, where the "
        "framework and the toolbox are both out of the picture and nothing reaches the network.",
        30, 246, 1420, 62, parent="agt",
    )

    g.box("cli", "cli", "Process-wide clients", 40, 540, 1480, 140, parent="box")
    for i, (cid, style_id, text) in enumerate(CLIENTS):
        g.box(cid, style_id, text, 15 + i * 370, 45, 350, 84, parent="cli")

    # ------------------------------------------------------------------ outside the box
    #
    # Four icons on the pitch of the four client columns above, so each one sits under
    # the object that opens it. The toolbox, its skills and the memory store share one
    # icon and one column because they share one MCP session.
    g.box("out", "out", "Outside the container", 370, 920, 1560, 200)
    for i, (cid, style_id, label) in enumerate(OUTSIDE):
        g.box(cid, style_id, label, 198 + i * 370, 60, 65, 52, parent="out")
    g.box(
        "out-note", "out-note",
        "Every one of these is reached with the agent's managed identity, and none of them is created by a deploy of "
        "this project. One model deployment, not a tier - cfg.model is the only model setting with a consumer. The "
        "toolbox column is the only one that may be absent at run time: if the MCP session cannot be opened the agent "
        "still starts, emits a toolbox_unavailable guardrail event and serves the in-image tools alone.",
        40, 150, 1480, 44, parent="out",
    )

    # ------------------------------------------------------------------------- edges
    g.edge("e1", "e1", "", "caller", "gw", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
    g.edge("e2", "e2", "invoke", "gw", "rhs", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
    g.edge("e3", "e3", "", "rhs", "mw", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
    g.edge("e4", "e4", "turn", "mw", "agt", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
    g.edge("e5", "e7", "", "agt", "cli", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
    for i, (cid, _, _) in enumerate(CLIENTS):
        g.edge(f"e-out-{i}", f"e-out-{i}", "", cid, f"out-{i}", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")

    return g.render("Agent runtime architecture", "agent-runtime-architecture")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
