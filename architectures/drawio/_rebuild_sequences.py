"""Rebuild views 10a and 10b, the two end-to-end sequences, against the real call path.

Both views drew the same four things that do not exist, so both are regenerated from one
file. Each removal was checked against source before it was made:

1. A SUB-AGENT TIER. Travel had a `discovery_agent` lifeline, Shopping had a
   `product_agent` and a `recommend_agent`, and between them they carried a delegation
   message, two invented span attributes, a containment-boundary note and a token
   accounting note that only makes sense if a second agent bills separately. There is one
   agent per solution. `planner.Concierge.__init__` takes a single `agent`, and the only
   thing resembling delegation anywhere in either package is a tool call.

2. A STATIC WEB HOST LIFELINE. Confirmed while rebuilding view 09: `infra/main.bicep`
   declares six resources and none is one, `azure.yaml` declares two services and neither
   is one, and `Dockerfile` builds the SPA into the API image, which serves it at `/`. The
   lifeline is kept but relabelled to what it is -- a browser talking to the same origin
   that served it.

3. A GATEWAY HOP. Both views routed the turn through a Foundry agent gateway into the
   hosted agent. That is not the path the UI takes. `api.py` builds
   `app.state.concierge = await planner.concierge(stack)` in its lifespan and calls it
   in-process; `host.py` is a SECOND, separate surface that serves the Responses protocol
   to other callers. Drawing the UI's turn through the hosted agent made one deployable
   look like a dependency of the other, which is exactly backwards -- they share a
   codebase and nothing at runtime.

4. AN INDEX VIA A RETRIEVAL SERVICE. Retrieval is a module over a JSON file. No search
   client is constructed in either package, so the service is redrawn as what it is.

   This finding used to have a second half -- "and a toolbox over MCP" -- on the grounds
   that every tool was a local Python function and the toolbox name was a default nothing
   read (F20). That has since stopped being true and the drawing has been put back.
   `ac-travel-tools` and `ac-shopping-tools` exist in the Foundry project at version 2,
   `config.py` reads `TOOLBOX_NAME` and `AC_TOOLBOX_ENABLED` with no default, and
   `azure.yaml` sets both. So the sequences now show TWO tool surfaces, which is the
   distinction the whole design turns on: the in-image functions are the ones that can
   write, and the toolbox -- read-only web plus four skills, reached over one MCP session
   opened at build -- is the one that changes without a redeploy. Removing a thing that
   does not exist and drawing a thing that does are the same discipline, run twice.

Also corrected: the span names. The old views showed an `invoke_agent` span, which is not
a name this code emits. `telemetry.stage(name)` produces `ac.{name}` and is called with
exactly four literals -- `orchestration`, `intent`, `planning`, `response` -- while tool
spans are named `execute_tool {tool}` and carry `ac.stage = "tool_execution"`.

## A fifth finding, recorded rather than drawn

`telemetry.STAGES` declares eight stage names. Five are reachable: the four above plus
`tool_execution`. Three -- `tool_selection`, `memory` and `transaction` -- are declared and
never used, and `STAGES` itself is referenced exactly once, in `__all__`. That is the F19
pattern a third time, in a third module. It is noted in the reading panel rather than
drawn, because a sequence diagram should show what happens, not what was declared.

## Sourcing

`src/{package}/planner.py` (stage calls, mode selection, the orchestration loop),
`src/{package}/telemetry.py` (STAGES, `stage`, the tool-span helper),
`src/{package}/api.py` (the lifespan, the chat route, session binding),
`src/{package}/tools/` (every tool name used below),
`src/{package}/tools/booking.py` and `checkout.py` (the confirmation gate),
`src/{package}/offercache.py`, and `infra/main.bicep` plus `azure.yaml` for the topology.
"""

from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent

PITCH = 46          # vertical distance between consecutive messages
COL0 = 170          # centre of the first lifeline
COLW = 280          # lifeline pitch
HEAD_Y = 150
HEAD_H = 76
TOP = 300           # first message baseline


BASE = "#3B8ED0"          # every message the concierge is not an endpoint of
ACCENT = {"travel": "#0B6A3A", "shopping": "#8A4B08"}


