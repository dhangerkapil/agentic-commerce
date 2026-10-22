"""Build the icon-first showcase diagrams in this folder.

Three drawings, one visual language:

* ``00-overview``  where everything runs, as Azure icons in the template's zones.
* ``11-journey-travel`` and ``12-journey-shopping``  one purchase, step by step, in four
  swimlanes (You, Agents, Decision-1, Commit) with the Azure services underneath.

Follows the faf-drawio-azure-diagrams skill: Azure2 icons at 65x52, Foundry brand assets
for agents and models, the template's container palette, numbered steps instead of edge
prose, no telemetry or managed-identity edges, and no resource or deployment names.
Anything drawn dashed is an integration point this sandbox does not implement.

Run:     python _build_showcase.py            (writes the .drawio files)
         python _build_showcase.py --export   (also writes PNG and SVG; needs draw.io desktop,
                                               found on PATH, in DRAWIO, or the default install)
"""

from __future__ import annotations

import argparse
import base64
import html
import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "_assets"


def _file_uri(name: str, mime: str) -> str:
    return f"data:{mime},{base64.b64encode((ASSETS / name).read_bytes()).decode()}"


FOUNDRY = _file_uri("foundry.png", "image/png")
AGENT = _file_uri("foundry-agent-service.svg", "image/svg+xml")
MODELS = _file_uri("foundry-models-192.png", "image/png")

# Original glyphs, drawn on a 64x64 grid: a filled disc with a white stroke glyph, or a
# dashed outline disc for something this sandbox only marks as an integration point.
GLYPHS: dict[str, tuple[str, str]] = {
    "lock": ("#D97706", '<rect x="21" y="29" width="22" height="17" rx="3"/>'
                        '<path d="M25.5 29v-4.5a6.5 6.5 0 0 1 13 0V29"/><path d="M32 35v4.5"/>'),
    "gauge": ("#7C3AED", '<path d="M16 41a16 16 0 0 1 32 0"/><path d="M32 41l8.5-10"/>'
                         '<path d="M20 41h2M42 41h2M32 25v2"/>'),
    "route": ("#7C3AED", '<path d="M32 47V35"/><path d="M32 35l-10-11"/><path d="M32 35l10-11"/>'
                         '<path d="M20 30v-7h7"/><path d="M37 23h7v7"/>'),
    "bars": ("#7C3AED", '<path d="M21 45V35"/><path d="M32 45V21"/><path d="M43 45V29"/>'),
    "shield": ("#0D9488", '<path d="M32 17l12 4.5v9.5c0 8-5.4 13.6-12 15.6-6.6-2-12-7.6-12-15.6v-9.5z"/>'
                          '<path d="M26.5 32.5l4 4 7.5-8"/>'),
    "dollar": ("#0D9488", '<path d="M37.5 25.5c-1.2-1.9-3.2-3-5.6-3-3.2 0-5.4 1.8-5.4 4.2 0 2.6 2.3 3.6 5.8 4.4'
                          ' 3.7.8 6 2.1 6 4.8 0 2.6-2.4 4.4-5.9 4.4-2.7 0-4.9-1.1-6.1-3.1"/>'
                          '<path d="M32 18.5v4M32 41.3v4.2"/>'),
    "card": ("#475569", '<rect x="16" y="22" width="32" height="22" rx="3.5"/><path d="M16 29h32"/>'
                        '<path d="M21.5 37.5h8"/>'),
    "store": ("#475569", '<path d="M18 27l3.5-8h21l3.5 8"/>'
                         '<path d="M18 27a3.5 3.5 0 0 0 7 0 3.5 3.5 0 0 0 7 0 3.5 3.5 0 0 0 7 0 3.5 3.5 0 0 0 7 0"/>'
                         '<path d="M20.5 31v14h23V31"/><path d="M29 45v-8h6v8"/>'),
    "check": ("#059669", '<path d="M20.5 33l7.5 7.5L43.5 24"/>'),
    "search": ("#2563EB", '<circle cx="29" cy="29" r="9.5"/><path d="M36.2 36.2L45 45"/>'),
    "box": ("#2563EB", '<path d="M32 17.5l13 7v15l-13 7-13-7v-15z"/><path d="M19 24.5l13 7 13-7"/>'
                       '<path d="M32 31.5v15"/>'),
    "cart": ("#2563EB", '<path d="M16 19h5.5l4.2 18.5h17.5l4-12.5H23.5"/><circle cx="27.5" cy="44.5" r="2.2"/>'
                        '<circle cx="41" cy="44.5" r="2.2"/>'),
    "receipt": ("#2563EB", '<path d="M22 16.5h20v31l-3.3-2.2-3.4 2.2-3.3-2.2-3.3 2.2-3.4-2.2L22 47.5z"/>'
                           '<path d="M27 25h10M27 31h10M27 37h6"/>'),
    "map": ("#2563EB", '<path d="M16.5 22l10-4 11 4 10-4v24l-10 4-11-4-10 4z"/><path d="M26.5 18v24M37.5 22v24"/>'),
    "wallet": ("#2563EB", '<rect x="16.5" y="21" width="31" height="23" rx="3.5"/><path d="M16.5 27h25"/>'
                          '<path d="M47.5 30.5H40a3.5 3.5 0 0 0 0 7h7.5"/>'),
    "ticket": ("#2563EB", '<path d="M16.5 23.5h31v5.5a3.5 3.5 0 0 0 0 7v5.5h-31V36a3.5 3.5 0 0 0 0-7z"/>'
                          '<path d="M37.5 24v17" stroke-dasharray="2.5 3"/>'),
    "hub": ("#4F46E5", '<circle cx="32" cy="32" r="5"/><circle cx="19.5" cy="19.5" r="3.2"/>'
                       '<circle cx="44.5" cy="19.5" r="3.2"/><circle cx="19.5" cy="44.5" r="3.2"/>'
                       '<circle cx="44.5" cy="44.5" r="3.2"/>'
                       '<path d="M28.4 28.4l-6.6-6.6M35.6 28.4l6.6-6.6M28.4 35.6l-6.6 6.6M35.6 35.6l6.6 6.6"/>'),
    "memory": ("#4F46E5", '<path d="M21 27a12 12 0 1 1-1.2 10"/><path d="M17 23v6h6"/><path d="M32 25.5V33l5 3"/>'),
}


