#!/usr/bin/env python
"""Generate the two implemented Decision-1 source-flow views.

The API and Responses host instantiate the same composition independently; the
logical detail panel is not a third runtime or an API-to-host proxy. The dated
rollout footer is evidence from docs/12, not a new deployment verification.

Reuse the project's embedded Azure icons. Source-only tests compare specialist
partitions with orchestration.py without importing application configuration.
Export PNG at scale 2, keeping the canvas below draw.io's ~32 Mpx clipping limit.
Use the native draw.io executable, not the WinGet shim, and verify the exports.
"""

from __future__ import annotations

import base64
import html
import json
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
DRAWIO = HERE / "drawio"
ICONS = HERE / "icons"

# Microsoft-standard neutrals on white, per the palette the rest of this document set
# uses: black text, one blue for anything that carries meaning, grey for qualifiers.
INK = "#242424"
SOFT = "#616161"
BLUE = "#0F6CBD"
ZONE_FILL = "#EBF3FC"
ZONE_LINE = "#91C2E8"
PANEL_FILL = "#FFFFFF"
PANEL_LINE = "#D6E8F7"
GATE_FILL = "#FFF8E6"
GATE_LINE = "#E8B923"
ERROR = "#A4262C"

ICON = 65


def icon_uri(name: str) -> str:
    """Embed an extracted icon as a data URI.

    Read fresh from disk on every call rather than cached at import: the map is small,
    and a stale icon in a generated diagram is the kind of thing nobody notices until it
    is published.
    """
    names = json.loads((ICONS / "names.json").read_text(encoding="utf-8"))
    key = names.get(name)
    if not key:
        raise SystemExit(f"no icon named {name!r} in icons/names.json")
    svg = (ICONS / f"{key}.svg").read_text(encoding="utf-8")
    return "data:image/svg+xml," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def esc(value: str) -> str:
    """XML-escape a label, turning newlines into the literal `<br>` draw.io needs.

    An actual newline character renders as a space with `html=1`, silently collapsing a
    two-line label onto one line -- which is invisible in the source and obvious only in
    the export.
    """
    return html.escape(value).replace("\n", "&lt;br&gt;")


def cell(cid: str, value: str, style: str, x: int, y: int, w: int, h: int) -> str:
    return (
        f'        <mxCell id="{cid}" value="{value}" style="{style}" vertex="1" parent="1">\n'
        f'          <mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>\n'
        f"        </mxCell>\n"
    )


def zone(cid: str, label: str, x: int, y: int, w: int, h: int, dashed: int = 0,
         fill: str = ZONE_FILL, line: str = ZONE_LINE, size: int = 19,
         spacing_left: int = 16) -> str:
    """A perimeter: subscription, resource group, application boundary, layer.

    `spacing_left` exists for the one boundary that carries a mark in its corner: the
    title has to start clear of the icon, and padding the string with spaces would put
    the gap inside the label where a later edit would silently eat it.
    """
    style = (
        f"rounded=1;arcSize=4;whiteSpace=wrap;html=1;fillColor={fill};"
        f"strokeColor={line};dashed={dashed};dashPattern=8 6;strokeWidth=2;"
        f"fontColor={INK};fontSize={size};fontStyle=1;verticalAlign=top;align=left;"
        f"spacingLeft={spacing_left};spacingTop=10;container=1;collapsible=0;"
    )
    return cell(cid, esc(label), style, x, y, w, h)


def panel(cid: str, label: str, x: int, y: int, w: int, h: int) -> str:
    """A named layer inside the perimeter."""
    return zone(cid, label, x, y, w, h, 1, ZONE_FILL, ZONE_LINE, 20)