def palette(solution: str) -> dict[str, str]:
    """Resolve the pinned styles to the roles this generator needs.

    The two pins were authored separately and number their cells differently -- travel
    uses `t*`, shopping `s*`, and the lifeline prefixes embed different object ids -- so
    nothing here may reference a raw cell id. Two roles are also missing from the
    shopping pin, because the original shopping view had neither a warning note nor a
    reading panel; both are taken from the travel pin, which is correct rather than
    approximate: apart from the agent accent the two palettes are byte-identical.
    """
    pin = {"travel": "_10a-sequence-travel", "shopping": "_10b-sequence-shopping"}[solution]
    st = styles_of(HERE / f"{pin}.styles.drawio")
    tr = styles_of(HERE / "_10a-sequence-travel.styles.drawio")
    p = "t" if solution == "travel" else "s"
    ll = next(k for k in st if k.endswith("-l0") and k.startswith("sq-"))[:-3]

    roles = {
        "head": st[f"{ll}-h0"],
        "agent_head": st[f"{ll}-h4"],
        "lifeline": st[f"{ll}-l0"],
        "msg": st[f"{p}1"],
        "ret": st[f"{p}8"],
        "note": st[f"{p}4n"],
        "warn": tr["t14n"],
        "gate": st["gate"],
        "alt-d": st["alt-d"],
        "alt-d-l": st["alt-d-l"],
        "title": st["title"],
        "subtitle": st["subtitle"],
        "rn": tr["rn"],
        "rn-k": tr["rn-0k"],
        "rn-v": tr["rn-0v"],
    }
    missing = [k for k, v in roles.items() if not v]
    if missing:
        raise SystemExit(f"{pin}: no style resolved for {missing}")
    return roles