def glyph(name: str, *, dashed: bool = False) -> str:
    color, body = GLYPHS[name]
    if dashed:
        disc = (f'<circle cx="32" cy="32" r="29.5" fill="#FFFFFF" stroke="{color}" stroke-width="2.6" '
                f'stroke-dasharray="5.5 4"/>')
        ink = color
    else:
        disc = f'<circle cx="32" cy="32" r="31" fill="{color}"/>'
        ink = "#FFFFFF"
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">{disc}'
           f'<g fill="none" stroke="{ink}" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round">'
           f'{body}</g></svg>')
    return "data:image/svg+xml," + base64.b64encode(svg.encode()).decode()


# Container palette copied from the skill's agentic Foundry template.
ZONE_PALETTE = {
    "users": "fillColor=#F0F7FE;strokeColor=#B5D4F0;dashed=1;",
    "subscription": "fillColor=#EBF3FB;strokeColor=#B5D4F0;",
    "layer": "fillColor=#EBF3FC;strokeColor=#91C2E8;dashed=1;",
    "foundry": "fillColor=#D6E5F4;strokeColor=#3B8ED0;dashed=1;",
    "global": "fillColor=#E8F0FA;strokeColor=#A8C8E8;dashed=1;",
    "external": "fillColor=#F0F7FE;strokeColor=#B5D4F0;dashed=1;",
}
ZONE_BASE = ("rounded=0;whiteSpace=wrap;html=1;fontStyle=1;fontSize=20;container=1;collapsible=0;"
             "fontColor=default;")
LABEL = ("fontColor=default;verticalLabelPosition=bottom;labelPosition=center;verticalAlign=top;align=center;"
         "fontSize=15;fontStyle=1;spacingTop=1;")
LABEL_ABOVE = ("fontColor=default;verticalLabelPosition=top;labelPosition=center;verticalAlign=bottom;align=center;"
               "fontSize=15;fontStyle=1;spacingBottom=1;")
STEP = ("ellipse;whiteSpace=wrap;html=1;aspect=fixed;fillColor=#1E3A8A;strokeColor=#FFFFFF;strokeWidth=2;"
        "fontColor=#FFFFFF;fontStyle=1;fontSize=14;")
