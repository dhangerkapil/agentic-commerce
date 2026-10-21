"""Build the icon-first Decision-1 flow diagrams in this folder.

Layout follows the FAF-Architect-Agent specification for this refresh: one 3400 x 2100
grid shared by both diagrams, icons copied verbatim from the original drawings in
../backups/20261020-184848Z, two independent entry points (Container App and Foundry
hosted agent) composing the same coordinator and four specialists, and
Microsoft-Decision-1 shown as a model deployment separate from the generative model.

Run from anywhere:  python _build_decision1_flows.py
Then export:        draw.io --export --format png --scale 2 --border 20 ...
"""

from __future__ import annotations

import html
import math
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKUP = HERE.parent / "backups" / "20261020-184848Z"

ICON_IDS = {
    "container_app": "capp", "foundry_agent": "hagent", "model": "model", "foundry_mark": "fmark",
    "toolbox": "tbox_i", "skills": "skl_i", "memory": "mem_i", "cosmos": "cosmos",
    "entra": "g0", "identity": "g1", "registry": "g2", "app_insights": "g3",
    "log_analytics": "g4", "evaluation": "evals", "insights": "insight",
    "person": "user", "developer": "dev",
}

BLUE = "#0F6CBD"
GREY = "#8A8886"
TEXT = "#242424"
MUTED = "#616161"

VARIANTS = {
    "shopping": {
        "file": "12-flow-shopping.drawio",
        "source": "12-flow-shopping.drawio",
        "title": "Shopping Concierge \u2014 Foundry agents with Microsoft-Decision-1",
        "app_group": "ac-shopping application",
        "actor": "Shopper",
        "api": "ac-shopping-api",
        "hosted": "shopping-concierge-agent",
        "specialists": [("Orders", "4 tools"), ("Cart & Pricing", "8 tools"),
                         ("Inventory", "1 tool"), ("Offers", "8 tools")],
        "gate": "Checkout gate",
        "request": "request_checkout",
        "confirm": "confirm_checkout",
        "toolbox": "ac-shopping-tools",
        "memory": "ac-shopping-memory",
        "database": "ac-shopping",
        "solution": "shopping",
        "domain_tools": "24 domain tools",
    },
    "travel": {
        "file": "11-flow-travel.drawio",
        "source": "11-flow-travel.drawio",
        "title": "Travel Concierge \u2014 Foundry agents with Microsoft-Decision-1",
        "app_group": "ac-travel application",
        "actor": "Traveller",
        "api": "ac-travel-api",
        "hosted": "travel-concierge-agent",
        "specialists": [("Booking", "3 tools"), ("Budget", "3 tools"),
                        ("Itinerary", "5 tools"), ("Offers", "6 tools")],
        "gate": "Booking gate",
        "request": "request_booking",
        "confirm": "confirm_booking",
        "toolbox": "ac-travel-tools",
        "memory": "ac-travel-memory",
        "database": "ac-travel",
        "solution": "travel",
        "domain_tools": "20 domain tools",
    },
}

GROUP_BASE = ("rounded=1;arcSize=2;whiteSpace=wrap;html=1;strokeWidth=2;fontColor=#242424;"
              "fontStyle=1;verticalAlign=top;align=left;spacingLeft=16;spacingTop=8;container=0;")


def load_icons(source: Path) -> dict[str, str]:
    cells = {c.attrib.get("id"): c for c in ET.parse(source).getroot().iter("mxCell")}
    icons = {}
    for name, cell_id in ICON_IDS.items():
        style = cells[cell_id].attrib["style"]
        start = style.index("image=data:")
        end = style.find(";", start)
        icons[name] = style[start:end if end >= 0 else None]
    return icons