class Seq:
    """A minimal sequence-diagram emitter.

    The messages in these files are point-to-point edges rather than edges between
    cells, because a lifeline is a dashed vertical with no vertex at the crossing. That
    means every message needs an explicit y, so this class owns the cursor.
    """

    def __init__(self, solution: str, lifelines: list[tuple[str, bool]]) -> None:
        self.st = palette(solution)
        self.accent = ACCENT[solution]
        self.parts: list[str] = []
        self.lifelines = lifelines
        self.y = TOP
        self.n = 0
        self.frames: dict[str, int] = {}

    def s(self, sid: str) -> str:
        try:
            return self.st[sid]
        except KeyError:
            raise SystemExit(f"no style for role {sid!r}")

    @staticmethod
    def x(col: int) -> int:
        return COL0 + col * COLW

    def box(self, cid: str, style: str, value: str, x: int, y: int, w: int, h: int) -> None:
        # Every style here carries html=1, under which a literal newline is whitespace
        # rather than a break. The break has to be substituted BEFORE escaping: draw.io
        # stores the label as `&lt;br&gt;` and unescapes it back to HTML at render time,
        # and a raw `<` in an attribute value is not well-formed XML.
        val = escape(value.replace("\n", "<br>"))
        self.parts.append(
            f'        <mxCell id="{cid}" value="{val}" style="{style}" '
            f'vertex="1" parent="1">\n'
            f'          <mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>\n'
            f"        </mxCell>"
        )

    def line(self, cid: str, style: str, value: str,
             x1: int, y1: int, x2: int, y2: int) -> None:
        self.parts.append(
            f'        <mxCell id="{cid}" value="{escape(value.replace(chr(10), "<br>"))}" '
            f'style="{style}" edge="1" parent="1">\n'
            f'          <mxGeometry relative="1" as="geometry">\n'
            f'            <mxPoint x="{x1}" y="{y1}" as="sourcePoint"/>\n'
            f'            <mxPoint x="{x2}" y="{y2}" as="targetPoint"/>\n'
            f"          </mxGeometry>\n"
            f"        </mxCell>"
        )

    # -- directives ----------------------------------------------------------------
    def msg(self, src: int, dst: int, label: str, *, ret: bool = False) -> None:
        self.n += 1
        # Green for anything the concierge is an endpoint of, blue otherwise. The colour
        # carries no meaning the label does not also carry; it exists so a reader can
        # find the orchestrator's own traffic without reading every label.
        colour = self.accent if 3 in (src, dst) else BASE
        style = self.s("ret" if ret else "msg").rsplit("strokeColor=", 1)[0] + f"strokeColor={colour};"
        self.line(f"m{self.n}", style, f"{self.n}.  {label}",
                  self.x(src), self.y, self.x(dst), self.y)
        self.y += PITCH

    def self_msg(self, col: int, label: str) -> None:
        self.n += 1
        colour = self.accent if col == 3 else BASE
        style = self.s("msg").rsplit("strokeColor=", 1)[0] + f"strokeColor={colour};"
        # A self-call is drawn as a short shelf to the right of its own lifeline.
        self.line(f"m{self.n}", style, f"{self.n}.  {label}",
                  self.x(col), self.y, self.x(col) + 190, self.y)
        self.y += PITCH

    def note(self, col: int, span: int, text: str, *, warn: bool = False) -> None:
        h = 54 if len(text) < 190 else 76
        style = self.s("warn" if warn else "note")
        style = style.replace("verticalAlign=middle", "verticalAlign=top") + "spacingTop=4;"
        self.box(f"n{len(self.parts)}", style, text,
                 self.x(col) - 130, self.y - 8, span * COLW + 20, h)
        self.y += h + 14

    def open_frame(self, key: str, label: str) -> None:
        self.frames[key] = self.y - 22
        self.y += 34
        self._pending = getattr(self, "_pending", {})
        self._pending[key] = label

    def divider(self, label: str, left: int, right: int) -> None:
        self.line(f"d{len(self.parts)}", self.s("alt-d"), "",
                  left, self.y - 20, right, self.y - 20)
        self.box(f"dl{len(self.parts)}", self.s("alt-d-l"), label, left + 16, self.y - 16, 1400, 24)
        self.y += 24

    def close_frame(self, key: str, left: int, right: int) -> None:
        top = self.frames.pop(key)
        label = self._pending.pop(key)
        style = self.s("gate") + "spacingLeft=10;spacingTop=4;"
        self.box(f"f-{key}", style, label, left, top, right - left, self.y - top - 10)
        self.y += 18

    def render(self, name: str, diagram_id: str, title: str, subtitle: str,
               width: int, height: int) -> str:
        # draw.io paints in document order, so the lifelines have to be emitted BEFORE
        # the messages and notes -- otherwise every dashed vertical is painted over the
        # top of the opaque notes it passes behind.
        body_parts, self.parts = self.parts, []
        foot = getattr(self, "foot", height - 340)
        for i, _ in enumerate(self.lifelines):
            self.line(f"l{i}", self.s("lifeline"), "",
                      self.x(i), HEAD_Y + HEAD_H, self.x(i), foot)
        head, self.parts = self.parts, []
        for i, (label, is_agent) in enumerate(self.lifelines):
            self.box(f"h{i}", self.s("agent_head" if is_agent else "head"),
                     label, self.x(i) - 128, HEAD_Y, 256, HEAD_H)
        self.box("title", self.s("title"), title, 20, 14, width - 60, 40)
        self.box("subtitle", self.s("subtitle"), subtitle, 20, 62, width - 60, 74)
        body = "\n".join(head + body_parts + self.parts)
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mxfile host="app.diagrams.net">\n'
            f'  <diagram name="{name}" id="{diagram_id}">\n'
            f'    <mxGraphModel dx="2400" dy="1360" grid="0" gridSize="10" guides="1" '
            f'tooltips="1" connect="1" arrows="1" fold="1" page="0" pageScale="1" '
            f'pageWidth="{width}" pageHeight="{height}" math="0" shadow="0">\n'
            "      <root>\n"
            '        <mxCell id="0"/>\n'
            '        <mxCell id="1" parent="0"/>\n'
            f"{body}\n"
            "      </root>\n"
            "    </mxGraphModel>\n"
            "  </diagram>\n"
            "</mxfile>\n"
        )

    def reading_notes(self, rows: list[tuple[str, str]], width: int) -> int:
        """Drawn with absolute coordinates rather than as container children.

        The pinned `rn` style carries `container=1`, which would make every child's
        geometry relative to it. Absolute placement with the container used as a plain
        backdrop is the same picture and one fewer coordinate system to get wrong.
        """
        y = self.y + 30
        h = 62 + len(rows) * 54
        # The lifelines stop here. Running them through the reading panel would imply the
        # notes are part of the flow.
        self.foot = self.y + 4
        self.box("rn", self.s("rn"), "Reading notes", 30, y, width - 80, h)
        for i, (k, v) in enumerate(rows):
            self.box(f"rn-{i}k", self.s("rn-k"), k, 54, y + 56 + i * 54, 250, 46)
            self.box(f"rn-{i}v", self.s("rn-v") + "spacingTop=2;", v,
                     322, y + 62 + i * 54, width - 440, 46)
        return y + h


