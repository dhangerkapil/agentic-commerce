"""Rebuild the two solution-architecture views so they draw the implementation.

## Why this file exists

The independent review found that the solution views drew a
Foundry-platform-mediated system -- SPA to gateway to hosted agent to MCP toolbox to
skills to knowledge base to AI Search -- that the code does not contain. Four of those
objects have no file anywhere in the repository. The correction is large enough that
editing the XML by hand would be slower and less reviewable than regenerating the graph
from a description of what the code actually does.

## Two of those objects arrived later, in a different shape

A toolbox and four skills exist now, and a memory store beside them -- created in the
shared Foundry project, reached over MCP, and drawn in the band across the bottom. The
knowledge base and the Search index still do not exist and never will. The old view was
not early; it was wrong in the least useful way a diagram can be wrong, naming five
things, getting two of them built eight months later by accident, and unable to tell you
which two.

The correction it was replaced with then went stale in its own turn. "Every tool is a
Python function in the image, so nothing needs a tool protocol" was true the day it was
written and stopped being true the day `ac-travel-tools` and `ac-shopping-tools` were
published. A denial is invisible to the identifier half of the diagram gate -- it names
the capability it denies, so the token is found in code and the cell passes -- which is
what `DENIABLE` in `check_diagrams.py` was added to catch. These two views are two of the
six it found.

## Why it regenerates rather than rewrites

Three cells carry megabyte-scale `data:` URIs: the Foundry badge, the hosted-agent glyph
and (in the old file) the Search icon. Those blobs are lifted by id and re-emitted byte
for byte, so regenerating cannot silently change an icon. Every other style string is
also lifted by id, which is what keeps the palette identical to the other views -- there
are no colour literals below.

## Where the styles come from

Not from the output, which is the trap the other generators avoid with a pinned
`_<view>.styles.drawio`. This one originally read the file it was about to overwrite, so
the first run consumed its own style pool: nineteen ids the code still asks for -- every
zone fill, both icons, all three edge styles -- stopped existing the moment it succeeded,
and a second run would have died on `no style in the source file with id 'biz-foundry'`.

The pool now lives in `_01-solution-architecture-travel.styles.drawio` and its shopping
twin: the same cells, by id, with every label stripped. Stripped rather than kept because
the pre-drift shopping view still carried a root-application Search index name in its
text, and a file in this tree is scanned by the contamination suite like any other.

Run it from this directory with the project interpreter; it rewrites the `.drawio` files
in place. The originals are in `$TEMP/arch-backup-predrift/`.
"""

from __future__ import annotations

import html
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent

# --- style extraction -------------------------------------------------------------
#
# Styles are addressed by the id of a cell in the *old* file that already had the look
# we want. `S("cont-0")` means "whatever a container tile looked like", not a colour.


def styles_of(path: Path) -> dict[str, str]:
    root = ET.parse(path).getroot()
    return {c.get("id"): (c.get("style") or "") for c in root.iter("mxCell")}


def esc(text: str) -> str:
    """draw.io label encoding: XML-escape, then newline becomes the entity `&#xa;`."""
    return html.escape(text, quote=True).replace("\n", "&#xa;")