class Diagram:
    def __init__(self) -> None:
        self.cells: list[dict] = []
        self.boxes: dict[str, tuple[int, int, int, int]] = {}

    def vertex(self, cid: str, value: str, style: str, box: tuple[int, int, int, int]) -> None:
        self.boxes[cid] = box
        self.cells.append({"id": cid, "value": value, "style": style, "vertex": True, "box": box})

    def group(self, cid: str, label: str, box, *, fill="#FFFFFF", stroke="#D6E8F7", dashed=False,
              font=20, spacing_left=16) -> None:
        style = (GROUP_BASE + f"fillColor={fill};strokeColor={stroke};dashed={int(dashed)};"
                 f"dashPattern=8 6;fontSize={font};spacingLeft={spacing_left};")
        self.vertex(cid, label, style, box)

    def text(self, cid: str, value: str, box, *, size=16, color=TEXT, bold=False, align="center",
             background="none") -> None:
        style = (f"text;html=1;whiteSpace=wrap;fontSize={size};fontColor={color};fontStyle={int(bold)};"
                 f"align={align};verticalAlign=middle;labelBackgroundColor={background};")
        self.vertex(cid, value, style, box)

    def node(self, cid: str, icon: str | None, label: str, sub: str | None, box, *,
             tile_fill="#FFFFFF", tile_stroke="#D6E8F7", icon_size=60) -> None:
        x, y, w, h = box
        self.vertex(cid, "", (f"rounded=1;arcSize=10;whiteSpace=wrap;html=1;fillColor={tile_fill};"
                              f"strokeColor={tile_stroke};strokeWidth=1.5;"), box)
        caption = f"<b>{html.escape(label)}</b>"
        if sub:
            caption += f'<br><font style="font-size:16px" color="{MUTED}">{html.escape(sub)}</font>'
        if icon:
            self.vertex(f"{cid}_i", "", f"shape=image;html=1;aspect=fixed;imageAspect=0;{icon};",
                        (x + (w - icon_size) // 2, y + 10, icon_size, icon_size))
            self.text(f"{cid}_t", caption, (x + 6, y + 74, w - 12, 56), size=18)
        else:
            self.text(f"{cid}_t", caption, (x + 6, y + 10, w - 12, h - 20), size=18)

    def badge(self, cid: str, label: str, box, *, fill="#EAF3FC", stroke="#9CC7EA", color=BLUE,
              dashed=False, size=14) -> None:
        style = (f"rounded=1;arcSize=40;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};"
                 f"dashed={int(dashed)};fontSize={size};fontStyle=1;fontColor={color};align=center;"
                 "verticalAlign=middle;")
        self.vertex(cid, html.escape(label), style, box)

    def edge(self, cid: str, source: str, target: str, path: list[tuple[int, int]], *,
             label: str = "", dashed=False, color=BLUE, label_at: float = 0.5,
             label_offset: tuple[int, int] = (0, 0), arrow=True) -> None:
        """``path`` is absolute: exit port, waypoints..., entry port."""
        sx, sy, sw, sh = self.boxes[source]
        tx, ty, tw, th = self.boxes[target]
        exit_x, exit_y = (path[0][0] - sx) / sw, (path[0][1] - sy) / sh
        entry_x, entry_y = (path[-1][0] - tx) / tw, (path[-1][1] - ty) / th
        for value in (exit_x, exit_y, entry_x, entry_y):
            assert -0.001 <= value <= 1.001, (cid, path, value)
        style = (f"edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeColor={color};strokeWidth=2;"
                 f"dashed={int(dashed)};dashPattern=6 5;fontSize=16;fontStyle=1;fontColor={color};"
                 f"endArrow={'blockThin' if arrow else 'none'};endFill=1;labelBackgroundColor=#FFFFFF;"
                 f"exitX={exit_x:.4f};exitY={exit_y:.4f};exitDx=0;exitDy=0;"
                 f"entryX={entry_x:.4f};entryY={entry_y:.4f};entryDx=0;entryDy=0;")
        lengths = [math.dist(a, b) for a, b in zip(path, path[1:])]
        total = sum(lengths) or 1.0
        self.cells.append({
            "id": cid, "value": html.escape(label), "style": style, "edge": True,
            "source": source, "target": target, "points": path[1:-1],
            "label_x": round(-1 + 2 * label_at, 4), "label_offset": label_offset, "total": total,
        })

    def to_xml(self, name: str, diagram_id: str) -> str:
        mxfile = ET.Element("mxfile", host="Electron")
        diagram = ET.SubElement(mxfile, "diagram", name=name, id=diagram_id)
        model = ET.SubElement(diagram, "mxGraphModel", dx="3400", dy="2100", grid="0", gridSize="10",
                              guides="1", tooltips="1", connect="1", arrows="1", fold="1", page="0",
                              pageScale="1", pageWidth="3400", pageHeight="2100",
                              background="#FFFFFF", math="0", shadow="0")
        root = ET.SubElement(model, "root")
        ET.SubElement(root, "mxCell", id="0")
        ET.SubElement(root, "mxCell", id="1", parent="0")
        for cell in self.cells:
            if cell.get("vertex"):
                el = ET.SubElement(root, "mxCell", id=cell["id"], value=cell["value"],
                                   style=cell["style"], vertex="1", parent="1")
                x, y, w, h = cell["box"]
                ET.SubElement(el, "mxGeometry", x=str(x), y=str(y), width=str(w), height=str(h),
                              **{"as": "geometry"})
            else:
                el = ET.SubElement(root, "mxCell", id=cell["id"], value=cell["value"],
                                   style=cell["style"], edge="1", parent="1",
                                   source=cell["source"], target=cell["target"])
                geo = ET.SubElement(el, "mxGeometry", x=str(cell["label_x"]), relative="1",
                                    **{"as": "geometry"})
                if cell["points"]:
                    array = ET.SubElement(geo, "Array", **{"as": "points"})
                    for px, py in cell["points"]:
                        ET.SubElement(array, "mxPoint", x=str(px), y=str(py))
                dx, dy = cell["label_offset"]
                if dx or dy:
                    ET.SubElement(geo, "mxPoint", x=str(dx), y=str(dy), **{"as": "offset"})
        ET.indent(mxfile, space="  ")
        return ET.tostring(mxfile, encoding="unicode") + "\n"


def build(v: dict, icons: dict[str, str]) -> Diagram:
    d = Diagram()
    d.text("title", html.escape(v["title"]), (40, 30, 1800, 50), size=34, bold=True, align="left")

    # Groups: drawn first so every node and edge sits above them.
    d.group("external", "External", (40, 100, 3320, 230), fill="#F5FAFE", stroke="#C7E0F4")
    d.group("subscription", "Azure Subscription", (40, 370, 3320, 1680), fill="#F5FAFE",
            stroke="#C7E0F4")
    d.group("app", v["app_group"], (80, 430, 620, 1560))
    d.group("experience", "Experience Layer", (110, 490, 560, 410), fill="#FBFDFF", font=18)
    d.group("environment", "Container Apps env", (140, 540, 500, 300), fill="#FFFFFF", font=16)
    d.group("app_ops", "Cross-cutting Services", (110, 960, 560, 970), fill="#FBFDFF", font=18)
    d.group("composition", "Microsoft Agent Framework", (740, 740, 1400, 900), stroke=BLUE,
            dashed=True)
    d.group("evaluation", "Evaluation & Analytics", (740, 1700, 1400, 290), stroke="#9CC7EA",
            dashed=True)
    d.group("shared", "Shared Foundry platform", (2180, 430, 1140, 1560))
    d.group("foundry", "Microsoft Foundry", (2220, 490, 1060, 880), stroke=BLUE, spacing_left=56)
    d.group("foundry_project", "Foundry project", (2240, 540, 1020, 470), fill="#FBFDFF", font=16)
    d.group("foundry_models", "Model deployments", (2240, 1110, 1020, 240), fill="#FBFDFF", font=16)
    d.group("data", "Data Layer", (2220, 1430, 500, 500), fill="#FBFDFF", font=18)
    d.group("shared_ops", "Cross-cutting Services", (2760, 1430, 520, 500), fill="#FBFDFF", font=18)
    d.vertex("foundry_mark", "", f"shape=image;html=1;aspect=fixed;imageAspect=0;{icons['foundry_mark']};",
             (2236, 498, 30, 30))

    # External actors.
    d.node("browser", icons["person"], v["actor"], "Browser", (250, 160, 280, 140))
    d.node("entra", icons["entra"], "Microsoft Entra ID", "Identity \u00b7 RBAC", (780, 160, 280, 140))
    d.node("caller", icons["person"], "Foundry caller", "Responses API", (2300, 160, 320, 140))
    d.node("developer", icons["developer"], "Developer", "azd \u00b7 notebooks", (2920, 160, 280, 140))

    # Application-owned resources.
    d.node("api", icons["container_app"], v["api"], "FastAPI + React", (250, 600, 280, 140))
    d.node("managed_identity", icons["identity"], "Managed identity", "user-assigned \u00b7 no keys",
           (250, 1040, 280, 140))
    d.node("registry", icons["registry"], "Container Registry", "API + agent images",
           (250, 1380, 280, 140))
    d.node("log_analytics", icons["log_analytics"], "Log Analytics", "container logs",
           (250, 1700, 280, 140))

    # The composition both runtimes instantiate independently.
    agent_tile = {"tile_fill": "#FFFFFF", "tile_stroke": "#9CC7EA"}
    d.node("coordinator", icons["foundry_agent"], "Coordinator", "3 preference tools",
           (1260, 790, 300, 140), **agent_tile)
    for cid, (name, count), x in zip(("sp1", "sp2", "sp3", "offers"), v["specialists"],
                                     (800, 1140, 1480, 1820)):
        d.node(cid, icons["foundry_agent"], name, count, (x, 1130, 260, 140), **agent_tile)
    d.node("gate", None, v["gate"], "later turn \u00b7 single-use \u00b7 expiring",
           (800, 1420, 300, 140), tile_fill="#FFF8E6", tile_stroke="#E8B923")
    d.badge("instances_badge", "1 per runtime", (1960, 750, 150, 30))
    d.badge("domain_badge", v["domain_tools"], (1880, 1590, 230, 30), fill="#FFFFFF")

    # Foundry project objects.
    d.node("hosted", icons["foundry_agent"], v["hosted"], "hosted agent", (2300, 600, 320, 140))
    d.node("toolbox", icons["toolbox"], v["toolbox"], "Toolbox \u00b7 WebIQ", (2260, 820, 300, 140))
    d.node("skills", icons["skills"], "Skills \u00d7 4", "versioned", (2620, 820, 240, 140))
    d.node("memory", icons["memory"], v["memory"], "Memory \u00b7 per user", (2920, 820, 300, 140))

    # Model deployments on the shared Foundry resource.
    d.node("decision1", icons["model"], "Microsoft-Decision-1", "typed decisions",
           (2300, 1150, 320, 180), tile_stroke="#9CC7EA")
    for cid, label, x, w in (("duty_route", "route", 2312, 70), ("duty_rank", "rank", 2386, 70),
                             ("duty_check", "check", 2460, 70)):
        d.badge(cid, label, (x, 1292, w, 24))
    d.badge("duty_guard", "guard", (2534, 1292, 74, 24), fill="#FFFFFF", stroke=GREY, color=GREY,
            dashed=True)
    d.node("gpt", icons["model"], "gpt-5.4", "generative model", (2900, 1150, 300, 140))

    # Shared data and telemetry.
    d.node("cosmos", icons["cosmos"], "Azure Cosmos DB", v["database"], (2300, 1530, 320, 140))
    d.node("app_insights", icons["app_insights"], "Application Insights",
           f"ac.solution={v['solution']}", (2900, 1530, 300, 140))

    # Offline evaluation.
    d.node("eval_harness", icons["evaluation"], "Evaluation harness", "offline datasets",
           (800, 1760, 280, 140))
    d.node("d1_scorers", icons["evaluation"], "Decision-1 scorers", "labelled events",
           (1260, 1760, 300, 140))
    d.node("kql", icons["insights"], "KQL insights", "pass rate \u00b7 feedback", (1780, 1760, 280, 140))

    d.text("legend", "dashed = optional or supporting \u00b7 inventory and payments are simulated",
           (40, 2060, 1800, 30), size=16, color=MUTED, align="left")

    # Numbered request path.
    d.edge("e1a", "browser", "api", [(390, 300), (390, 600)], label="1 \u00b7 chat", label_at=0.2)
    d.edge("e1b", "caller", "hosted", [(2460, 300), (2460, 600)], label="1 \u00b7 Responses",
           label_at=0.2)
    d.edge("eA", "api", "coordinator", [(530, 670), (970, 670), (970, 860), (1260, 860)],
           label="in-process", dashed=True, label_at=0.25)
    d.edge("eB", "hosted", "coordinator", [(2300, 670), (1410, 670), (1410, 790)],
           label="in-process", dashed=True, label_at=0.35)
    d.edge("e2", "coordinator", "decision1",
           [(1560, 910), (2100, 910), (2100, 1090), (2540, 1090), (2540, 1150)],
           label="2 \u00b7 route", label_at=0.2)
    for cid, target, x in (("e3a", "sp1", 930), ("e3b", "sp2", 1270), ("e3c", "sp3", 1610),
                           ("e3d", "offers", 1950)):
        d.edge(cid, "coordinator", target, [(1410, 930), (1410, 1040), (x, 1040), (x, 1130)],
               label="3 \u00b7 delegate" if cid == "e3c" else "", label_at=0.08, label_offset=(78, 0))
    d.edge("e4", "offers", "decision1", [(2080, 1200), (2300, 1200)], label="4 \u00b7 rank")
    d.edge("e5", "composition", "decision1", [(2140, 1320), (2260, 1320), (2260, 1280), (2300, 1280)],
           label="5 \u00b7 check", label_at=0.25, label_offset=(0, 22))
    d.edge("e6", "composition", "cosmos", [(2140, 1530), (2200, 1530), (2200, 1600), (2300, 1600)],
           label="6 \u00b7 state", label_at=0.85, label_offset=(0, -20))
    d.edge("e7a", "sp1", "gate", [(870, 1270), (870, 1420)], label="7 \u00b7 " + v["request"],
           label_at=0.33)
    d.edge("e7b", "sp1", "gate", [(1030, 1270), (1030, 1420)], label="later turn \u00b7 " + v["confirm"],
           label_at=0.72)
    d.edge("e8", "composition", "app_insights",
           [(2140, 1610), (2170, 1610), (2170, 1740), (3050, 1740), (3050, 1670)],
           label="8 \u00b7 telemetry", label_at=0.55)

    # Supporting edges.
    d.edge("s_gpt", "composition", "gpt", [(2140, 870), (2160, 870), (2160, 1050), (3050, 1050),
                                           (3050, 1150)], label="reason", label_at=0.62, color=GREY)
    d.edge("s_tools", "coordinator", "toolbox", [(1560, 830), (2200, 830), (2200, 890), (2260, 890)],
           color=GREY)
    d.edge("s_mem", "coordinator", "memory", [(1560, 800), (2880, 800), (2880, 890), (2920, 890)],
           color=GREY)
    d.edge("s_skills", "toolbox", "skills", [(2560, 890), (2620, 890)], dashed=True, color=GREY)
    d.edge("s_guard", "composition", "decision1",
           [(2140, 1400), (2680, 1400), (2680, 1260), (2620, 1260)],
           label="guard", dashed=True, color=GREY, label_at=0.3)
    d.edge("s_kql", "app_insights", "kql", [(3130, 1670), (3130, 1830), (2060, 1830)],
           label="KQL", dashed=True, color=GREY, label_at=0.6)
    d.edge("s_logs", "api", "log_analytics", [(530, 700), (610, 700), (610, 1770), (530, 1770)],
           label="logs", dashed=True, color=GREY, label_at=0.75)
    return d


def main() -> None:
    for key, variant in VARIANTS.items():
        icons = load_icons(BACKUP / variant["source"])
        diagram = build(variant, icons)
        xml = diagram.to_xml(variant["title"].split(" \u2014 ")[0], f"{key}-decision1-flow")
        (HERE / variant["file"]).write_bytes(xml.encode("utf-8"))
        print(f"wrote {variant['file']}: {len(diagram.cells)} cells")


if __name__ == "__main__":
    main()