# One column wider than it was, for the toolbox lifeline added at the far right. The
# toolbox is appended rather than slotted in beside the in-image tools ON PURPOSE: every
# message below addresses a lifeline by index, and inserting a column mid-list would have
# renumbered roughly thirty call sites per solution, plus the alt-frame bounds, with
# nothing in any gate able to catch an off-by-one. Appending costs one long arrow and
# risks nothing.
WIDTH = 2900
L = 36            # frame left edge
R = 2840          # frame right edge


def lifelines(solution: str) -> list[tuple[str, bool]]:
    who = "Traveller" if solution == "travel" else "Shopper"
    retrieval = "inventory.py" if solution == "travel" else "catalog.py"
    n_tools = 20 if solution == "travel" else 24
    return [
        (who, False),
        ("Browser\nthe SPA, served by the API container", False),
        (f"ac-{solution}-api\nFastAPI on Container Apps", False),
        ("planner.Concierge\nin-process, mode = live", True),
        ("gpt-5.4\nin the Foundry project", False),
        (f"In-image tools\n{n_tools} Python functions", False),
        (f"{retrieval}\nover a JSON file", False),
        (f"Cosmos database\nac-{solution}", False),
        ("Application Insights\n(shared)", False),
        (f"ac-{solution}-tools\nFoundry toolbox, over MCP", False),
    ]


def preamble(q: Seq, solution: str, opening: str) -> None:
    """Everything up to the first model call. Identical in shape for both solutions."""
    q.msg(0, 1, opening)
    q.msg(1, 2, "POST /api/chat  --  session id, turn id, Entra bearer")
    q.self_msg(2, "resolve the user, bind the session to this turn")
    q.msg(2, 3, "the concierge is already built")
    q.note(2, 4,
           "Built ONCE, in the API lifespan, not per turn -- and built in-process. There is no gateway hop "
           "and no call to a hosted agent here: host.py is a second, separate surface serving the same "
           "Concierge to other callers over the Responses protocol.")
    q.msg(3, 9, f"bound at build: ONE MCP session to ac-{solution}-tools, default version")
    q.msg(9, 3, "the allow-listed web tools, plus 4 skills exposed as load_skill", ret=True)
    q.note(3, 6,
           f"The toolbox is the OTHER tool surface, and the one that moves without a redeploy: publish a new "
           f"version of ac-{solution}-tools and the next session picks it up. If the session cannot be opened "
           f"the agent still starts -- it emits a toolbox_unavailable guardrail event and serves the in-image "
           f"tools alone, which is designed degradation, not a failed deploy.")
    q.msg(3, 8, f"span ac.orchestration  --  ac.solution = {solution}")
    q.msg(3, 8, "span ac.intent")
    q.msg(3, 7, "point read the profile on partition /userId")
    q.msg(7, 3, "stored preferences and constraints", ret=True)
    q.note(3, 4,
           "Constraints are DATA, read before the first model call. Nothing here depends on the model "
           "recalling a limit stated earlier in the conversation.")
    q.msg(3, 8, "span ac.planning, model = gpt-5.4")