FLOW = ("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeWidth=2.5;strokeColor=#2563EB;endArrow=block;"
        "endFill=1;endSize=7;")
SOFT = ("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeWidth=2;strokeColor=#8EA0C8;endArrow=block;"
        "endFill=1;endSize=6;")
WORDS = ("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeWidth=2.5;strokeColor=#D97706;dashed=1;"
         "dashPattern=8 5;endArrow=block;endFill=1;endSize=7;")
FUTURE = ("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeWidth=2.2;strokeColor=#64748B;dashed=1;"
          "dashPattern=8 6;endArrow=block;endFill=1;endSize=7;")


def azure(path: str) -> str:
    return f"image;aspect=fixed;html=1;perimeter=ellipsePerimeter;image=img/lib/azure2/{path};" + LABEL


def picture(uri: str) -> str:
    return f"shape=image;aspect=fixed;imageAspect=0;html=1;labelBackgroundColor=none;image={uri};" + LABEL


AZ = {
    "users": "identity/Users.svg",
    "apps": "identity/Enterprise_Applications.svg",
    "subscription": "general/Subscriptions.svg",
    "container_apps": "other/Container_App_Environments.svg",
    "cosmos": "databases/Azure_Cosmos_DB.svg",
    "entra": "identity/Azure_Active_Directory.svg",
    "insights": "devops/Application_Insights.svg",
    "toolbox": "general/Toolbox.svg",
    "globe": "general/Globe.svg",
}


class Drawing:
    def __init__(self, name: str) -> None:
        self.name = name
        self.lines: list[str] = []
        self.origin: dict[str, tuple[float, float]] = {"1": (0.0, 0.0)}
        self.ids: set[str] = set()

    def _id(self, cid: str) -> str:
        if cid in self.ids:
            raise ValueError(f"duplicate id {cid}")
        self.ids.add(cid)
        return cid

    def _vertex(self, cid: str, value: str, style: str, box, parent: str) -> None:
        ox, oy = self.origin[parent]
        x, y, w, h = box
        self.lines.append(
            f'        <mxCell id="{self._id(cid)}" value="{html.escape(value, quote=True)}" style="{style}" '
            f'vertex="1" parent="{parent}">'
        )
        self.lines.append(f'          <mxGeometry x="{x - ox:g}" y="{y - oy:g}" width="{w:g}" height="{h:g}" as="geometry"/>')
        self.lines.append("        </mxCell>")

    def zone(self, cid: str, title: str, box, kind: str, *, parent: str = "1", align: str = "top-left",
             indent: int = 14) -> None:
        if align == "top-left":
            place = f"verticalAlign=top;align=left;spacingLeft={indent};spacingTop=4;"
        elif align == "top-right":
            place = f"verticalAlign=top;align=right;spacingRight={indent};spacingTop=4;"
        else:
            place = f"verticalAlign=middle;align=left;spacingLeft={indent};"
        self._vertex(cid, title, ZONE_BASE + ZONE_PALETTE[kind] + place, box, parent)
        self.origin[cid] = (box[0], box[1])

    def icon(self, cid: str, label: str, style: str, center, size=(60, 60), *, parent: str = "1") -> None:
        w, h = size
        self._vertex(cid, label, style, (center[0] - w / 2, center[1] - h / 2, w, h), parent)

    def text(self, cid: str, value: str, box, *, size: int = 15, bold: bool = True, color: str = "default",
             align: str = "left", parent: str = "1") -> None:
        style = (f"text;html=1;whiteSpace=wrap;fontSize={size};fontStyle={int(bold)};fontColor={color};"
                 f"align={align};verticalAlign=middle;")
        self._vertex(cid, value, style, box, parent)

    def step(self, cid: str, number: int, center, *, size: int = 28) -> None:
        self._vertex(cid, str(number), STEP, (center[0] - size / 2, center[1] - size / 2, size, size), "1")

    def badge(self, cid: str, name: str, center, *, size: int = 26, dashed: bool = False) -> None:
        self._vertex(cid, "", picture(glyph(name, dashed=dashed)),
                     (center[0] - size / 2, center[1] - size / 2, size, size), "1")

    def line(self, cid: str, start, end, *, color: str = "#D97706") -> None:
        style = (f"endArrow=none;html=1;strokeWidth=2;strokeColor={color};dashed=1;dashPattern=3 4;")
        self.lines.append(f'        <mxCell id="{self._id(cid)}" style="{style}" edge="1" parent="1">')
        self.lines.append('          <mxGeometry relative="1" as="geometry">')
        self.lines.append(f'            <mxPoint x="{start[0]:g}" y="{start[1]:g}" as="sourcePoint"/>')
        self.lines.append(f'            <mxPoint x="{end[0]:g}" y="{end[1]:g}" as="targetPoint"/>')
        self.lines.append("          </mxGeometry>")
        self.lines.append("        </mxCell>")

    def edge(self, cid: str, source: str, target: str, style: str, *, exit=None, entry=None,
             points=()) -> None:
        anchors = ""
        if exit:
            anchors += f"exitX={exit[0]:g};exitY={exit[1]:g};exitDx=0;exitDy=0;"
        if entry:
            anchors += f"entryX={entry[0]:g};entryY={entry[1]:g};entryDx=0;entryDy=0;"
        self.lines.append(
            f'        <mxCell id="{self._id(cid)}" style="{style}{anchors}" edge="1" parent="1" '
            f'source="{source}" target="{target}">'
        )
        if points:
            self.lines.append('          <mxGeometry relative="1" as="geometry">')
            self.lines.append('            <Array as="points">')
            for x, y in points:
                self.lines.append(f'              <mxPoint x="{x:g}" y="{y:g}"/>')
            self.lines.append("            </Array>")
            self.lines.append("          </mxGeometry>")
        else:
            self.lines.append('          <mxGeometry relative="1" as="geometry"/>')
        self.lines.append("        </mxCell>")

    def write(self, path: Path, width: int, height: int) -> None:
        body = "\n".join(self.lines)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mxfile host="app.diagrams.net">\n'
            f'  <diagram name="{self.name}" id="{self.name}">\n'
            f'    <mxGraphModel dx="1600" dy="900" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" '
            f'arrows="1" fold="1" page="0" pageScale="1" pageWidth="{width}" pageHeight="{height}" math="0" '
            'shadow="0">\n'
            "      <root>\n"
            '        <mxCell id="0"/>\n'
            '        <mxCell id="1" parent="0"/>\n'
            f"{body}\n"
            "      </root>\n"
            "    </mxGraphModel>\n"
            "  </diagram>\n"
            "</mxfile>\n"
        )
        path.write_text(xml, encoding="utf-8", newline="\n")