class Graph:
    def __init__(self, styles: dict[str, str]) -> None:
        self.styles = styles
        self.parts: list[str] = []

    def s(self, style_id: str) -> str:
        try:
            return self.styles[style_id]
        except KeyError:  # pragma: no cover - a typo here must not produce a blank box
            raise SystemExit(f"no style in the source file with id {style_id!r}")

    def box(self, cid, style_id, value, x, y, w, h, parent="1", style=None):
        st = style if style is not None else self.s(style_id)
        self.parts.append(
            f'        <mxCell id="{cid}" value="{esc(value)}" style="{st}" '
            f'vertex="1" parent="{parent}">\n'
            f'          <mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>\n'
            f"        </mxCell>"
        )

    def edge(self, cid, style_id, value, source, target, extra="", parent="1", label_dy=0, label_t=0.0):
        """`label_dy` lifts the caption off the line; `label_t` slides it along the line.

        A short edge between two adjacent zones centres its label on top of whatever it
        points at. Shortening the label to fit would cost the only words that say what the
        edge means, so the label moves instead.

        `label_t` runs -1 (at the source) to 1 (at the target), and matters for an
        L-shaped edge: the midpoint of such an edge is on the vertical leg, which is often
        the narrowest part of the drawing and the one place a caption cannot fit.
        """
        st = self.s(style_id)
        if extra:
            st = re.sub(r"(exit|entry)[XY]=[-\d.]+;", "", st) + extra
        geo = '<mxGeometry relative="1" as="geometry"/>'
        if label_dy or label_t:
            geo = (
                f'<mxGeometry x="{label_t}" relative="1" as="geometry">'
                f'<mxPoint x="0" y="{label_dy}" as="offset"/></mxGeometry>'
            )
        self.parts.append(
            f'        <mxCell id="{cid}" value="{esc(value)}" style="{st}" '
            f'edge="1" parent="{parent}" source="{source}" target="{target}">\n'
            f"          {geo}\n"
            f"        </mxCell>"
        )

    def render(self, diagram_name: str, diagram_id: str) -> str:
        body = "\n".join(self.parts)
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mxfile host="app.diagrams.net">\n'
            f'  <diagram name="{diagram_name}" id="{diagram_id}">\n'
            '    <mxGraphModel dx="2400" dy="1360" grid="0" gridSize="10" guides="1" '
            'tooltips="1" connect="1" arrows="1" fold="1" page="0" pageScale="1" '
            'pageWidth="2400" pageHeight="1360" math="0" shadow="0">\n'
            "      <root>\n"
            '        <mxCell id="0"/>\n'
            '        <mxCell id="1" parent="0"/>\n'
            f"{body}\n"
            "      </root>\n"
            "    </mxGraphModel>\n"
            "  </diagram>\n"
            "</mxfile>\n"
        )


# --- the two solutions ------------------------------------------------------------
#
# Everything below is a statement about the code. Tool names come from `tools.tool_list()`,
# container names from `store.CONTAINERS`, route names from `api.py`, and the single model
# deployment from the fact that `cfg.model` is the only model field with a consumer.

TRAVEL = dict(
    slug="travel",
    title="Solution architecture: Travel Concierge",
    subtitle=(
        "Agent  travel-concierge-agent   -   trip intent, destination discovery, flight / hotel / "
        "activity search, comparison, itinerary generation and modification, constraints and "
        "preferences, budgeting, sandbox booking."
    ),
    actor="Traveller",
    api="ac-travel-api",
    agent="travel-concierge-agent",
    database="ac-travel",
    containers=["itineraries", "bookings", "profiles", "sessions", "confirmations", "annotations"],
    tool_groups=[
        ("discovery", "search_destinations, get_destination_details"),
        ("search", "search_flights, search_hotels, search_activities"),
        ("comparison", "compare_offers"),
        ("itinerary", "create_itinerary, add_to_itinerary, remove_from_itinerary,\ngenerate_day_plan, get_trip_state"),
        ("budget", "check_budget, estimate_trip_cost, price_itinerary"),
        ("booking", "request_booking, confirm_booking, get_booking"),
        ("memory", "remember_preference, recall_preferences, forget_preference"),
    ],
    tool_count=20,
    toolbox="ac-travel-tools",
    web=["WebIQ___web", "WebIQ___news", "WebIQ___places"],
    skills=["ac-travel-itinerary-craft", "ac-travel-budget-discipline",
            "ac-travel-booking-consent", "ac-travel-injection-defense"],
    store="ac-travel-memory",
    catalogue=(
        "destinations.json in the image, plus deterministic generation.\n"
        "A seeded RNG derives flights, hotels and activities from the route and the dates, so the "
        "same question returns the same offers on every run - which is what makes an evaluation "
        "score mean anything."
    ),
    simulated=(
        "SIMULATED sandbox booking   -   no airline, no hotel, no payment processor, no money.\n"
        "request_booking writes a confirmation document and returns a reference; confirm_booking "
        "requires that reference back. Nothing leaves the process."
    ),
    shape=(
        "Why the architecture looks like this\n\n"
        "A multi-step planning task with durable state. The itinerary survives across turns, the "
        "budget is recomputed from stored rows, and the booking step is gated."
    ),
    data_note=(
        "Every container partitioned on /userId, so a turn is a point read.\n"
        "confirmations and sessions carry a per-item TTL. annotations has TTL disabled: human "
        "feedback is the one record here that cannot be regenerated."
    ),
)