def glyph(cid: str, name: str, title: str, note: str, cx: int, y: int,
          size: int = ICON) -> str:
    """An icon, optionally with a bold name and a grey qualifier under it.

    The label rides on the icon cell rather than in a separate text cell so the two can
    never drift apart -- which is precisely how the source file this icon set came from
    ended up with labels sitting on cells other than the pictures they describe.

    Escaping happens in two passes and the order matters. `html.escape` first, so any
    ampersand in the caption becomes an entity; then every markup character of the
    wrapper itself -- angle brackets *and* the quotes around the font colour -- so
    draw.io receives `&lt;b&gt;` in the attribute and renders `<b>`.

    The quotes are not a detail. A raw `"` inside a `value="..."` attribute closes it,
    the rest of the file stops being well-formed, and draw.io renders the handful of
    cells before the break and exits 0. The first run of this generator emitted three
    cells out of forty and reported success.
    """
    label = f"<b>{html.escape(title)}</b>" if title else ""
    if note:
        lead = "<br>" if label else ""
        label += f'{lead}<font color="{SOFT}">{html.escape(note)}</font>'
    style = (
        f"shape=image;html=1;aspect=fixed;imageAspect=1;image={icon_uri(name)};"
        f"verticalLabelPosition=bottom;verticalAlign=top;labelPosition=center;"
        f"align=center;fontColor={INK};fontSize=17;labelBackgroundColor=none;"
    )
    value = (
        label.replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )
    return cell(cid, value, style, cx - size // 2, y, size, 52 if size == ICON else size)


def text(cid: str, value: str, x: int, y: int, w: int, size: int, bold: int = 0,
         color: str = INK, align: str = "left", h: int | None = None) -> str:
    style = (
        f"text;html=1;fontSize={size};fontColor={color};fontStyle={bold};"
        f"align={align};verticalAlign=top;whiteSpace=wrap;"
    )
    return cell(cid, esc(value), style, x, y, w, h or size + 14)


def box(cid: str, label: str, x: int, y: int, w: int, h: int,
        fill: str = PANEL_FILL, line: str = PANEL_LINE, size: int = 17,
        bold: int = 1, dashed: bool = False) -> str:
    style = (
        f"rounded=1;arcSize=8;whiteSpace=wrap;html=1;fillColor={fill};"
        f"strokeColor={line};fontColor={INK};fontSize={size};fontStyle={bold};"
        f"verticalAlign=middle;align=center;dashed={int(dashed)};"
    )
    return cell(cid, esc(label), style, x, y, w, h)


def card(cid: str, title: str, body: str, x: int, y: int, w: int, h: int,
         icon: str = "", optional: bool = False, danger: bool = False) -> str:
    line = ERROR if danger else GATE_LINE if optional else PANEL_LINE
    fill = GATE_FILL if optional else PANEL_FILL
    result = box(cid, "", x, y, w, h, fill, line, dashed=optional)
    inset = 100 if icon else 16
    if icon:
        result += glyph(f"{cid}_icon", icon, "", "", x + 50, y + 22)
    result += text(f"{cid}_title", title, x + inset, y + 14, w - inset - 16,
                   20, 1, ERROR if danger else INK, h=30)
    result += text(f"{cid}_body", body, x + inset, y + 48, w - inset - 16,
                   17, color=SOFT, h=h - 58)
    return result


def edge(cid: str, src: str, dst: str, label: str = "", dashed: int = 0,
         exit_xy: tuple[float, float] | None = None,
         entry_xy: tuple[float, float] | None = None,
         dx: int = 0, dy: int = -18,
         points: list[tuple[int, int]] | None = None,
         association: bool = False, bidirectional: bool = False,
         color: str = BLUE, label_position: float = 0) -> str:
    """One arrow, labelled in blue like the numbered path it belongs to.

    Waypoints are forced wherever the orthogonal router would otherwise drive a line
    through a panel it has no business crossing; left to itself it picks the midpoint
    corridor, which on this canvas runs straight through the Foundry boundary.
    """
    style = (
        f"edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeColor={color};"
        f"strokeWidth=2;dashed={1 if association else dashed};"
        f"dashPattern={'1 4' if association else '6 5'};fontSize=15;fontStyle=1;"
        f"fontColor={color};endArrow={'none' if association else 'blockThin'};endFill=1;"
        f"startArrow={'blockThin' if bidirectional else 'none'};startFill=1;"
        f"labelBackgroundColor=#FFFFFF;"
    )
    if exit_xy:
        style += f"exitX={exit_xy[0]};exitY={exit_xy[1]};exitDx=0;exitDy=0;"
    if entry_xy:
        style += f"entryX={entry_xy[0]};entryY={entry_xy[1]};entryDx=0;entryDy=0;"
    route = ""
    if points:
        route = (
            '            <Array as="points">\n'
            + "".join(f'              <mxPoint x="{px}" y="{py}"/>\n' for px, py in points)
            + "            </Array>\n"
        )
    return (
        f'        <mxCell id="{cid}" value="{esc(label)}" style="{style}" '
        f'edge="1" parent="1" source="{src}" target="{dst}">\n'
        f'          <mxGeometry x="{label_position}" y="0" relative="1" as="geometry">\n'
        f"{route}"
        f'            <mxPoint x="{dx}" y="{dy}" as="offset"/>\n'
        f"          </mxGeometry>\n"
        f"        </mxCell>\n"
    )


def wrap(name: str, diagram_id: str, body: str, w: int, h: int) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<mxfile host="app.diagrams.net">\n'
        f'  <diagram name="{name}" id="{diagram_id}">\n'
        f'    <mxGraphModel dx="2400" dy="1400" grid="0" gridSize="10" guides="1" '
        f'tooltips="1" connect="1" arrows="1" fold="1" page="0" pageScale="1" '
        f'pageWidth="{w}" pageHeight="{h}" math="0" shadow="0" background="#FFFFFF">\n'
        "      <root>\n"
        '        <mxCell id="0"/>\n'
        '        <mxCell id="1" parent="0"/>\n'
        f"{body}"
        "      </root>\n"
        "    </mxGraphModel>\n"
        "  </diagram>\n"
        "</mxfile>\n"
    )