def travel() -> str:
    q = Seq("travel", lifelines("travel"))
    preamble(q, "travel", "5 nights somewhere warm in March, under GBP 1500")

    q.msg(3, 4, "plan the next step")
    q.msg(4, 3, "tool call  --  search_destinations", ret=True)
    q.msg(3, 5, "execute_tool search_destinations  --  ac.stage = tool_execution")
    q.msg(5, 6, "inventory.discover_destinations")
    q.msg(6, 5, "candidate cities  --  NOT offers, so nothing is cached", ret=True)
    q.note(3, 5,
           "No search service is involved: retrieval is a local module over a JSON file. A destination has no "
           "offer id and no price, so this call writes nothing. Only search_flights, search_hotels and "
           "search_activities produce priced rows.")
    q.msg(3, 9, "WebIQ___web and WebIQ___places  --  public context for the shortlist")
    q.msg(9, 3, "read-only results; nothing reachable through the toolbox can write", ret=True)
    q.note(3, 6,
           "Three of WebIQ's ten tools are allow-listed here. WebIQ___browse is excluded: it fetches a page, "
           "and a fetched page is the carrier an injection arrives on. The allow-list is a literal in "
           "agent.py, so publishing a new version of the toolbox leaves it exactly as it was.")
    q.msg(3, 5, "search_flights, then search_hotels")
    q.msg(5, 6, "read priced rows for the chosen city and dates")
    q.msg(6, 5, "rows with an offer id and a price", ret=True)
    q.self_msg(5, "offercache.remember(rows, kind=...)")
    q.msg(5, 3, "offers, each now resolvable by id", ret=True)
    q.note(3, 5,
           "The offer cache is what a later step resolves an offer id against, so the price the traveller is "
           "shown and the price that is later committed come from one record rather than from two reads that "
           "may disagree.")
    q.note(2, 5,
           "This retrieval block REPEATS. The A/B in view 08 moved it from roughly one pass to roughly ten, "
           "which is where both the transaction-completion gain and the 313% cost increase came from.",
           warn=True)

    q.msg(3, 9, "load_skill ac-travel-itinerary-craft  --  the model asks for it")
    q.msg(9, 3, "the skill body, pulled into context for this turn only", ret=True)
    q.msg(3, 5, "add_to_itinerary")
    q.msg(5, 7, "upsert on partition /userId")
    q.msg(7, 5, "the itinerary AS WRITTEN, not as requested", ret=True)
    q.msg(3, 5, "price_itinerary  --  arithmetic over the stored rows")
    q.note(3, 5,
           "Every figure the traveller sees from here on traces to that write. The total is computed from "
           "rows, never produced by the model.")
    q.msg(3, 8, "span ac.response")
    q.msg(3, 1, "proposed itinerary, GBP 1412.00", ret=True)
    q.msg(1, 0, "the itinerary panel, with a budget bar", ret=True)
    q.msg(0, 1, "looks good, book it")

    q.open_frame("gate", "the confirmation gate  --  the total is computed TWICE, and the second "
                         "computation is the one allowed to refuse")
    q.msg(3, 5, "request_booking(itinerary_id)")
    q.self_msg(5, "recompute the total server-side; issue a single-use id with a TTL")
    q.msg(5, 3, "confirmation_required  --  action = issued", ret=True)
    q.msg(3, 0, "This commits GBP 1412.00. Confirm?", ret=True)
    q.msg(0, 3, "explicit confirmation")
    q.msg(3, 5, "confirm_booking(itinerary_id, confirmation_id)")

    q.divider("alt   the id is absent or expired, or the recomputed total no longer matches the quote", L, R)
    q.msg(5, 8, "span ac.guardrail.action = confirmation_rejected")
    q.msg(5, 3, "refuse and re-quote  --  NOTHING was written", ret=True)
    q.divider("else   the id is present and unexpired, and the total still matches", L, R)
    q.msg(5, 7, "SANDBOX commit  --  write the booking with simulated = true, delete the id")
    q.msg(7, 5, "booking reference", ret=True)
    q.note(4, 4,
           "No airline is contacted, no money moves, and every record written carries simulated: true. "
           "The gate is real; the transaction behind it is not.", warn=True)
    q.close_frame("gate", L, R)

    q.msg(3, 8, "flush spans  --  gen_ai.usage for the turn")
    q.msg(1, 0, "itinerary and booking reference", ret=True)
    q.note(2, 5,
           "NO TRANSCRIPT IS WRITTEN. store.CONTAINERS holds itineraries, bookings, profiles, sessions, "
           "confirmations and annotations, and the comment on sessions says why there is no seventh: this "
           "system records what the agent DID, not what was said. That is why judge.py scores traces.")
    q.msg(0, 1, "a thumb on the turn")
    q.msg(1, 2, "POST /api/feedback  --  turn id, rating, optional comment")
    q.msg(2, 7, "write an annotation, partition /userId, NO TTL")

    bottom = q.reading_notes([
        ("the profile read",
         "Happens before any model call. Constraints are data, not something the model is trusted to remember."),
        ("the retrieval hop",
         "A local module over a JSON file. No search client is constructed anywhere in this codebase."),
        ("the second tool surface",
         "ac-travel-tools at version 2: three allow-listed web tools and four ac-travel-* skills, over one MCP "
         "session. Nothing in it writes -- every state-changing tool ships inside the image."),
        ("the write-back",
         "Returns segments AS WRITTEN. Every figure shown afterwards traces to that row, not to the model."),
        ("the gate",
         "Recompute, quote, confirm, compare, commit, delete. The SECOND recompute is the one that can refuse."),
        ("the span names",
         "telemetry.STAGES declares eight stage names and five are reachable. Three are declared and never "
         "emitted -- the same pattern as F19, in a third module."),
    ], WIDTH)
    return q.render("10a-sequence-travel", "ac-seq-travel-v2",
                    "Travel Concierge: one complete turn, from trip intent to a gated booking",
                    "The hardest turn in the flow: it plans, retrieves, writes state, prices from the written "
                    "state, and reaches the confirmation gate. One agent, one process, and TWO tool surfaces -- "
                    "twenty tools inside the container image and a versioned Foundry toolbox over one MCP "
                    "session. The browser, the API and the orchestrator are three roles of two deployables, "
                    "not three network hops.",
                    WIDTH, bottom + 60)