SHOPPING = dict(
    slug="shopping",
    title="Solution architecture: Shopping Concierge",
    subtitle=(
        "Agent  shopping-concierge-agent   -   purchase intent, product discovery, comparison, "
        "constraints and preferences, recommendation, tradeoff explanation, cart, sandbox checkout, "
        "order summary."
    ),
    actor="Shopper",
    api="ac-shopping-api",
    agent="shopping-concierge-agent",
    database="ac-shopping",
    containers=["carts", "orders", "profiles", "sessions", "confirmations", "annotations"],
    tool_groups=[
        ("discovery", "discover_categories, list_categories, search_catalog,\nsearch_by_budget, get_product"),
        ("comparison", "compare_products, summarise_reviews, recommend_for_need,\ncheck_availability"),
        ("cart", "add_to_cart, update_cart_quantity, remove_from_cart,\nview_cart, clear_cart"),
        ("budget", "check_budget, estimate_order_total, apply_promo_code"),
        ("checkout", "request_checkout, confirm_checkout, cancel_checkout, get_order"),
        ("memory", "remember_preference, recall_preferences, forget_preference"),
    ],
    tool_count=24,
    toolbox="ac-shopping-tools",
    web=["WebIQ___web", "WebIQ___news", "WebIQ___images"],
    skills=["ac-shopping-tradeoff-explainer", "ac-shopping-budget-discipline",
            "ac-shopping-checkout-consent", "ac-shopping-injection-defense"],
    store="ac-shopping-memory",
    catalogue=(
        "The product catalogue ships in the image.\n"
        "Prices, stock and review summaries are derived deterministically from the SKU, so a "
        "comparison is reproducible and an evaluation run is comparable with the one before it."
    ),
    simulated=(
        "SIMULATED sandbox checkout   -   no payment processor, no card, no fulfilment, no money.\n"
        "request_checkout writes a confirmation document and returns a reference; confirm_checkout "
        "requires that reference back. Nothing leaves the process."
    ),
    shape=(
        "Why the architecture looks like this\n\n"
        "A comparison task that ends in a transaction. The cart survives across turns, the total is "
        "recomputed from stored lines, and checkout is gated behind an explicit confirmation."
    ),
    data_note=(
        "Every container partitioned on /userId, so a turn is a point read.\n"
        "confirmations and sessions carry a per-item TTL. annotations has TTL disabled: human "
        "feedback is the one record here that cannot be regenerated."
    ),
)