def title(d: Drawing, text: str) -> None:
    d.text("title", text, (30, 16, 1500, 48), size=30, color="#0F172A")


def legend(d: Drawing, items: list[str], y: float, *, x: float = 30) -> None:
    for n, word in enumerate(items, 1):
        d.step(f"lg{n}", n, (x + 14, y), size=26)
        d.text(f"lgt{n}", word, (x + 32, y - 13, 110, 26), size=15)
        x += 32 + 9 * len(word) + 34
    d.badge("lg-future", "card", (x + 14, y), size=26, dashed=True)
    d.text("lg-future-t", "integration point", (x + 32, y - 13, 160, 26), size=15, color="#475569")
    d.text("lg-sandbox", "Sandbox PoC", (x + 200, y - 13, 140, 26), size=15, color="#475569")


# ---------------------------------------------------------------------------------------
# 00  Overview
# ---------------------------------------------------------------------------------------


def overview() -> Drawing:
    d = Drawing("Overview")
    title(d, "Trusted agentic commerce on Microsoft Foundry")

    d.zone("users", "Users", (30, 96, 180, 734), "users")
    d.icon("consumer", "Consumer", azure(AZ["users"]), (120, 320), (65, 52), parent="users")
    d.icon("partner", "Partner apps", azure(AZ["apps"]), (120, 715), (65, 52), parent="users")

    d.zone("sub", "Azure subscription", (240, 70, 1330, 790), "subscription", indent=50)
    d.icon("sub-badge", "", f"image;aspect=fixed;html=1;image=img/lib/azure2/{AZ['subscription']};",
           (258, 81), (48, 48))

    d.zone("exp", "Experience", (270, 140, 210, 400), "layer", parent="sub")
    d.icon("web", "Web app", azure(AZ["container_apps"]), (375, 320), (65, 52), parent="exp")

    d.zone("team", "Agent team", (510, 140, 560, 400), "layer", parent="sub")
    d.icon("coord", "Coordinator", picture(AGENT).replace(LABEL, LABEL_ABOVE), (790, 320), parent="team")
    d.badge("coord-b", "hub", (818, 294))
    specialists = [(595, "search"), (725, "box"), (855, "wallet"), (985, "receipt")]
    for i, (cx, mark) in enumerate(specialists, 1):
        d.icon(f"sp{i}", "", picture(AGENT), (cx, 452), parent="team")
        d.badge(f"sp{i}-b", mark, (cx + 28, 426))
    d.text("team-cap", "Specialist agents", (565, 494, 450, 26), size=15, align="center", parent="team")

    d.zone("foundry", "Microsoft Foundry", (510, 580, 560, 250), "foundry", parent="sub", align="top-right",
           indent=58)
    d.icon("foundry-badge", "", picture(FOUNDRY), (1064, 590), (48, 48), parent="foundry")
    d.icon("hosted", "Hosted agent", picture(AGENT), (570, 715), parent="foundry")
    d.icon("gpt", "GPT model", picture(MODELS), (680, 715), parent="foundry")
    d.icon("d1", "Decision-1", picture(MODELS), (790, 715), parent="foundry")
    d.badge("d1-b", "gauge", (818, 689))
    d.icon("memory", "Memory", picture(glyph("memory")), (900, 715), parent="foundry")
    d.icon("tools", "Tools", azure(AZ["toolbox"]), (1010, 715), (65, 52), parent="foundry")

    d.zone("trust", "Trust", (1100, 140, 200, 690), "layer", parent="sub")
    d.icon("gate", "Consent gate", picture(glyph("lock")), (1200, 320), parent="trust")
    d.icon("limit", "Spend limit", picture(glyph("dollar")), (1200, 500), parent="trust")
    d.icon("bounds", "Boundaries", picture(glyph("shield")), (1200, 690), parent="trust")

    d.zone("data", "Data", (1330, 140, 210, 400), "layer", parent="sub")
    d.icon("cosmos", "State", azure(AZ["cosmos"]), (1435, 320), (65, 52), parent="data")

    d.zone("audit", "Identity & audit", (1330, 600, 210, 230), "global", parent="sub")
    d.icon("entra", "Entra ID", azure(AZ["entra"]), (1435, 672), (65, 52), parent="audit")
    d.icon("traces", "Traces", azure(AZ["insights"]), (1435, 772), (65, 52), parent="audit")

    d.zone("ext", "External", (1600, 96, 250, 734), "external")
    d.icon("merchants", "Merchants", picture(glyph("store", dashed=True)), (1725, 320), parent="ext")
    d.icon("payments", "Payments", picture(glyph("card", dashed=True)), (1725, 570), parent="ext")

    d.edge("e1", "consumer", "web", FLOW, exit=(1, 0.5), entry=(0, 0.5))
    d.step("s1", 1, (225, 320))
    d.edge("e-partner", "partner", "hosted", SOFT, exit=(1, 0.5), entry=(0, 0.5))
    d.edge("e2", "web", "coord", FLOW, exit=(1, 0.5), entry=(0, 0.5))
    d.step("s2", 2, (495, 320))
    fan = [(0.2, 382, 595), (0.4, 402, 725), (0.6, 402, 855), (0.8, 382, 985)]
    for i, (fx, y, tx) in enumerate(fan, 1):
        sx = 760 + 60 * fx
        d.edge(f"f{i}", "coord", f"sp{i}", SOFT, exit=(fx, 1), entry=(0.5, 0), points=[(sx, y), (tx, y)])
    d.edge("e-host", "hosted", "team", SOFT + "dashed=1;dashPattern=6 5;", exit=(0.5, 0),
           entry=((570 - 510) / 560, 1))
    d.edge("e-gpt", "team", "gpt", SOFT, exit=((680 - 510) / 560, 1), entry=(0.5, 0))
    d.edge("e3", "team", "d1", FLOW, exit=((790 - 510) / 560, 1), entry=(0.5, 0))
    d.step("s3", 3, (790, 560))
    d.edge("e4", "team", "gate", FLOW, exit=(1, (320 - 140) / 400), entry=(0, 0.5))
    d.step("s4", 4, (1085, 320))
    d.edge("e5", "web", "gate", WORDS, exit=(1, 0.25), entry=(0.75, 0),
           points=[(462, 307), (462, 110), (1215, 110)])
    d.step("s5", 5, (820, 110))
    d.edge("e6", "gate", "cosmos", FLOW, exit=(1, 0.5), entry=(0, 0.5))
    d.step("s6", 6, (1315, 320))
    d.edge("e7", "cosmos", "merchants", FUTURE, exit=(1, 0.5), entry=(0, 0.5))
    d.step("s7", 7, (1570, 320))
    d.edge("e8", "gate", "payments", FUTURE, exit=(1, 0.9), entry=(0, 0.5), points=[(1262, 344), (1262, 570)])
    d.step("s8", 8, (1570, 570))

    legend(d, ["Ask", "Plan", "Decide", "Mandate", "Approve", "Order", "Fulfil", "Pay"], 898, x=240)
    return d