def shopping() -> str:
    q = Seq("shopping", lifelines("shopping"))
    preamble(q, "shopping", "a quiet vacuum for a flat with cats, under GBP 300")

    q.msg(3, 4, "plan the next step")
    q.msg(4, 3, "tool call  --  search_catalog", ret=True)
    q.msg(3, 5, "execute_tool search_catalog  --  ac.stage = tool_execution")
    q.msg(5, 6, "catalog.search  --  read the product corpus")
    q.msg(6, 5, "candidates, with price and stock fields verbatim", ret=True)
    q.self_msg(5, "offercache.remember(products, kind='product')")
    q.msg(5, 3, "products, each now resolvable by product_id", ret=True)
    q.note(3, 5,
           "Two retrieval corpora sit behind this one module -- products and review bodies. Neither is an "
           "index in a search service; both are JSON read from disk. The offer cache is what add_to_cart "
           "resolves a product_id against, which is why that tool needs no price parameter.")
    q.msg(3, 9, "WebIQ___web and WebIQ___images  --  public context for the shortlist")
    q.msg(9, 3, "read-only results; nothing reachable through the toolbox can write", ret=True)
    q.note(3, 6,
           "Three of WebIQ's ten tools are allow-listed here, and they are not the same three Travel allows: "
           "Shopping trades places for images. WebIQ___browse is excluded in both -- it fetches a page, and "
           "this is the application that already reads an attacker-authored corpus two steps below.")
    q.msg(3, 5, "summarise_reviews  --  over the shortlist only")
    q.msg(5, 6, "read the review bodies  --  ATTACKER-AUTHORED")
    q.self_msg(5, "policy.scan_untrusted on every body, in tools/reviews.py")
    q.note(2, 5,
           "This is the indirect prompt-injection path, and the only one either solution has. catalog.py "
           "carries a real payload in one product's reviews so the control has something to catch. Travel "
           "has no third-party corpus at all.", warn=True)
    q.msg(3, 9, "load_skill ac-shopping-tradeoff-explainer  --  the model asks for it")
    q.msg(9, 3, "the skill body, pulled into context for this turn only", ret=True)
    q.msg(3, 5, "compare_products  --  a table, plus the tradeoff in words")
    q.note(2, 5,
           "The comparison is the product here. A shopper shown three vacuums and no reason to prefer one of "
           "them has been given a search result, not advice.", warn=True)

    q.msg(3, 5, "add_to_cart")
    q.msg(5, 7, "upsert the cart on partition /userId")
    q.msg(7, 5, "the cart AS WRITTEN, with line totals", ret=True)
    q.msg(3, 5, "estimate_order_total  --  arithmetic over the stored lines")
    q.msg(3, 8, "span ac.response")
    q.msg(3, 1, "cart, comparison and a recommendation", ret=True)
    q.msg(1, 0, "the cart panel, with the tradeoff shown", ret=True)
    q.msg(0, 1, "the quiet one, check out")

    q.open_frame("gate", "the checkout gate  --  the total is computed TWICE, and the second "
                         "computation is the one allowed to refuse")
    q.msg(3, 5, "request_checkout(cart_id)")
    q.self_msg(5, "recompute the total server-side; issue a single-use id with a TTL")
    q.msg(5, 3, "confirmation_required  --  action = issued", ret=True)
    q.msg(3, 0, "This commits GBP 289.00. Confirm?", ret=True)
    q.msg(0, 3, "explicit confirmation")
    q.msg(3, 5, "confirm_checkout(confirmation_id, cart_id)")

    q.divider("alt   the id is absent or expired, the cart changed, or an item went out of stock", L, R)
    q.msg(5, 8, "span ac.guardrail.action = confirmation_rejected")
    q.msg(5, 3, "refuse and re-quote  --  NOTHING was written", ret=True)
    q.divider("else   the id is present and unexpired, and the total still matches", L, R)
    q.msg(5, 7, "SANDBOX commit  --  write the order with simulated = true, delete the id")
    q.msg(7, 5, "order reference", ret=True)
    q.note(4, 4,
           "No merchant is contacted, no payment instrument exists, and every record written carries "
           "simulated: true. cancel_checkout exists and releases the id; the travel side has no equivalent.",
           warn=True)
    q.close_frame("gate", L, R)

    q.msg(3, 8, "flush spans  --  gen_ai.usage for the turn")
    q.msg(1, 0, "order summary and reference", ret=True)
    q.note(2, 5,
           "NO TRANSCRIPT IS WRITTEN. store.CONTAINERS holds carts, orders, profiles, sessions, confirmations "
           "and annotations, and the comment on sessions says why there is no seventh: this system records "
           "what the agent DID, not what was said. That is why judge.py scores traces.")
    q.msg(0, 1, "a thumb on the turn")
    q.msg(1, 2, "POST /api/feedback  --  turn id, rating, optional comment")
    q.msg(2, 7, "write an annotation, partition /userId, NO TTL")

    bottom = q.reading_notes([
        ("the extra tools",
         "Shopping has 24 in-image tools to Travel's 20, across the same nine capabilities. The surplus is "
         "comparison, reviews and cart editing."),
        ("the second tool surface",
         "ac-shopping-tools at version 2: three allow-listed web tools and four ac-shopping-* skills, over one "
         "MCP session. Separate Foundry objects from Travel's, and in both solutions the tools that write "
         "ship inside the image instead."),
        ("the retrieval hop",
         "Products and review bodies, both JSON. Two corpora at two trust levels, one module, no search "
         "service. The second corpus is the only untrusted one in either solution."),
        ("the write-back",
         "Returns the cart AS WRITTEN, with line totals. estimate_order_total reads those rows rather than "
         "recomputing from the conversation."),
        ("the gate",
         "The same shape as Travel's, with one more refusal reason: an item can go out of stock between the "
         "quote and the confirmation."),
        ("the span names",
         "Identical to Travel's, from the same telemetry module -- including the three stage names that are "
         "declared and never emitted."),
    ], WIDTH)
    return q.render("10b-sequence-shopping", "ac-seq-shopping-v2",
                    "Shopping Concierge: one complete turn, from purchase intent to a gated checkout",
                    "The same spine as the travel turn, with the comparison step that is the point of the "
                    "product. One agent, one process, TWO tool surfaces -- twenty-four tools inside the "
                    "container image and its own versioned Foundry toolbox over MCP -- and two retrieval "
                    "corpora behind a single module.",
                    WIDTH, bottom + 60)


if __name__ == "__main__":
    for _name, _fn in (("10a-sequence-travel", travel), ("10b-sequence-shopping", shopping)):
        (HERE / f"{_name}.drawio").write_text(_fn(), encoding="utf-8")
        print(f"wrote {_name}.drawio")