def build(spec: dict, source: Path) -> str:
    g = Graph(styles_of(source))
    S = g.s
    sol = spec["slug"]

    # ---------------------------------------------------------------- headings
    g.box("title", "title", spec["title"], 20, 14, 1600, 40)
    g.box("subtitle", "subtitle", spec["subtitle"], 20, 56, 2200, 24)

    # ------------------------------------------------------------ entry points
    #
    # Two callers, not one. The second is the reason the core is drawn as a separate
    # object from the API: the hosted agent reaches it without passing through FastAPI.
    g.box("ext-zone", "ext-users-zone", "Callers", 20, 120, 240, 350)
    g.box("ext-actor", "ext-actor", spec["actor"], 88, 50, 65, 52, parent="ext-zone")
    g.box(
        "ext-note", "ext-note",
        "Browser only. The page holds\nno credential and never learns\nthe Foundry endpoint.",
        14, 118, 212, 66, parent="ext-zone",
    )
    g.box("ext-plat", "biz-foundry-badge", "", 105, 205, 32, 32, parent="ext-zone")
    g.box(
        "ext-plat-label", "key-t0",
        "Foundry platform",
        14, 244, 212, 24, parent="ext-zone",
    )
    g.box(
        "ext-plat-note", "ext-note",
        "Playground, SDK, or any caller\nspeaking Responses 2.0 to the\nregistered agent.",
        14, 270, 212, 66, parent="ext-zone",
    )

    # -------------------------------------------------------------------- key
    g.box("key", "key", "Key", 20, 500, 250, 148)
    g.box("key-s0", "key-s0", "", 12, 44, 18, 12, parent="key")
    g.box("key-t0", "key-t0", f"{sol.capitalize()} solution objects", 38, 38, 200, 30, parent="key")
    g.box("key-s1", "key-s1", "", 12, 78, 18, 12, parent="key")
    g.box("key-t1", "key-t0", "Shared platform - reused, never created", 38, 72, 200, 30, parent="key")
    g.box("key-s2", "key-s2", "", 12, 112, 18, 12, parent="key")
    g.box("key-t2", "key-t0", "Simulated - no external call, no money", 38, 106, 200, 30, parent="key")

    g.box("shape-note", "shape-note", spec["shape"], 20, 670, 250, 180)

    # The honesty note. Everything named in the first paragraph is absent from the drawing
    # because it is absent from the code. The second paragraph is there because three of
    # the things the first paragraph used to list stopped being absent, and a list of
    # absences is the one kind of label that reads as more careful the longer it goes
    # unchecked -- see `DENIABLE` in `check_diagrams.py`.
    g.box(
        "scope-note", "scope-note",
        "Not present, because not used: VNet, Key Vault, API Management, Front Door, Service Bus, "
        "Event Hubs, Functions, AKS, Static Web Apps, knowledge base, AI Search. Every interaction "
        "is synchronous request and response, so nothing needs a queue.\n\n"
        "A Foundry toolbox, four skills and a memory store were on that list until they were built. "
        "They are drawn in the band across the bottom, and views 03 and 04 show what is inside them.",
        20, 862, 260, 200,
    )

    # ------------------------------------------------------------ subscription
    g.box("sub-1", "sub-1", "Azure Subscription", 280, 120, 2050, 1470)
    g.box("sub-icon", "sub-icon", "", -6, -14, 48, 48, parent="sub-1")
    g.box("rg-1", "rg-1", "Azure resource group (shared)", 30, 50, 1990, 1380, parent="sub-1")
    g.box("rg-icon", "rg-icon", "", -6, -14, 48, 48, parent="rg-1")

    # ------------------------------------------------------- request surfaces
    #
    # The finding that produced this view: these two are peers. Neither calls the other.
    g.box("surf-zone", "pres-zone", "Request Surfaces", 30, 60, 500, 755, parent="rg-1")

    # The icon sits *inside* a titled box rather than beside it. With `labelPosition=right`
    # the label is drawn outside the cell's own bounds, so an edge leaving the icon's right
    # side is routed straight through its own caption -- which is what the first export did.
    box_style = S("gw") + "align=left;spacingLeft=64;verticalAlign=middle;"
    icon_only = re.sub(r"(verticalLabelPosition|labelPosition|align|verticalAlign)=[^;]+;", "", S("pres-api"))

    g.box("s-api-box", None, f"{spec['api']}\nAzure Container Apps   -   one app, two jobs",
          18, 64, 462, 64, parent="surf-zone", style=box_style)
    g.box("s-api", None, "", 10, 9, 46, 46, parent="s-api-box", style=icon_only)
    g.box(
        "s-api-detail", "pres-detail",
        "It serves the built React SPA as static files from the same\n"
        "origin, so there is no second host, no CORS surface and no\n"
        "separate deploy step for the front end.\n\n"
        "It then answers /api/chat, /api/chat/stream and\n"
        "/api/feedback by calling the concierge in its own process.\n"
        "There is no outbound HTTP client in this service: it does\n"
        "not call the agent, because it is the agent.\n\n"
        "The user id arrives as x-client-user-id and is bound in\n"
        "middleware, never as a tool argument - see view 06 for what\n"
        "that does and does not defend against.",
        20, 142, 458, 250, parent="surf-zone",
    )
    agent_icon_only = re.sub(r"(verticalLabelPosition|labelPosition|align|verticalAlign)=[^;]+;", "", S("agent-icon"))
    g.box("s-agent-box", None, f"{spec['agent']}\nFoundry-hosted container   -   Responses 2.0",
          18, 412, 462, 64, parent="surf-zone", style=box_style)
    g.box("s-agent", None, "", 10, 9, 46, 46, parent="s-agent-box", style=agent_icon_only)
    g.box(
        "s-agent-detail", "pres-detail",
        "The same package built as a Foundry-hosted container.\n"
        "host.py serves the Responses protocol instead of FastAPI\n"
        "and constructs the identical concierge object.\n\n"
        "Where the API degrades to the offline planner when the\n"
        "model is unreachable, this process refuses to start. A\n"
        "hosted agent that quietly answers from rules looks exactly\n"
        "like a working deployment while every quality number\n"
        "measured against it measures the wrong system.",
        20, 490, 458, 210, parent="surf-zone",
    )

    # ------------------------------------------------------------- agentic core
    g.box("core-zone", "biz-zone", "Agentic Core", 560, 60, 720, 755, parent="rg-1")
    g.box(
        "core-note", "agent-note",
        "One object, constructed by both surfaces above and shared by neither at run time. "
        "This is the whole of the agent: no gateway stands between a surface and the core, and no "
        "sub-agent stands between the core and the work. Its tool surface has two halves - the "
        "in-image functions listed below, and the Foundry toolbox in the band at the bottom, on "
        "one MCP session opened at start-up.",
        22, 48, 672, 62, parent="core-zone",
    )
    g.box(
        "core-agent", "agent-box",
        f"Microsoft Agent Framework  -  Agent      ({spec['tool_count']} in-image tools, registered by reflection)",
        22, 114, 672, 570, parent="core-zone",
    )
    g.box(
        "core-chat", "agent-row-3",
        "FoundryChatClient  +  DefaultAzureCredential   ->   one model deployment",
        20, 40, 632, 44, parent="core-agent",
    )
    g.box(
        "core-chat-note", "agent-note",
        "The managed identity calls the model directly from this process. The credential is never in "
        "the page and never in an environment variable.",
        20, 88, 632, 34, parent="core-agent",
    )

    y = 128
    for i, (group, names) in enumerate(spec["tool_groups"]):
        h = 32 if "\n" not in names else 46
        g.box(f"core-tool-{i}", "cont-0", f"{group}:  {names}", 20, y, 632, h, parent="core-agent")
        y += h + 5

    g.box("core-inv", "db-box", spec["catalogue"], 20, y + 4, 632, 70, parent="core-agent")
    g.box("core-sim", "agent-sim", spec["simulated"], 20, y + 80, 632, 74, parent="core-agent")

    g.box(
        "core-foot", "agent-note",
        "Guardrails are code in this process, not a platform policy: prompt-injection scanning on "
        "untrusted text, a confirmation gate before any state-changing action, and output validation. "
        "See view 06.",
        22, 694, 672, 50, parent="core-zone",
    )

    # -------------------------------------------------------- Foundry platform
    g.box("plat-zone", "biz-foundry", "Microsoft Foundry   (shared - reused, never created)", 1310, 60, 650, 330, parent="rg-1")
    g.box("plat-badge", "biz-foundry-badge", "", 10, 8, 32, 32, parent="plat-zone")
    g.box("plat-proj", "gw", "Foundry project   -   one, shared with other workloads", 24, 50, 600, 44, parent="plat-zone")
    g.box(
        "plat-model", "agent-row-0",
        "Model deployment\nused at run time, not created here",
        24, 108, 290, 56, parent="plat-zone",
    )
    g.box(
        "plat-agent", "agent-row-0",
        f"{spec['agent']}\nregistered agent, versioned by deploy",
        328, 108, 296, 56, parent="plat-zone",
    )
    g.box(
        "plat-note", "agent-note",
        "The project is referenced by endpoint and reused. Nothing here creates a project, an "
        "account or a deployment, and a test fails the build if the template tries to. The toolbox, "
        "the skills and the memory store inside it are this solution's own - see the band below.\n\n"
        "The agent name is an upsert key: registering under a name another workload owns overwrites "
        "it without an error, which is why the name is namespaced to this solution and logged at "
        "start-up.",
        24, 176, 600, 136, parent="plat-zone",
    )

    # ------------------------------------------------------------- data layer
    g.box("data-zone", "data-zone", "Data Layer", 1310, 420, 650, 370, parent="rg-1")
    g.box("data-cosmos", "data-cosmos", "Azure Cosmos DB\naccount (shared)", 30, 86, 65, 52, parent="data-zone")
    g.box(
        "data-cosmos-note", "ai-note",
        "Serverless.\nEntra-only data plane.\nNo key exists.",
        8, 196, 150, 70, parent="data-zone",
    )
    g.box("db-box", "db-box", f"{spec['database']}   (database)", 180, 52, 440, 44, parent="data-zone")
    for i, name in enumerate(spec["containers"]):
        col, row = i % 2, i // 2
        g.box(f"cont-{i}", "cont-0", name, 180 + col * 225, 108 + row * 44, 215, 36, parent="data-zone")
    g.box("data-note", "data-note", spec["data_note"], 180, 248, 440, 90, parent="data-zone")

    # ------------------------------------------- the other half of the tool surface
    #
    # Read off the running system, not off intent: the allow-list from
    # `agent.py:TOOLBOX_ALLOWED_TOOLS`, the skill names from `toolbox.yaml`, the store
    # name and its two models from `scripts/provision_memory.py`.
    #
    # It is a full-width band rather than a tier inside the Foundry zone above because it
    # is the other half of what the Agentic Core column lists, and the two halves should
    # be read against each other. Green tiles are this solution's own objects and blue
    # ones are shared with the project, which is the key panel's existing distinction.
    #
    # The title is left-aligned rather than centred, and short. Centred, it ran from
    # roughly x=465 to x=1525 of this band -- and the MCP edge drops into the band at
    # x=761, straight through the middle of it. A render showed the word "tool" with an
    # arrowhead label sitting on top of it. Nothing in the XML says that; only the PNG
    # does. The clause the title lost is the first sentence of the caption below.
    g.box("pobj", "biz-zone",
          "The other half of the tool surface",
          30, 830, 1930, 310, parent="rg-1",
          style=S("biz-zone") + "align=left;spacingLeft=52;")
    g.box("pobj-badge", "biz-foundry-badge", "", 10, 8, 32, 32, parent="pobj")
    g.box(
        "pobj-cap", "agent-note",
        "Foundry project objects, versioned outside the container image. "
        "Created by this solution inside the shared project, and reached over MCP on the session the core opens at "
        "start-up. A toolbox version is immutable and the default moves only on publish, so a skill can be rewritten "
        "and promoted without rebuilding the image or redeploying the agent. If that session cannot be opened the "
        "process still starts, emits a toolbox_unavailable guardrail event and serves the in-image tools alone. Every "
        "name carries the ac- prefix because another workload in the same project already owns names that differ from "
        "these by that prefix alone.",
        30, 44, 1870, 48, parent="pobj",
    )

    COL_W, COL_X = 608, (30, 671, 1312)
    g.box("pobj-tbx", "biz-foundry", "Foundry Toolbox", COL_X[0], 98, COL_W, 196, parent="pobj")
    g.box("pobj-tbx-main", "agent-row-0", f"{spec['toolbox']}\nversion 2 is the default", 18, 40, 572, 40, parent="pobj-tbx")
    g.box("pobj-tbx-conn", "agent-row-3", "Web context, from a connection the project already had",
          18, 86, 572, 30, parent="pobj-tbx")
    for i, name in enumerate(spec["web"]):
        g.box(f"pobj-tbx-{i}", "cont-0", name, 18 + i * 194, 122, 184, 30, parent="pobj-tbx")
    g.box(
        "pobj-tbx-note", "ai-note",
        "The connection publishes ten tools and three are allow-listed. Page fetch is not one of them: a fetched page "
        "is an injection carrier, and a skill cannot police bytes the model has already read.",
        18, 158, 572, 32, parent="pobj-tbx",
    )

    g.box("pobj-skl", "biz-foundry", "Skills   -   attached by reference", COL_X[1], 98, COL_W, 196, parent="pobj")
    g.box("pobj-skl-main", "agent-row-0", "4 skills, no version pinned\npromoted without an image build",
          18, 40, 572, 40, parent="pobj-skl")
    for i, name in enumerate(spec["skills"]):
        g.box(f"pobj-skl-{i}", "cont-0", name, 18 + (i % 2) * 290, 86 + (i // 2) * 36, 282, 30, parent="pobj-skl")
    g.box(
        "pobj-skl-note", "ai-note",
        "Names, one-line descriptions and triggers are in the prompt; the model pulls a body on demand with "
        "load_skill, read_skill_resource and run_skill_script. The first two need no approval.",
        18, 158, 572, 32, parent="pobj-skl",
    )

    g.box("pobj-mem", "biz-foundry", "Foundry Memory", COL_X[2], 98, COL_W, 196, parent="pobj")
    g.box("pobj-mem-main", "agent-row-0", f"{spec['store']}\nmemory store, scoped to one user", 18, 40, 572, 40, parent="pobj-mem")
    for i, name in enumerate(("chat   gpt-5.4", "embeddings   text-embedding-3-small")):
        g.box(f"pobj-mem-{i}", "cont-0", name, 18 + i * 290, 86, 282, 30, parent="pobj-mem")
    g.box("pobj-mem-run", "agent-row-3", "Extraction and retrieval run in the platform, not in this image",
          18, 122, 572, 30, parent="pobj-mem")
    g.box(
        "pobj-mem-note", "ai-note",
        "This is recall across sessions. The durable preference profile is a different thing and is still written by "
        "in-image tools into the profiles container - see view 05.",
        18, 158, 572, 32, parent="pobj-mem",
    )

    # --------------------------------------------------------- cross-cutting
    g.box("global-zone", "global-zone", "Global / Cross-Cutting Services", 30, 1164, 1930, 195, parent="rg-1")
    g.box("g-entra", "g-entra", "Microsoft Entra ID", 220, 55, 65, 52, parent="global-zone")
    g.box("g-mi", "g-mi", "Managed identity", 660, 55, 65, 52, parent="global-zone")
    g.box("g-appi", "g-appi", "Application Insights (shared)", 1100, 55, 65, 52, parent="global-zone")
    g.box("g-acr", "g-acr", "Azure Container Registry", 1540, 55, 65, 52, parent="global-zone")
    g.box(
        "global-note", "global-note",
        "All four are shared with the other solution and with workloads outside this project. Entra "
        f"authenticates the workload identity, not the end user - see view 06. Telemetry from this "
        f"solution is separated by cloud_RoleName = {spec['agent']}, by the span attribute "
        f"ac.solution = {sol} and by the build stamp - see view 07. Telemetry and managed-identity "
        "edges are deliberately not drawn here; they would cross every zone.",
        30, 148, 1860, 40, parent="global-zone",
    )

    # -------------------------------------------------------------------- edges
    #
    # Seven edges in the old view; six here, and two of those say "in process". That
    # collapse is the finding: the request path had five hops drawn and has one.
    #
    # The sixth is the one that came back. It leaves the *zone* rather than the agent box,
    # because an edge exiting the agent box at its own bottom edge is routed straight
    # through the guardrail footnote -- which only a render shows.
    #
    # The ACR-to-agent edge is not drawn. Nor are the telemetry and managed-identity
    # edges -- for the reason already given in `global-note`: they originate in every
    # zone and drawing them turns the view into a mesh. Views 06 and 07 draw them.
    g.edge("e-user-api", "e-user-web", "HTTPS", "ext-actor", "s-api-box",
           "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
    g.edge("e-plat-agent", "e-user-web", "", "ext-plat", "s-agent-box",
           "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
    g.edge("e-api-core", "e-api-gw", "in process", "s-api-box", "core-agent",
           "exitX=1;exitY=0.5;entryX=0;entryY=0.25;")
    g.edge("e-agent-core", "e-api-gw", "in process", "s-agent-box", "core-agent",
           "exitX=1;exitY=0.5;entryX=0;entryY=0.75;")
    g.edge("e-core-model", "e-agent-cosmos", "model calls", "core-chat", "plat-model",
           "exitX=1;exitY=0.5;entryX=0;entryY=0.5;")
    g.edge("e-core-cosmos", "e-agent-cosmos", "reads and writes state", "core-agent", "data-cosmos",
           "exitX=1;exitY=0.6;entryX=0;entryY=0.5;", label_dy=-34)
    g.edge("e-core-tools", "e-agent-cosmos", "MCP", "core-zone", "pobj-tbx",
           "exitX=0.28;exitY=1;entryX=0.5;entryY=0;", label_t=-0.7, label_dy=-18)

    return g.render(f"{spec['slug'].capitalize()} solution architecture", f"{spec['slug']}-solution-architecture")


def main() -> int:
    # The style pool is a separate file, never the output. Reading the output made the
    # first run destroy its own input; see "Where the styles come from" at the top.
    for spec, stem in ((TRAVEL, "01-solution-architecture-travel"),
                       (SHOPPING, "02-solution-architecture-shopping")):
        styles = HERE / f"_{stem}.styles.drawio"
        if not styles.exists():
            print(f"missing style pool: {styles.name}")
            return 1
        path = HERE / f"{stem}.drawio"
        out = build(spec, styles)
        path.write_text(out, encoding="utf-8")
        print(f"rewrote {path.name}  ({len(out):,} chars)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