SPEC = {
    "travel": dict(
        pretty="Travel",
        actor="Traveller",
        n_tools=20,
        specialists=(
            ("offers", "Offers", 6, "Destinations, flights,\nhotels, activities, compare"),
            ("itinerary", "Itinerary", 5, "Create, add/remove,\nread, day plan"),
            ("budget", "Budget", 3, "Price, check budget,\nestimate trip costs"),
            ("booking", "Booking", 3, "Prepare, confirm,\nread sandbox booking"),
        ),
        gate=("request_booking", "confirm_booking"),
        catalogue="destinations.json",
        containers="itineraries, bookings,\nprofiles, sessions,\nconfirmations, annotations",
        transaction="booking",
    ),
    "shopping": dict(
        pretty="Shopping",
        actor="Shopper",
        n_tools=24,
        specialists=(
            ("offers", "Offers", 8, "Catalogue, reviews,\ncompare, recommend"),
            ("inventory", "Inventory", 1, "check_availability\nStock and shipping"),
            ("cart_pricing", "Cart & Pricing", 8, "Cart, totals,\npromotions, budget"),
            ("orders", "Orders", 4, "Prepare, confirm, cancel,\nread sandbox order"),
        ),
        gate=("request_checkout", "confirm_checkout"),
        catalogue="categories.json",
        containers="carts, orders,\nprofiles, sessions,\nconfirmations, annotations",
        transaction="order",
    ),
}

W, H = 2960, 2190