# ---------------------------------------------------------------------------------------
# 11 / 12  Journeys
# ---------------------------------------------------------------------------------------

LANES = [("You", "users"), ("Agents", "layer"), ("Decision-1", "foundry"), ("Commit", "global")]
LANE_Y = [96, 250, 404, 558]
LANE_H = 146


def lane_center(index: int) -> float:
    return LANE_Y[index] + LANE_H / 2


def journey(name: str, heading: str, steps: list[tuple[int, str, str, str]], approve_at: int) -> Drawing:
    """``steps``: (lane, kind, mark, label); kind in user|agent|model|glyph|future|cosmos."""
    d = Drawing(name)
    title(d, heading)
    for i, (lane, kind) in enumerate(LANES):
        d.zone(f"lane{i}", lane, (30, LANE_Y[i], 1820, LANE_H), kind, align="middle", indent=96)
    d.icon("lane0-i", "", azure(AZ["users"]).replace(LABEL, ""), (82, lane_center(0)), (52, 42))
    d.icon("lane1-i", "", picture(AGENT).replace(LABEL, ""), (82, lane_center(1)), (48, 48))
    d.icon("lane2-i", "", picture(MODELS).replace(LABEL, ""), (82, lane_center(2)), (48, 48))
    d.icon("lane3-i", "", picture(glyph("lock")).replace(LABEL, ""), (82, lane_center(3)), (46, 46))

    first, last = 330.0, 1790.0
    gap = (last - first) / (len(steps) - 1)
    centers = []
    for n, (lane, kind, mark, label) in enumerate(steps, 1):
        cx, cy = first + (n - 1) * gap, lane_center(lane) - 8
        centers.append((cx, cy))
        cid = f"st{n}"
        if kind == "user":
            d.icon(cid, label, azure(AZ["users"]), (cx, cy), (65, 52))
        elif kind == "cosmos":
            d.icon(cid, label, azure(AZ["cosmos"]), (cx, cy), (65, 52))
        elif kind == "agent":
            d.icon(cid, label, picture(AGENT), (cx, cy))
        elif kind == "model":
            d.icon(cid, label, picture(MODELS), (cx, cy))
        elif kind == "future":
            d.icon(cid, label, picture(glyph(mark, dashed=True)), (cx, cy))
        else:
            d.icon(cid, label, picture(glyph(mark)), (cx, cy))
        if mark and kind in ("agent", "model", "user", "cosmos"):
            d.badge(f"{cid}-b", mark, (cx + 30, cy - 26))
        d.step(f"{cid}-n", n, (cx - 32, cy - 30), size=26)

    for n in range(1, len(steps)):
        style = FUTURE if steps[n][1] == "future" else FLOW
        if n + 1 == approve_at:
            # Up from the mandate, then across the divider: approval is a later message.
            mx = centers[n - 1][0]
            d.edge(f"e{n}", f"st{n}", f"st{n + 1}", style, exit=(0.5, 0), entry=(0, 0.5),
                   points=[(mx, centers[n][1])])
        else:
            d.edge(f"e{n}", f"st{n}", f"st{n + 1}", style, exit=(1, 0.5), entry=(0, 0.5))

    sep_x = (centers[approve_at - 2][0] + centers[approve_at - 1][0]) / 2
    d.line("next-msg", (sep_x, LANE_Y[0] + 6), (sep_x, LANE_Y[-1] + LANE_H - 6))
    d.text("next-msg-t", "next message", (sep_x - 118, LANE_Y[0] + 8, 112, 22), size=14,
           color="#B45309", align="right")

    d.zone("platform", "Runs on Azure", (30, 724, 1820, 168), "layer", indent=14)
    services = [
        ("Web app", azure(AZ["container_apps"]), (65, 52)),
        ("Hosted agent", picture(AGENT), (60, 60)),
        ("GPT model", picture(MODELS), (60, 60)),
        ("Decision-1", picture(MODELS), (60, 60)),
        ("Tools", azure(AZ["toolbox"]), (65, 52)),
        ("Web", azure(AZ["globe"]), (65, 52)),
        ("Memory", picture(glyph("memory")), (60, 60)),
        ("State", azure(AZ["cosmos"]), (65, 52)),
        ("Entra ID", azure(AZ["entra"]), (65, 52)),
        ("Traces", azure(AZ["insights"]), (65, 52)),
    ]
    px, pgap = 250.0, (1730 - 250) / (len(services) - 1)
    for i, (label, style, size) in enumerate(services):
        d.icon(f"pf{i}", label, style, (px + i * pgap, 802), size, parent="platform")
    d.badge("pf-d1-b", "gauge", (px + 3 * pgap + 28, 776))

    d.badge("ft-future", "card", (44, 922), size=26, dashed=True)
    d.text("ft-future-t", "integration point", (62, 909, 170, 26), size=15, color="#475569")
    d.text("ft-sandbox", "Sandbox PoC", (240, 909, 160, 26), size=15, color="#475569")
    return d


