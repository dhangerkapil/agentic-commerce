"""Rebuild `00-executive-overview` so the first view a reader sees is the real one.

The old overview drew two Static Web Apps, two MCP toolboxes, two sets of Foundry Skills,
three Foundry IQ knowledge bases over an AI Search service, and four model deployments.
None of those exist. `cfg.model` is the only model field in `config.py` with a consumer
anywhere outside `config.py`, so the count is one, not four; and the request path is a
browser talking to a container app that answers with its own process, not a browser
talking to a static site that calls a gateway that calls a hosted agent.

A toolbox and a set of skills do exist now, and are drawn in the Foundry zone. That is
not the old view being vindicated: it drew them per solution as an MCP tool source in
front of the agent, and what was built is a versioned object carrying read-only web
context and four behavioural skills, with every money-moving tool deliberately kept out
of it. The names, the contents and the reason are all different. What the old view had
was a plausible shape and no implementation, which is the thing this document set exists
to stop.

The scope note also had to be corrected a second time. "Not present, because not used:
... MCP toolbox, Foundry Skills" was accurate when written and became false the week the
toolbox was published, and the diagram gate could not see it, because a denial names the
capability it denies and so passes the identifier check on that capability's own
evidence. `DENIABLE` in `check_diagrams.py` closes that.

Styles -- including the three megabyte `data:` icon blobs -- are lifted from the existing
file by cell id, as in `_rebuild_solution_view`, so neither the palette nor the icons can
drift. There is exactly one derived colour below and it is derived, not typed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
SRC = HERE / "00-executive-overview.drawio"

#: The styles are read out of the file this script then overwrites, and several of the
#: cells they are read from are cells this script deletes. Without a pinned copy the
#: script would work once and fail on the second run, which is the worst of both: not
#: reusable, and not obviously broken. The first run takes the copy.
STYLE_SRC = HERE / "_00-executive-overview.styles.drawio"

#: Style fragments that place a label *outside* the cell's own bounds. An icon that keeps
#: them cannot be nested inside a titled box, and an edge leaving it is routed through its
#: own caption -- the collision that cost an export cycle on views 01 and 02.
OUTSIDE_LABEL = re.compile(r"(verticalLabelPosition|labelPosition|verticalAlign|align)=[^;]+;")

SOLUTIONS = [
    dict(
        slug="travel",
        actor="ext-traveller",
        api="ac-travel-api",
        agent="travel-concierge-agent",
        db="ac-travel",
        toolbox="ac-travel-tools",
        store="ac-travel-memory",
        tools="20 tools",
        tone="travel",
        stores="itineraries, bookings, profiles, sessions, confirmations, annotations",
    ),
    dict(
        slug="shopping",
        actor="ext-shopper",
        api="ac-shopping-api",
        agent="shopping-concierge-agent",
        db="ac-shopping",
        toolbox="ac-shopping-tools",
        store="ac-shopping-memory",
        tools="24 tools",
        tone="shop",
        stores="carts, orders, profiles, sessions, confirmations, annotations",
    ),
]


def build() -> str:
    if not STYLE_SRC.exists():
        STYLE_SRC.write_bytes(SRC.read_bytes())
    g = Graph(styles_of(STYLE_SRC))
    S = g.s

    def icon(style_id: str) -> str:
        """The same glyph, but safe to nest: no label drawn outside the cell."""
        return OUTSIDE_LABEL.sub("", S(style_id))

    def titled(tone: str, pad: int = 74) -> str:
        """A white tile whose caption starts to the right of an inset icon."""
        return OUTSIDE_LABEL.sub("", S(f"lane-{tone}-tools")) + f"align=left;verticalAlign=middle;spacingLeft={pad};"

    # The one derived colour: the swatch the Key already uses for "shared, never created".
    shared_stroke = re.search(r"strokeColor=(#[0-9A-Fa-f]{6})", S("key-s2")).group(1)
    shared_box = re.sub(r"strokeColor=#[0-9A-Fa-f]{6}", f"strokeColor={shared_stroke}", titled("travel"))
    shared_plain = re.sub(r"strokeColor=#[0-9A-Fa-f]{6}", f"strokeColor={shared_stroke}", S("lane-travel-tools"))

    g.box("title", "title", "Agentic commerce on Microsoft Foundry: two solutions, one platform", 20, 14, 1700, 40)
    g.box(
        "subtitle", "subtitle",
        "Travel Concierge and Shopping Concierge are separate solutions. They share one Foundry project, one Cosmos "
        "account, one Application Insights component and one registry -- and they share no application object with each "
        "other, or with anything already in the subscription.",
        20, 56, 2100, 24,
    )

    # ---------------------------------------------------------------------- callers
    g.box("ext-users-zone", "ext-users-zone", "External Users", 20, 200, 250, 300)
    g.box("ext-traveller", "ext-traveller", "Traveller", 95, 44, 60, 48, parent="ext-users-zone")
    g.box("ext-shopper", "ext-shopper", "Shopper", 95, 150, 60, 48, parent="ext-users-zone")
    g.box(
        "ext-note", "ext-note",
        "A browser, and nothing else. Each\npage is served by its own solution's\nAPI, from that API's own origin.",
        14, 236, 224, 58, parent="ext-users-zone",
    )

    g.box("key", "key", "Key", 20, 530, 250, 150)
    for i, (sw, label) in enumerate((("key-s0", "Travel solution objects"),
                                     ("key-s1", "Shopping solution objects"),
                                     ("key-s2", "Shared, created by nobody here"))):
        g.box(f"key-s{i}", sw, "", 14, 40 + i * 32, 16, 16, parent="key")
        g.box(f"key-t{i}", "key-t0", label, 38, 36 + i * 32, 200, 26, parent="key")

    # The isolation story is the point of the whole project, so it keeps its own panel.
    # Six axes, not five. The toolbox, the skills and the memory store are the newest
    # ones and the easiest to get wrong: they are created *inside* the shared project,
    # where another workload already owns a `shopping-tools` and a `shopping-consent-gate`
    # that differ from ours by the `ac-` prefix alone.
    g.box("iso", "iso", "Isolation axes", 20, 710, 250, 218)
    for i, axis in enumerate(("agent name", "container app name", "Cosmos database name",
                              "toolbox, skills, memory store", "OTEL service name",
                              "ac.solution span attribute")):
        g.box(f"iso-t{i}", "iso-t0", axis, 14, 42 + i * 28, 226, 24, parent="iso")

    g.box(
        "scope-note", "scope-note",
        "Only services the implementation actually calls are drawn.\n\n"
        "Not present, because not used: VNet, Key Vault, API Management, Front Door, Service Bus, Event Hubs, "
        "Functions, AKS, Static Web Apps, knowledge bases and AI Search. Each solution's API serves its own page "
        "from its own origin, so there is nothing for a static host to do.\n\n"
        "The Foundry toolbox, its skills and the memory store were on that list until they were built. They are "
        "drawn in the Foundry zone now, and views 03, 04, 11 and 12 show what is in them.",
        20, 950, 268, 230,
    )

    # ----------------------------------------------------------------- subscription
    g.box("sub-1", "sub-1", "Azure Subscription", 310, 120, 1900, 1130)
    g.box("sub-icon", "sub-icon", "", 1846, 12, 34, 34, parent="sub-1")
    g.box("rg-1", "rg-1", "Azure resource group (shared with other workloads)", 30, 50, 1840, 1045, parent="sub-1")
    g.box("rg-icon", "rg-icon", "", 1788, 12, 34, 34, parent="rg-1")

    g.box("surf-zone", "pres-zone", "Request Surfaces", 30, 60, 470, 620, parent="rg-1")
    g.box("core-zone", "biz-zone", "Agentic Core   -   one per solution, in the same process", 530, 60, 520, 620, parent="rg-1")
    g.box("plat-zone", "biz-foundry", "Microsoft Foundry   (shared project)", 1080, 60, 730, 370, parent="rg-1")
    g.box("plat-badge", "biz-foundry-badge", "", 648, 10, 60, 60, parent="plat-zone")
    g.box("data-zone", "data-zone", "Data Layer", 1080, 450, 730, 310, parent="rg-1")

    # Both solutions have the same shape. That sameness is the overview's message:
    # one design, two instantiations, zero shared application objects.
    for i, s in enumerate(SOLUTIONS):
        top = 70 + i * 270
        tone = s["tone"]

        g.box(f"s{i}-box", None, f"{s['api']}\nAzure Container Apps", 24, top, 420, 64,
              parent="surf-zone", style=titled(tone))
        g.box(f"s{i}-icon", None, "", 10, 8, 48, 48, parent=f"s{i}-box", style=icon(f"pres-{'travel' if i == 0 else 'shop'}-api"))
        g.box(
            f"s{i}-note", "ext-note",
            "Serves the built React single-page app from the same origin, and\n"
            "answers /api/chat, /api/chat/stream and /api/feedback by running\n"
            "the concierge in its own process. It makes no outbound call to an\n"
            "agent service, because it is the agent.",
            30, top + 74, 414, 100, parent="surf-zone",
        )

        g.box(f"c{i}-lane", f"lane-{'travel' if i == 0 else 'shop'}", s["agent"], 20, 60 + i * 250, 480, 215, parent="core-zone")
        g.box(f"c{i}-core", None, "Microsoft Agent Framework agent", 20, 44, 440, 52,
              parent=f"c{i}-lane", style=titled(tone, pad=64))
        g.box(f"c{i}-agent", None, "", 8, 4, 44, 44, parent=f"c{i}-core", style=icon(f"lane-{'travel' if i == 0 else 'shop'}-agent"))
        g.box(f"c{i}-tools", f"lane-{'travel' if i == 0 else 'shop'}-tools",
              f"{s['tools']}   -   plain Python functions in the image", 20, 104, 440, 44, parent=f"c{i}-lane")
        g.box(
            f"c{i}-note", "ext-note",
            "Deterministic local catalogue, sandbox transaction behind a\nconfirmation gate, guardrails in code.",
            24, 156, 440, 48, parent=f"c{i}-lane",
        )

    g.box(
        "core-foot", "ai-note",
        "The two cores share no object, no database and no telemetry identifier. Each also has a second surface -- a "
        "Foundry-hosted container built from the same core, host.py -- shown in views 01 and 02.",
        24, 545, 476, 60, parent="core-zone",
    )

    # ------------------------------------------------------------------- foundry
    g.box("plat-proj", None, "One project, shared with workloads this repository did not build", 24, 48, 600, 40,
          parent="plat-zone", style=shared_plain)
    # Under each agent, the three Foundry objects that solution owns. They are drawn in
    # the solution's own colour, not the shared one: the project is shared, these are not.
    for i, s in enumerate(SOLUTIONS):
        tone = "travel" if i == 0 else "shop"
        g.box(f"plat-a{i}", f"lane-{tone}-tools", s["agent"], 24 + i * 346, 98, 330, 44, parent="plat-zone")
        g.box(f"plat-p{i}", f"lane-{tone}-tools",
              f"{s['toolbox']}   -   toolbox, v2 default\n"
              f"4 skills   -   attached by reference\n"
              f"{s['store']}   -   memory store",
              24 + i * 346, 150, 330, 76, parent="plat-zone")
    g.box("m-box", None, "one model deployment, called by both solutions", 24, 238, 676, 60,
          parent="plat-zone", style=shared_box)
    g.box("m-gpt54", None, "", 12, 6, 48, 48, parent="m-box", style=icon("m-gpt54"))
    g.box(
        "models-caption", "ai-note",
        "Registering an agent is an upsert by name, which is why both names are namespaced to this project. "
        "cfg.model is the only model setting with a consumer outside config.py. A toolbox version is immutable and "
        "the default moves only on publish, so a skill can be rewritten and promoted without rebuilding either image.",
        24, 308, 676, 54, parent="plat-zone",
    )

    # ---------------------------------------------------------------------- data
    #
    # The account icon is a badge in the corner, like the Foundry one, rather than a node
    # edges point at. Pointing each solution at its own *database* is the claim worth
    # drawing; pointing both at the account they happen to share is not.
    g.box("data-cosmos", "data-cosmos", "Azure Cosmos DB\naccount (shared)", 650, 14, 60, 48, parent="data-zone")
    for i, s in enumerate(SOLUTIONS):
        g.box(f"db-{s['slug']}", "db-travel" if i == 0 else "db-shop",
              f"{s['db']}   -   database", 30, 52 + i * 96, 540, 40, parent="data-zone")
        g.box(f"dbc-{s['slug']}", "ext-note", s["stores"], 42, 96 + i * 96, 530, 40, parent="data-zone")
    g.box(
        "data-note", "ai-note",
        "Serverless, Entra-only data plane, local authentication disabled. Every container is partitioned on /userId. "
        "Two databases on one account: separate role scope, separate throughput, no container in common.",
        30, 242, 670, 60, parent="data-zone",
    )

    # -------------------------------------------------------------- cross-cutting
    g.box("global-zone", "global-zone", "Global / Cross-Cutting Services", 30, 790, 1780, 215, parent="rg-1")
    for cid, label, x in (("g-entra", "Microsoft Entra ID", 180), ("g-mi", "Managed identities", 560),
                          ("g-appi", "Application Insights (shared)", 940), ("g-acr", "Container registry", 1330)):
        g.box(cid, cid, label, x, 52, 60, 48, parent="global-zone")
    g.box(
        "global-note", "global-note",
        "Identity, telemetry and the image registry are platform-wide. Entra authenticates the workload identity that "
        "reaches Cosmos and the model; it does not yet authenticate the end user, and view 06 says so plainly rather "
        "than drawing a sign-in that is not there. Telemetry from the two solutions is told apart by OTEL service "
        "name, by the ac.solution span attribute, and by the build stamp on every span.",
        30, 150, 1700, 56, parent="global-zone",
    )

    # --------------------------------------------------------------------- edges
    #
    # Four edges per solution in the old view, because it drew a static host and a gateway
    # between the browser and the agent. Three here, and one of them says "in process":
    # that collapse is the correction.
    #
    # The database edges carry no caption. The one they carried named the database they
    # point at, which is already written on the box at the other end; dropping it removes
    # the only label that had nowhere to sit without landing on the Foundry caption.
    for i, s in enumerate(SOLUTIONS):
        flow = f"e-{'trav' if i == 0 else 'shop'}-in"
        g.edge(f"e{i}-in", flow, "HTTPS", s["actor"], f"s{i}-box", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
        g.edge(f"e{i}-core", flow, "in process", f"s{i}-box", f"c{i}-lane", "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
        g.edge(f"e{i}-db", f"e-{'trav' if i == 0 else 'shop'}-cosmos", "",
               f"c{i}-lane", f"db-{s['slug']}", f"exitX=1;exitY={0.85 - i * 0.35};entryX=0;entryY=0.5;")

    # One model edge, not two. Both cores call the same deployment, so the edge is drawn in
    # the shared colour from the zone rather than twice in the solution colours -- which
    # also keeps shopping's call from having to cross travel's on the way up.
    g.edge("e-model", "e-trav-in", "model calls", "core-zone", "m-box",
           f"strokeColor={shared_stroke};exitX=1;exitY=0.06;entryX=0;entryY=0.5;", label_t=0.55, label_dy=-16)

    return g.render("Executive overview", "executive-overview")


if __name__ == "__main__":
    SRC.write_text(build(), encoding="utf-8")
    print(f"rewrote {SRC.name}")