def build(solution: str) -> str:
    s = SPEC[solution]
    agent = f"{solution}-concierge-agent"
    app = f"ac-{solution}-api"
    db = f"ac-{solution}"
    gate_tool, commit_tool = s["gate"]

    b = ""
    b += text("title", f"{s['pretty']} Concierge - Implemented Decision-1 Flow",
              40, 24, 2850, 34, 1, h=48)
    b += text("subtitle",
              "Two independent runtimes | One coordinator + four specialists per runtime | "
              "Simulated inventory and sandbox transactions only",
              40, 82, 2850, 20, color=SOFT, h=34)
    b += zone("subscription", "Azure Subscription", 340, 140, 2570, 1830,
              fill="#EBF3FB", line="#B5D4F0", size=22)
    b += zone("resource_group", "Resource Group", 370, 190, 2510, 1745,
              fill="#E1ECF7", line="#A8C8E8", size=21)
    b += zone("perimeter", "Application scope - logical perimeter, not a VNet",
              400, 240, 2450, 1510, 1, size=19)
    b += zone("external", "External callers", 40, 285, 240, 475, 1,
              "#F0F7FE", "#B5D4F0")
    b += glyph("browser_icon", "user", "", "", 160, 345)
    b += box("browser", f"{s['actor']} browser\nReact / Vite UI", 60, 420, 200, 70,
             size=18)
    b += glyph("caller_icon", "developer", "", "", 160, 555)
    b += box("caller", "Foundry Responses\nclient / harness", 60, 630, 200, 70, size=18)

    b += card("api", app, "A | SPA + FastAPI BFF\nIn-process agent composition\nAlso: POST /api/chat",
              440, 325, 410, 165, "container-app")
    b += zone("foundry_host", "Microsoft Foundry - runtime B", 440, 590, 410, 230, 1,
              "#D6E5F4", "#3B8ED0", 19, 42)
    b += glyph("foundry_host_badge", "foundry", "", "", 440, 566, 48)
    b += card("host", agent,
              "ResponsesHostServer\nIndependent agent composition\nDemo owner; end-user identity unverified",
              460, 640, 370, 155)
    b += text("runtime_legend",
              "A and B construct separate instances.\nDotted lines map code, not requests.\nThe API does not call the hosted agent.",
              440, 505, 410, 16, color=SOFT, h=60)

    b += panel("composition", "Logical composition - separate instance in A and B",
               890, 290, 1300, 1430)
    b += text("composition_note",
              "Optional multi-agent mode | Microsoft Agent Framework | "
              "Solid arrows: work/results; dotted links: instance mapping",
              920, 340, 1240, 17, color=SOFT, h=31)
    b += card("scope", "Original request",
              "Original user text\nOwner + session + turn\nScoped facts, not invented state",
              920, 395, 315, 125)
    b += card("route", "1 | Decision choice",
              "Select the first necessary specialist\nG0: input/session noul when enabled\nLow confidence: coordinator clarifies",
              1305, 395, 395, 125)
    b += card("coordinator", "2 | Coordinator",
              "Force first delegation, or clarify\n3 preference tools; governed context\nSubsequent work follows dependencies",
              1770, 395, 390, 125)
    b += box("agents", "", 910, 645, 1260, 140, ZONE_FILL, ZONE_LINE)
    for index, (role, title, count, detail) in enumerate(s["specialists"]):
        x = 925 + index * 310
        b += card(f"specialist_{role}", f"{title} | {count} tool{'s' if count != 1 else ''}",
                  detail, x, 665, 285, 105)
        b += edge(f"delegate_{role}", "coordinator", f"specialist_{role}",
                  f"delegate_{role}", exit_xy=(0.15 + index * 0.2, 1), entry_xy=(0.5, 0),
                  points=[(1828 + index * 78, 550 + index * 25),
                          (x + 142, 550 + index * 25)])
        b += edge(f"tools_{role}", f"specialist_{role}", "tool_bus",
                  exit_xy=(0.5, 1), entry_xy=((x + 142 - 920) / 1240, 0), dy=0)
    b += box("tool_bus",
             f"3 | Scoped tool dispatch - {s['n_tools']} domain tools, including 3 preference tools; "
             "rank_candidates is additional",
             920, 810, 1240, 50, size=18)
    b += card("reads", "3R | Retrieve, then rank",
              f"Simulated catalogue; scoped IDs + TTL\nrank_candidates: 2-5 current IDs\nDecision score: relative fit, 0-4",
              920, 915, 365, 120)
    b += card("action", "3W | Proposed mutation",
              "Decision noul BEFORE execution\nIncludes drafts and preference writes\nA positive score is not authorization",
              1355, 915, 365, 120)
    b += card("domain", "Authoritative domain checks",
              "Owner, scope, valid IDs, expiry/stock\nExact arithmetic, content and budget\nDraft changes do not need commit consent",
              1790, 915, 370, 120)
    b += card("reuse", "4 | Screen before model reuse - G1 / G2",
              "noul: every tool result AND each specialist summary\n"
              "G1 returns to the calling model; G2 returns to the coordinator\n"
              "Repeated per result, not once per turn. OFF: pass through.\n"
              "Unavailable/invalid assessments halt when guards are enabled.",
              920, 1115, 750, 150, optional=True)
    b += card("commit", f"Commit only: {commit_tool}",
              "Original user's approval in a LATER turn\n"
              "Server-issued, expiring, single-use token\n"
              "Bound content + total; owner/session\n"
              f"Commit sandbox {s['transaction']} only",
              1790, 1115, 370, 150)
    b += text("hold_note", f"{gate_tool} prepares the hold and quoted total.\n"
              "Return the proposal; the original user approves on a later turn.",
              920, 1285, 740, 17, color=SOFT, h=45)
    b += card("synthesis", "5 | Coordinator final answer",
              "Compose from returned evidence, or answer / clarify without delegation\n"
              "Generative prose and explanations - never a Decision-1 rationale",
              920, 1350, 750, 100)
    b += card("final", "G3 | Buffer + assess",
              "noul: safety; score: grounding / utility\n"
              "Same-turn domain evidence only\n"
              "OFF: pass through without assessment",
              1790, 1350, 370, 120, optional=True)
    b += card("result", "6 | Return through the originating runtime",
              "API: SSE activity events + final full answer (not answer-token streaming)\n"
              "Hosted: Responses output | Sandbox result or explicit failure status",
              920, 1530, 750, 100)
    b += card("halt", "Failure: halt / reconcile",
              "Completed write? Reconcile; no rollback.\n"
              "No automatic retry/replay; return status",
              1790, 1530, 370, 100, danger=True)
    b += text("scope_note",
              "Agents-as-tools: logical scope, not process isolation. Own clients/sessions; "
              "store=False, propagate_session=False; no inherited history/providers.\n"
              "Shared owner/turn call, deadline and byte bounds; no parallel writes. "
              "Reserve result-screening and final-assessment capacity before work.",
              920, 1665, 1240, 16, color=SOFT, h=47)

    b += card("catalogue", "Local simulated supply",
              f"Derived from {s['catalogue']}\n"
              "In-process deterministic inventory\nNo live suppliers or payment processor",
              440, 855, 410, 135)
    b += panel("data", "Cloud data - both runtimes", 440, 1030, 410, 280)
    b += glyph("cosmos_icon", "cosmos-db", "", "", 490, 1095)
    b += text("cosmos_title", "Azure Cosmos DB", 540, 1085, 290, 21, 1, h=30)
    b += text("cosmos_db", f"Shared account | {db}", 540, 1120, 290, 17, h=27)
    b += text("cosmos_containers", s["containers"] + "\n/userId partition; cache TTL\n"
              "Profile preferences; no domain transcripts",
              460, 1170, 370, 17, color=SOFT, h=124)
    b += card("evaluation", "Evaluation and feedback",
              "Offline harness + saved-event scorers\n"
              "Manual labels; development / held-out\n"
              "Baseline vs optimized rubric\n"
              "Cost, latency and scoped usage\n\n"
              "Model accuracy: PENDING\nCloud E2E / release: PENDING\n"
              "No claimed optimization gain",
              440, 1350, 410, 370)

    b += zone("foundry_services", "Microsoft Foundry - same project services",
              2220, 290, 590, 650, 1, "#D6E5F4", "#3B8ED0", 20, 42)
    b += glyph("foundry_services_badge", "foundry", "", "", 2220, 266, 48)
    b += card("generative", "Configured generative model",
              "AC_MODEL_DEPLOYMENT\nConversation, tool calls, explanations\nUsed by coordinator and all specialists",
              2250, 355, 530, 135, "model")
    b += card("decision", "Microsoft-Decision-1",
              "Numerical Decision API | model v1\nchoice / score / noul; no prose rationale\n"
              "Routing, ranking, action checks + G0-G3",
              2250, 535, 530, 155, "model")
    b += text("decision_endpoint",
              "/providers/microsoft/v1/systemone\nAccount route, not Chat/Responses; configured deployment name",
              2250, 710, 530, 17, color=SOFT, h=55)
    b += card("platform", "Optional coordinator context",
              f"ac-{solution}-tools: read-only MCP + 4 skills\n"
              "Native Foundry Memory: OFF in candidates\n"
              "Cosmos profile preferences remain separate",
              2250, 785, 530, 130)
    b += card("guard_mode", "Guard mode - G0 / G1 / G2 / G3",
              "AC_DECISION_GUARDRAILS_MODE\n"
              "off (default) | observe | enforce\n"
              "Observe records low scores; enforce blocks low scores.\n"
              "Malformed / unavailable: halt in both enabled modes.\n"
              "Provisional: safe probability .95; quality 3/4.\n"
              "Routing, ranking and action checks remain with guards OFF.",
              2220, 975, 590, 225, optional=True)
    b += card("evidence", "Ephemeral factual evidence",
              "Redacted, same-turn domain tool results only\n"
              "Specialist summaries are NOT factual ground truth",
              2220, 1240, 590, 100)
    b += card("bounds", "Decision bounds and explicit modes",
              "Provisional routing: probability >= .80; margin >= .15.\n"
              "Low confidence: answer / clarify; no specialist handoff.\n"
              "Typed answers, bounded calls / bytes / deadline.\n"
              "No automatic Decision network retry or hidden fallback.\n\n"
              "Offline baseline: no model, same deterministic tools.\n"
              "Decision-enabled startup refuses an offline bypass.\n"
              "AI Search: reserved index names; no client queries.",
              2220, 1380, 590, 340)

    b += edge("browser_request", "browser", "api", "POST /api/chat/stream",
              exit_xy=(1, 0.25), entry_xy=(0, 0.55), dy=-20)
    b += edge("browser_response", "api", "browser", "SSE activity + answer",
              exit_xy=(0, 0.85), entry_xy=(1, 0.8), dy=20)
    b += edge("host_request", "caller", "host", "Responses request",
              exit_xy=(1, 0.25), entry_xy=(0, 0.32), dy=-20)
    b += edge("host_response", "host", "caller", "Responses output",
              exit_xy=(0, 0.7), entry_xy=(1, 0.85), dy=20)
    b += edge("api_instance", "api", "composition", "A",
              exit_xy=(1, 0.25), entry_xy=(0, 0.053), dy=-15, association=True, color=SOFT)
    b += edge("host_instance", "host", "composition", "B",
              exit_xy=(1, 0.4), entry_xy=(0, 0.288), dy=-15, association=True, color=SOFT)
    b += edge("request_route", "scope", "route", exit_xy=(1, 0.5), entry_xy=(0, 0.5))
    b += edge("route_coordinator", "route", "coordinator", exit_xy=(1, 0.5), entry_xy=(0, 0.5))
    b += edge("preference_dispatch", "coordinator", "tool_bus", "Preferences",
              exit_xy=(1, 0.75), entry_xy=(1, 0.5), dx=25, dy=0,
              points=[(2180, 489), (2180, 835)])
    b += edge("clarify_answer", "coordinator", "synthesis", "Clarify / no delegation",
              exit_xy=(1, 0.45), entry_xy=(0.64, 1), dx=-210, dy=-15, label_position=0.7,
              points=[(2200, 451), (2200, 1485), (1400, 1485)])
    b += edge("read_dispatch", "tool_bus", "reads", "Read / rank",
              exit_xy=(0.15, 1), entry_xy=(0.5, 0), dx=70, dy=0)
    b += edge("mutation_dispatch", "tool_bus", "action", "Mutate",
              exit_xy=(0.5, 1), entry_xy=(0.5, 0), dx=45, dy=0)
    b += edge("action_domain", "action", "domain", exit_xy=(1, 0.5), entry_xy=(0, 0.5))
    b += edge("read_catalogue", "reads", "catalogue",
              exit_xy=(0, 0.25), entry_xy=(1, 0.7), bidirectional=True,
              points=[(875, 945), (875, 949)])
    b += edge("domain_data", "composition", "data",
              exit_xy=(0, 0.63), entry_xy=(1, 0.575), bidirectional=True)
    b += edge("read_result", "reads", "reuse", "Tool / ranking result",
              exit_xy=(0.5, 1), entry_xy=(0.2, 0), dx=70, dy=0)
    b += edge("draft_result", "domain", "reuse", "Draft / hold result",
              exit_xy=(0.15, 1), entry_xy=(0.85, 0), dy=-15,
              points=[(1845, 1070), (1557, 1070)])
    b += edge("commit_branch", "domain", "commit", "Commit only",
              exit_xy=(0.75, 1), entry_xy=(0.75, 0), dx=55, dy=0)
    b += edge("commit_result", "commit", "reuse", "Result",
              exit_xy=(0, 0.5), entry_xy=(1, 0.5), dy=-15)
    b += edge("reuse_loop", "reuse", "agents",
              exit_xy=(0, 0.2), entry_xy=(0, 0.5),
              points=[(902, 1145), (902, 715)])
    b += edge("compose_result", "reuse", "synthesis", "Screened summary",
              exit_xy=(0.2, 1), entry_xy=(0.2, 0), dy=0, label_position=0.8,
              points=[(905, 1275), (905, 1340), (1070, 1340)])
    b += edge("answer_assessment", "synthesis", "final", "Final prose",
              exit_xy=(1, 0.5), entry_xy=(0, 0.42), dy=-15)
    b += edge("assessed_release", "final", "result", "Accepted / OFF",
              exit_xy=(0.15, 1), entry_xy=(0.85, 0), dy=-15,
              points=[(1845, 1500), (1557, 1500)])
    b += edge("final_failure", "final", "halt", "Reject / error",
              exit_xy=(0.8, 1), entry_xy=(0.8, 0), dx=60, dy=0, color=ERROR)
    b += edge("domain_failure", "domain", "halt",
              exit_xy=(1, 0.75), entry_xy=(1, 0.5),
              points=[(2175, 1005), (2175, 1580)], color=ERROR)
    b += edge("failure_status", "halt", "result", "Operational status",
              exit_xy=(0.5, 1), entry_xy=(0.75, 1), dy=14,
              points=[(1975, 1642), (1482, 1642)], color=ERROR)
    b += edge("generative_calls", "composition", "generative", "LLM",
              exit_xy=(1, 0.09), entry_xy=(0, 0.47), bidirectional=True)
    b += edge("decision_calls", "composition", "decision", "Decision",
              exit_xy=(1, 0.225), entry_xy=(0, 0.5), bidirectional=True)
    b += edge("domain_evidence", "reuse", "evidence", "Domain results only",
              exit_xy=(1, 0.9), entry_xy=(0, 0.25),
              points=[(1730, 1250), (1730, 1330), (2205, 1330), (2205, 1265)])
    b += edge("evidence_assessment", "evidence", "final",
              exit_xy=(0, 0.8), entry_xy=(1, 0.5),
              points=[(2215, 1320), (2215, 1410)])

    b += panel("global", "Cross-cutting services - no identity or telemetry flow arrows",
               440, 1775, 2370, 145)
    rail = [
        ("g0", "entra-id", "Microsoft Entra ID", "Auth / RBAC; acceptance still pending"),
        ("g1", "managed-identity", "Managed identity", "Workload credentials; no browser keys"),
        ("g2", "container-registry", "Azure Container Registry", "Separate API and hosted images"),
        ("g3", "application-insights", "Application Insights", "service.name / ac.solution / build"),
        ("g4", "log-analytics", "Log Analytics", "Scoped queries; numerical activity UI"),
    ]
    for index, (cid, icon, title, note) in enumerate(rail):
        x = 460 + index * 470
        b += glyph(cid, icon, "", "", x + 45, 1830)
        b += text(f"{cid}_title", title, x + 92, 1827, 350, 18, 1, h=28)
        b += text(f"{cid}_note", note, x + 92, 1862, 350, 16, color=SOFT, h=42)
    b += card("status", "Source view refreshed: 2026-10-20 | Recorded rollout evidence: 2026-10-17",
              "D135 builds deployed as isolated D136 hosted/API candidates; normal traffic unchanged.\n"
              "D139: four verified images built; network-disabled synthetic protocol/guard controls passed; NOT deployed.\n"
              "Native conversations, authenticated API and release acceptance incomplete. Cloud E2E and model accuracy pending.\n"
              "This drawing updates documentation, not deployment or permissions. Sources and scope: architectures/README.md; docs/12.",
              40, 1990, 2870, 165)
    return wrap(f"{s['pretty']} Decision-1 source flow", f"{solution}-architecture", b, W, H)


def main() -> int:
    for solution, num in (("travel", "11"), ("shopping", "12")):
        path = DRAWIO / f"{num}-flow-{solution}.drawio"
        xml = build(solution)

        # Parse before writing. draw.io does not fail on a malformed file -- it renders
        # whatever it managed to read and exits 0 -- so a broken attribute reaches the
        # published PNG as missing content rather than as an error. One parse here is
        # the difference between a caught bug and a silently truncated diagram.
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as exc:
            raise SystemExit(f"{path.name}: generated XML is malformed: {exc}") from exc
        n = sum(1 for _ in root.iter("mxCell")) - 2   # minus the two root cells

        path.write_text(xml, encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(HERE)}  ({n} cells, {path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