SHOPPING = [
    (0, "user", "", "Ask"),
    (1, "agent", "hub", "Plan"),
    (2, "model", "route", "Route"),
    (1, "agent", "search", "Discover"),
    (2, "model", "bars", "Rank"),
    (1, "agent", "box", "Stock"),
    (2, "model", "gauge", "Check"),
    (1, "agent", "cart", "Add"),
    (1, "agent", "receipt", "Checkout"),
    (3, "glyph", "lock", "Mandate"),
    (0, "user", "check", "Approve"),
    (3, "cosmos", "check", "Order"),
    (3, "future", "card", "Pay"),
]

TRAVEL = [
    (0, "user", "", "Ask"),
    (1, "agent", "hub", "Plan"),
    (2, "model", "route", "Route"),
    (1, "agent", "search", "Discover"),
    (2, "model", "bars", "Rank"),
    (2, "model", "gauge", "Check"),
    (1, "agent", "map", "Build"),
    (1, "agent", "wallet", "Budget"),
    (1, "agent", "ticket", "Book"),
    (3, "glyph", "lock", "Mandate"),
    (0, "user", "check", "Approve"),
    (3, "cosmos", "check", "Booked"),
    (3, "future", "card", "Pay"),
]


DRAWINGS = {
    "00-overview": (overview, 1880, 930),
    "11-journey-travel": (lambda: journey("Travel journey", "Travel journey on Microsoft Foundry", TRAVEL, 11),
                          1880, 950),
    "12-journey-shopping": (lambda: journey("Shopping journey", "Shopping journey on Microsoft Foundry",
                                            SHOPPING, 11), 1880, 950),
}


def drawio_exe() -> str:
    for candidate in (os.environ.get("DRAWIO"), shutil.which("draw.io"), shutil.which("drawio"),
                      r"C:\Program Files\draw.io\draw.io.exe", r"C:\Program Files (x86)\draw.io\draw.io.exe"):
        if candidate and Path(candidate).exists():
            return candidate
    raise SystemExit("draw.io desktop not found; set DRAWIO to its executable")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", action="store_true")
    args = parser.parse_args()
    for stem, (build, width, height) in DRAWINGS.items():
        source = HERE / f"{stem}.drawio"
        build().write(source, width, height)
        print(f"wrote {source.name}")
        if args.export:
            exe = drawio_exe()
            subprocess.run([exe, "--export", "--format", "png", "--scale", "2", "--border", "24",
                            "--output", str(HERE / f"{stem}.png"), str(source)], check=True)
            subprocess.run([exe, "--export", "--format", "svg", "--embed-svg-images", "--border", "24",
                            "--output", str(HERE / f"{stem}.svg"), str(source)], check=True)
            print(f"exported {stem}.png and {stem}.svg")


if __name__ == "__main__":
    main()
