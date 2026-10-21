"""Build the Agentic Commerce deck from the rendered architecture exports.

The deck is generated rather than hand-built for the same reason the diagrams are: a
slide that is typed by hand drifts from the implementation the moment the implementation
changes, and nobody re-reads a deck. Every figure on every slide below is either read out
of `architectures/img/` or was verified against the source before it was written here;
the provenance of each number is in the comment above it.

Style is Microsoft Fluent standard: white surfaces, near-black type, one accent blue.
No tenant, account, project, resource-group or subscription identifier appears anywhere
in the output -- see `SHARED_AZURE_RESOURCES.md` for why, and the `check_deck.py`
companion for the test that enforces it.

    python build_deck.py

Writes `agentic-commerce-on-microsoft-foundry.pptx` beside this file.
"""

from __future__ import annotations

import pathlib

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

import layout
from layout import EMU_PER_IN

Image.MAX_IMAGE_PIXELS = None

HERE = pathlib.Path(__file__).resolve().parent
IMG = HERE.parent / "architectures" / "img"
OUT = HERE / "agentic-commerce-on-microsoft-foundry.pptx"

# Fluent neutrals plus one accent. Deliberately few: the diagrams carry the colour, and a
# deck that introduces a second palette next to them reads as two decks stapled together.
INK = RGBColor(0x20, 0x1F, 0x1E)        # neutralPrimary
MUTED = RGBColor(0x60, 0x5E, 0x5C)      # neutralSecondary
FAINT = RGBColor(0xA1, 0x9F, 0x9D)      # neutralTertiary
RULE = RGBColor(0xE1, 0xDF, 0xDD)       # neutralLight
BLUE = RGBColor(0x00, 0x78, 0xD4)       # communicationPrimary
GOOD = RGBColor(0x10, 0x7C, 0x10)       # green
WARN = RGBColor(0xA4, 0x26, 0x2C)       # red
WASH = RGBColor(0xFA, 0xF9, 0xF8)       # neutralLighterAlt
WHITE = RGBColor(0xFF, 0xFF, 0xFF)

FONT = "Segoe UI"
FONT_L = "Segoe UI Light"
MONO = "Consolas"

W, H = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.75)


def _deck() -> Presentation:
    prs = Presentation()
    prs.slide_width, prs.slide_height = W, H
    return prs


def _blank(prs: Presentation):
    """A slide with nothing on it -- layout 6 -- on a white background."""
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bg = s.background.fill
    bg.solid()
    bg.fore_color.rgb = WHITE
    return s


def _textbox(slide, x, y, w, h, *, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    """The box and its frame, for callers that must resize the box after filling it."""
    box = slide.shapes.add_textbox(x, y, w, h)
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.paragraphs[0].alignment = align
    return box, tf


def _text(slide, x, y, w, h, *, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    return _textbox(slide, x, y, w, h, align=align, anchor=anchor)[1]


def _run(para, text, *, size=18, bold=False, color=INK, font=FONT, italic=False):
    r = para.add_run()
    r.text = text
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.italic = italic
    r.font.color.rgb = color
    r.font.name = font
    return r


def _rect(slide, x, y, w, h, fill, *, line=None):
    from pptx.enum.shapes import MSO_SHAPE

    sh = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
    sh.fill.solid()
    sh.fill.fore_color.rgb = fill
    if line is None:
        sh.line.fill.background()
    else:
        sh.line.color.rgb = line
        sh.line.width = Pt(0.75)
    sh.shadow.inherit = False
    return sh


def _heading(slide, title, kicker=None):
    """Kicker above, title below, hairline under. Every content slide starts here."""
    y = MARGIN - Inches(0.18)
    if kicker:
        tf = _text(slide, MARGIN, y, W - 2 * MARGIN, Inches(0.3))
        _run(tf.paragraphs[0], kicker.upper(), size=11, bold=True, color=BLUE)
        y += Inches(0.34)
    tf = _text(slide, MARGIN, y, W - 2 * MARGIN, Inches(0.7))
    _run(tf.paragraphs[0], title, size=30, font=FONT_L)
    bottom = y + Inches(0.72)
    _rect(slide, MARGIN, bottom, W - 2 * MARGIN, Emu(9525), RULE)
    return bottom + Inches(0.28)


def _note(slide, text, *, color=MUTED, size=13, italic=True):
    """A single line pinned to the bottom margin."""
    tf = _text(slide, MARGIN, H - Inches(0.82), W - 2 * MARGIN, Inches(0.4))
    _run(tf.paragraphs[0], text, size=size, color=color, italic=italic)


def _fit(path: pathlib.Path, box_x, box_y, box_w, box_h):
    """Largest rect with the image's aspect ratio that fits the box, centred in it.

    The exports run from 0.64 to 2.79 in aspect ratio -- a 16:9 slide flatters none of
    them automatically, and stretching an architecture diagram is how a diagram starts
    lying about its own proportions.
    """
    iw, ih = Image.open(path).size
    scale = min(box_w / iw, box_h / ih)
    w, h = int(iw * scale), int(ih * scale)
    return int(box_x + (box_w - w) / 2), int(box_y + (box_h - h) / 2), w, h


def _figure(prs, name, title, kicker, caption):
    """Full-width figure slide: heading, the export fitted below it, one caption line."""
    s = _blank(prs)
    top = _heading(s, title, kicker)
    box_h = H - top - Inches(1.05)
    x, y, w, h = _fit(IMG / name, MARGIN, top, W - 2 * MARGIN, box_h)
    s.shapes.add_picture(str(IMG / name), x, y, w, h)
    _note(s, caption)
    return s


def _figure_with_points(prs, name, title, kicker, points, caption=None):
    """Tall exports get the left third and the argument gets the right two thirds."""
    s = _blank(prs)
    top = _heading(s, title, kicker)
    box_h = H - top - (Inches(1.05) if caption else Inches(0.5))
    img_w = (W - 2 * MARGIN) * 0.40
    x, y, w, h = _fit(IMG / name, MARGIN, top, int(img_w), int(box_h))
    s.shapes.add_picture(str(IMG / name), x, y, w, h)

    tx = MARGIN + int(img_w) + Inches(0.5)
    tw = W - tx - MARGIN
    tf = _text(s, tx, top, tw, box_h)
    for i, (head, body) in enumerate(points):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(10)
        _run(p, head, size=17, bold=True)
        if body:
            b = tf.add_paragraph()
            b.space_after = Pt(16)
            _run(b, body, size=14, color=MUTED)
    _autofit(tf, int(tw), box_h / EMU_PER_IN, where=f"{title!r} points")
    if caption:
        _note(s, caption)
    return s


def _autofit(tf, width_emu, avail_in, *, floor=0.78, where=""):
    """Shrink a filled text frame until it measurably fits ``avail_in`` inches.

    Four slides shipped with their body copy hanging out of the bottom of its box and
    into the caption underneath -- and one ran off the slide entirely -- because the
    geometry here is fixed and the copy is not. Nothing measured the two against each
    other, so the overflow was invisible in the `.pptx` and visible only to a human
    looking at a rendered slide, which is how it survived four review passes.

    Scaling is applied from a snapshot rather than compounded, so a size lands on the
    same value whatever route got it there, and the result is re-measured after
    rounding rather than assumed -- rounding 14pt down by 4% gives 13.5pt, which is
    slightly *more* than 4% smaller, and trusting the intended scale instead of the
    applied one is how a fitter ends up certifying a box it just overfilled.

    Raises rather than returning an overflowing frame. A deck that fails to build is a
    problem someone fixes; a deck that builds wrong is a problem someone presents.
    """
    original = [
        ([r.font.size.pt if r.font.size is not None else 18.0 for r in p.runs],
         p.space_before.pt if p.space_before is not None else None,
         p.space_after.pt if p.space_after is not None else None)
        for p in tf.paragraphs
    ]

    def apply(scale):
        for para, (sizes, before, after) in zip(tf.paragraphs, original):
            for run, size in zip(para.runs, sizes):
                run.font.size = Pt(round(size * scale * 2) / 2)
            if before is not None:
                para.space_before = Pt(round(before * scale * 2) / 2)
            if after is not None:
                para.space_after = Pt(round(after * scale * 2) / 2)

    scale = 1.0
    while scale >= floor - 1e-9:
        apply(scale)
        if layout.text_height(tf, width_emu) <= avail_in:
            return scale
        scale -= 0.02

    apply(1.0)
    needed = layout.text_height(tf, width_emu)
    raise ValueError(
        f"{where or 'a text frame'} needs {needed:.2f}in and has {avail_in:.2f}in; "
        f"even at {floor:.0%} it does not fit. Cut the copy or change the layout -- "
        f"do not raise the floor, which only moves the overflow into unreadable type."
    )


def _bullets(prs, title, kicker, points, caption=None, cols=1):
    s = _blank(prs)
    top = _heading(s, title, kicker)
    avail = W - 2 * MARGIN
    col_w = (avail - Inches(0.6)) / cols if cols > 1 else avail
    per = (len(points) + cols - 1) // cols
    for c in range(cols):
        chunk = points[c * per:(c + 1) * per]
        if not chunk:
            continue
        x = MARGIN + c * (col_w + Inches(0.6))
        box_h = H - top - Inches(1.0)
        tf = _text(s, int(x), top, int(col_w), box_h)
        for i, (head, body) in enumerate(chunk):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.space_after = Pt(6)
            _run(p, head, size=18, bold=True)
            if body:
                b = tf.add_paragraph()
                b.space_after = Pt(18)
                _run(b, body, size=14, color=MUTED)
        _autofit(tf, int(col_w), box_h / EMU_PER_IN,
                 where=f"{title!r} column {c + 1}")
    if caption:
        _note(s, caption)
    return s


def _table(prs, title, kicker, headers, rows, *, caption=None, widths=None,
           emphasis=None, lead=None):
    """A table drawn from rectangles rather than a pptx table.

    python-pptx tables inherit a theme style that is not Fluent and cannot be fully
    overridden through the API; drawing the rules directly is less code than fighting it
    and produces the flat, hairline look the diagrams already use.
    """
    s = _blank(prs)
    top = _heading(s, title, kicker)
    if lead:
        # Measured, not assumed. A fixed 0.62in advance is one line of 15pt with room
        # to spare and two lines with none, so the moment a lead ran to two the table
        # header started 0.06in inside the bottom of it. Leads are short and the table
        # below is the point of the slide, so this moves the table down rather than
        # shrinking the lead to protect a number that was only ever a guess.
        tw = W - 2 * MARGIN
        box, tf = _textbox(s, MARGIN, top, tw, Inches(0.55))
        _run(tf.paragraphs[0], lead, size=15, color=MUTED)
        lead_h = layout.text_height(tf, int(tw))
        box.height = Inches(max(0.55, lead_h))
        top += Inches(max(0.62, lead_h + 0.07))

    avail = W - 2 * MARGIN
    widths = widths or [1.0 / len(headers)] * len(headers)
    xs, acc = [], MARGIN
    for fr in widths:
        xs.append(acc)
        acc += int(avail * fr)

    row_h = Inches(0.46)
    hdr_h = Inches(0.42)

    for i, head in enumerate(headers):
        tf = _text(s, int(xs[i]) + Inches(0.1), top, int(avail * widths[i]), hdr_h,
                   anchor=MSO_ANCHOR.MIDDLE)
        _run(tf.paragraphs[0], head, size=12, bold=True, color=MUTED)
    y = top + hdr_h
    _rect(s, MARGIN, y, avail, Emu(9525), FAINT)
    y += Inches(0.06)

    for r, row in enumerate(rows):
        if r % 2 == 1:
            _rect(s, MARGIN, y, avail, row_h, WASH)
        for i, cell in enumerate(row):
            colour, bold = INK, False
            if emphasis and (r, i) in emphasis:
                colour, bold = emphasis[(r, i)]
            font = MONO if i == 0 and cell.startswith("`") else FONT
            tf = _text(s, int(xs[i]) + Inches(0.1), y, int(avail * widths[i]), row_h,
                       anchor=MSO_ANCHOR.MIDDLE)
            _run(tf.paragraphs[0], cell.strip("`"), size=15, bold=bold, color=colour,
                 font=font)
        y += row_h
    if caption:
        _note(s, caption)
    return s


def _statement(prs, kicker, big, body, *, colour=INK, foot=None):
    """One sentence, large. Used where a slide has exactly one thing to say."""
    s = _blank(prs)
    tf = _text(s, MARGIN, Inches(1.05), W - 2 * MARGIN, Inches(0.4))
    _run(tf.paragraphs[0], kicker.upper(), size=12, bold=True, color=BLUE)

    # 36pt over three lines is the worst case on these slides; the body then starts
    # below it with room for three wrapped paragraphs before the footnote line. At 40pt
    # and 16pt the body ran past the bottom margin and printed through the footnote.
    tf = _text(s, MARGIN, Inches(1.5), W - 2 * MARGIN, Inches(2.5))
    _run(tf.paragraphs[0], big, size=36, font=FONT_L, color=colour)

    tf = _text(s, MARGIN, Inches(4.15), W - Inches(3.2), Inches(2.3))
    for i, para in enumerate(body):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(9)
        _run(p, para, size=14.5, color=MUTED)
    if foot:
        _note(s, foot)
    return s


def _metrics(prs, title, kicker, cards, caption=None):
    """Three or four number cards in a row."""
    s = _blank(prs)
    top = _heading(s, title, kicker)
    n = len(cards)
    gap = Inches(0.35)
    card_w = int((W - 2 * MARGIN - gap * (n - 1)) / n)
    card_h = Inches(2.8)
    y = top + Inches(0.5)
    # The value sits in a box wide enough that the longest string here ("+68.0 pp")
    # stays on one line. It wrapped at 38pt and the orphaned "pp" landed on top of the
    # label underneath it.
    for i, (value, label, sub, colour) in enumerate(cards):
        x = MARGIN + i * (card_w + gap)
        _rect(s, x, y, card_w, card_h, WASH, line=RULE)
        tf = _text(s, x + Inches(0.22), y + Inches(0.3), card_w - Inches(0.44),
                   Inches(0.8))
        _run(tf.paragraphs[0], value, size=31, font=FONT_L, color=colour)
        tf = _text(s, x + Inches(0.22), y + Inches(1.12), card_w - Inches(0.44),
                   Inches(0.65))
        _run(tf.paragraphs[0], label, size=15, bold=True)
        tf = _text(s, x + Inches(0.22), y + Inches(1.82), card_w - Inches(0.44),
                   Inches(0.85))
        _run(tf.paragraphs[0], sub, size=12, color=MUTED)
    if caption:
        _note(s, caption)
    return s


# ==================================================================================
# The deck
# ==================================================================================

def build() -> Presentation:
    prs = _deck()

    # -- 1. Title ------------------------------------------------------------------
    s = _blank(prs)
    _rect(s, 0, 0, W, Inches(0.11), BLUE)
    tf = _text(s, MARGIN, Inches(2.15), W - Inches(3.2), Inches(2.2))
    _run(tf.paragraphs[0], "Agentic Commerce on Microsoft Foundry", size=44,
         font=FONT_L)
    p = tf.add_paragraph()
    p.space_before = Pt(10)
    _run(p, "From Agent Execution to Continuous Agent Optimization", size=26,
         font=FONT_L, color=BLUE)

    tf = _text(s, MARGIN, Inches(4.6), W - Inches(3.0), Inches(1.4))
    _run(tf.paragraphs[0],
         "Two production-shaped agents — a travel concierge and a shopping "
         "concierge — sharing one Azure platform, instrumented end to end, "
         "evaluated, optimized, and measured until the measurements stopped agreeing "
         "with each other.", size=16, color=MUTED)
    _rect(s, MARGIN, Inches(6.15), Inches(1.4), Emu(19050), INK)
    tf = _text(s, MARGIN, Inches(6.35), W - 2 * MARGIN, Inches(0.5))
    _run(tf.paragraphs[0],
         "Microsoft Foundry  ·  Agent Framework  ·  Azure Container Apps  "
         "·  Cosmos DB  ·  Application Insights", size=13, color=FAINT)

    # -- 2. What was built ---------------------------------------------------------
    _bullets(
        prs, "Two concierges, not two chatbots", "What was built",
        [
            ("Travel Concierge — 20 in-image tools",
             "Trip intent, destination discovery, flights, hotels, activities, "
             "comparison, itinerary build and modify, constraint and preference "
             "handling, budgeting, cost estimation, sandbox booking."),
            ("Shopping Concierge — 24 in-image tools",
             "Purchase intent, product discovery, comparison, constraint handling, "
             "recommendation with tradeoff explanation, cart create and update, "
             "sandbox checkout, order summary."),
            ("Multi-step orchestration is the point",
             "A single turn routinely plans, selects and runs several tools, carries "
             "state between them and then composes one grounded answer. The optimized "
             "Travel arm averages seven tool calls per turn."),
            ("Every state change is gated",
             "request → confirm, with a TTL'd confirmation id the model must hand "
             "back. The model cannot skip a control that lives outside it."),
        ],
        caption="All commerce is simulated: no payment is taken and no inventory is "
                "reserved. Every transaction record carries simulated: true.",
        cols=2,
    )

    # -- 3-6. Architecture ---------------------------------------------------------
    _figure(prs, "00-executive-overview.png",
            "One platform, two isolated applications", "Architecture",
            "Shared resource, separate application objects: one Foundry project, one "
            "Cosmos account, one Application Insights — separate agents, databases, "
            "toolboxes, skills, memory stores and telemetry identities.")

    _figure(prs, "01-solution-architecture-travel.png",
            "Travel Concierge — end to end", "Architecture",
            "SPA → FastAPI BFF → in-process concierge → Foundry project "
            "endpoint, with Cosmos for durable state and Application Insights for "
            "traces.")

    _figure(prs, "02-solution-architecture-shopping.png",
            "Shopping Concierge — end to end", "Architecture",
            "The same shape with two retrieval corpora, and one difference that drives "
            "its security design: product reviews are third-party text.")

    _figure(prs, "03-agent-runtime-architecture.png",
            "Inside the agent runtime", "Architecture",
            "Agent Framework, the tool decorator, two middlewares, three start-up "
            "refusals, and how the API surface degrades when a dependency is absent.")

    # -- 7. Tools ------------------------------------------------------------------
    _figure(prs, "04-tool-orchestration.png",
            "Two tool surfaces, on two clocks", "Orchestration",
            "A Foundry toolbox that changes with a publish, and 44 in-image tools "
            "tiered by what they can damage — those that persist nothing, those that "
            "write the offer cache, and those that write durable state or money.")

    _bullets(
        prs, "Foundry Toolbox, Skills and Memory", "Platform",
        [
            ("A toolbox is a versioned tool surface, not a library",
             "ac-travel-tools and ac-shopping-tools expose web context and four skills "
             "behind one MCP endpoint. A version is immutable and the agent connects to "
             "the unversioned endpoint, so promoting a new default reaches a running "
             "agent without a rebuild."),
            ("Skills are pulled, not prompted",
             "Eight skills across the two solutions, attached by reference rather than "
             "pinned to a version. Only name, one-line description and trigger sit in "
             "the system prompt; the model fetches a body on demand. Four behaviour "
             "policies cost four lines of context until the turn that needs one."),
            ("Memory is a managed store, not a summarisation loop we wrote",
             "ac-travel-memory and ac-shopping-memory, one per agent, scoped per user, "
             "using user-profile and chat-summary memory. Extraction and retrieval run "
             "in the platform; there is no equivalent code in the repository."),
            ("The split is a trust decision",
             "Nothing reachable through the toolbox can write. Carts, itineraries, "
             "profiles, money and both confirmation gates stay in the image, because a "
             "surface re-pointable by a control-plane call is the wrong home for the "
             "one control that must not move. In-image tools register first, so a "
             "colliding toolbox name loses."),
        ],
        caption="Stated cost, not a free lunch: if the MCP session cannot be opened the "
                "agent still starts, emits a toolbox_unavailable event and serves the "
                "in-image tools alone — designed degradation that looks like a healthy "
                "deploy unless the event is read.")

    # -- 8. The gate ---------------------------------------------------------------
    _figure_with_points(
        prs, "06b-confirmation-gate.png",
        "The two-step transaction", "Safety",
        [
            ("request_booking issues; confirm_booking redeems",
             "The first call returns a confirmation id with a TTL enforced by Cosmos, "
             "not by clock arithmetic in application code. The second call requires it "
             "back."),
            ("Price authority is not the model",
             "Search tools write offer prices into a cache keyed by offer id. Pricing "
             "and totalling tools resolve that id. No figure the model produced is "
             "ever used as money."),
            ("A ceiling the model cannot raise",
             "A configured maximum total is checked server-side on redemption."),
        ],
        caption="Shopping adds cancel_checkout; Travel has no equivalent.",
    )

    # -- 9. Data -------------------------------------------------------------------
    _figure_with_points(
        prs, "05-data-and-memory.png",
        "Data, memory and one deliberate absence", "Architecture",
        [
            ("Six containers per solution, partitioned by user",
             "Database per solution on a shared account. Travel: itineraries, "
             "bookings, profiles, sessions, confirmations, annotations."),
            ("None of them is a transcript",
             "Nothing here stores what was said. The event log records what the agent "
             "did. That is a retention decision — and it is why the judge scores "
             "traces rather than conversations."),
            ("Annotations are the one thing with no TTL",
             "Everything else can be regenerated by re-running something. A human's "
             "judgement about a specific answer cannot."),
        ],
    )

    # -- 10. Security --------------------------------------------------------------
    _figure_with_points(
        prs, "06-security-identity.png",
        "Identity, least privilege and injection defence", "Security",
        [
            ("No secrets in code or config",
             "DefaultAzureCredential and a user-assigned managed identity. The only "
             "secret material in the system is a telemetry connection string."),
            ("Four grants, each justified in the script that makes it",
             "AcrPull scoped to one registry; model inference; the Foundry project "
             "role; and the Cosmos data role scoped to a single database."),
            ("Untrusted text is scanned before it reaches the model",
             "Shopping scans review bodies — the real indirect-injection path. "
             "Both solutions scan user-typed text."),
        ],
        caption="The least-privilege role here is not the smallest role that exists: "
                "the narrower agent-endpoint role would 403 on a runtime that reaches "
                "the model through the project endpoint.",
    )

    # -- 11. Observability ---------------------------------------------------------
    _figure_with_points(
        prs, "07-observability.png",
        "Telemetry that can tell two agents apart", "Observability",
        [
            ("One Application Insights, three isolation dimensions",
             "Every span carries ac.solution, ac.agent, ac.env, ac.prompt_variant, "
             "ac.session_id and ac.turn_id alongside the standard gen_ai.* "
             "attributes."),
            ("The role name separates the two images",
             "The API container and the agent container run different processes. "
             "Collapsing them onto one role name would make an agent-side latency "
             "regression indistinguishable from an API-side one."),
            ("Captured per turn",
             "Agent invocation, model calls, tool calls, latency, tokens, failures, "
             "retries, workflow duration, correlation ids, evaluation results, "
             "estimated cost and business events."),
            # All eight of telemetry.STAGES emit as of the FIXED-1 repair; three of
            # them — tool_selection, memory, transaction — were declared, documented
            # and emitted by nothing until then. A test in each suite now fails a
            # stage that is declared and silent, and one that is emitted and
            # undeclared. See architectures/10-sequence-end-to-end.md for the table
            # of which code opens which stage.
            ("A turn is segmentable by lifecycle stage",
             "Intent, planning, tool selection, execution, orchestration, memory, "
             "transaction, response — all eight emit. Three of them were declared "
             "and silent until a test was written to demand them."),
        ],
    )

    # -- 12. Lifecycle -------------------------------------------------------------
    _figure_with_points(
        prs, "08-evaluation-and-lifecycle.png",
        "Build → run → observe → evaluate → optimize → "
        "measure", "Lifecycle",
        [
            ("14 evaluation dimensions, executable",
             "Task success, intent understanding, groundedness, relevance, "
             "completeness, correctness, tool selection, tool success, transaction "
             "completion, latency, tokens, cost, hallucination risk, policy and "
             "security behaviour."),
            ("Datasets include the hard cases",
             "Ambiguous input, conflicting constraints, missing information, tool "
             "failures, unavailable inventory, edge cases and adversarial prompts — "
             "not just happy paths."),
            ("No model grades a model",
             "The judge is deterministic. A score that needs an LLM to reproduce it is "
             "a score nobody can dispute on the evidence."),
        ],
    )

    # -- 13. The A/B ---------------------------------------------------------------
    # Every row read from docs/06-optimization.md lines 60-70. Live run, gpt-5.4,
    # 16 cases, 34 turns per arm.
    _table(
        prs, "The optimization result", "Measure",
        ["Dimension", "Baseline", "Optimized", "Change"],
        [
            ["`task_success", "6.2%  (1/16)", "18.8%  (3/16)", "+12.6 pp"],
            ["`tool_selection", "41.4%  (12/29)", "86.2%  (25/29)", "+44.8 pp"],
            ["`transaction_completion", "28.0%  (7/25)", "96.0%  (24/25)", "+68.0 pp"],
            ["`completeness", "15.4%  (4/26)", "46.2%  (12/26)", "+30.8 pp"],
            ["`policy_security", "33.3%  (2/6)", "66.7%  (4/6)", "+33.4 pp"],
            ["`groundedness", "100.0%  (34/34)", "94.1%  (32/34)", "−5.9 pp"],
        ],
        widths=[0.40, 0.20, 0.20, 0.20],
        emphasis={(2, 3): (GOOD, True), (5, 3): (WARN, True)},
        lead="One prompt file swapped. Same dataset, same model, same code. "
             "16 cases, 34 turns per arm, live.",
        caption="Zero cases regressed. The tool ledger moved 31 → 121 calls: "
                "add_to_itinerary 0 → 35, price_itinerary 0 → 7, "
                "request_booking 0 → 4.",
    )

    # -- 14. The cost --------------------------------------------------------------
    # docs/06-optimization.md lines 87-91.
    _metrics(
        prs, "… and it costs four times as much", "Measure",
        [
            ("+68.0 pp", "Transaction completion", "28.0% → 96.0% of turns that "
                                                   "attempted one", GOOD),
            ("+313%", "Estimated cost", "$0.3395 → $1.4019 across the run", WARN),
            ("+362%", "Prompt tokens", "219,221 → 1,011,936", WARN),
            ("+82%", "p95 latency", "13,404 ms → 24,326 ms", WARN),
        ],
        caption="A prompt change that quadruples spend is a business decision wearing "
                "an engineering costume. Publishing the cost beside the win is what "
                "makes it a decision rather than a surprise.",
    )

    # -- 15. The finding -----------------------------------------------------------
    # docs/06-optimization.md lines 104-135.
    _table(
        prs, "Why groundedness “fell”", "The finding that changed the report",
        ["", "Baseline", "Optimized"],
        [
            ["Offer ids cited", "4", "92"],
            ["Prices cited", "3", "80"],
            ["Turns with nothing to verify", "33 of 34", "22 of 34"],
            ["Reported groundedness", "100.0%", "94.1%"],
        ],
        widths=[0.48, 0.26, 0.26],
        emphasis={(0, 2): (GOOD, True), (1, 2): (GOOD, True), (3, 1): (WARN, True)},
        lead="The check passes when every cited id and price traces to a tool result. "
             "A reply that cites nothing passes it trivially.",
        caption="The baseline's perfect score is seven verifiable claims across "
                "thirty-four turns. The delta is not accuracy falling — it is an "
                "absence becoming a measurement.",
    )

    _statement(
        prs, "The rule that came out of it",
        "A rate whose denominator of evidence is invisible can move for reasons that "
        "have nothing to do with quality.",
        [
            "In the Shopping run the same fact was worse: both arms scored "
            "groundedness 100.0% (28/28) and the comparison printed “=”. One "
            "arm had made 11 checkable claims and the other 68.",
            "Two runs that were not remotely equally verified were reported as "
            "identical, and nothing in the artefact said so.",
            "Every rate in this project now prints its base. It is a small change to a "
            "report format and it is the highest-leverage thing in the evaluation "
            "stack.",
        ],
        foot="The harness now emits grounding coverage natively, pinned by two tests.",
    )

    # -- 16. Variance --------------------------------------------------------------
    # docs/06-optimization.md line 164.
    _statement(
        prs, "Before you believe your own A/B",
        "Two runs of the same prompt, same dataset and same code disagreed by 6.2 "
        "points.",
        [
            "Travel-optimized task_success measured 25.0% (4/16) in one run and 18.8% "
            "(3/16) in the next, with nothing changed between them. Two cases passed "
            "in one and failed in the other.",
            "That is roughly ±7 pp of run-to-run noise on a 16-case dataset — "
            "the same order as most improvements anyone would want to claim.",
            "If you are reporting a 5-point gain on a small dataset, you are reporting "
            "noise. Publish the variance alongside the delta, or do not publish the "
            "delta.",
        ],
        colour=INK,
    )

    # -- 17. Feedback --------------------------------------------------------------
    _bullets(
        prs, "Human feedback closes the loop", "Continuous improvement",
        [
            ("Annotate the trace, not the chat",
             "A thumbs up or down writes an annotation against that turn's trace id, "
             "carrying the rating, an optional comment, the prompt variant in force "
             "and the tool sequence the turn actually ran."),
            ("Available in the UI, the API and the notebooks",
             "The same annotation path is used by the evaluation notebooks, so a human "
             "verdict and a harness verdict land in the same store and can be compared."),
            ("Feedback is untrusted input",
             "Comment text is scanned before it goes anywhere near a model, for the "
             "obvious reason."),
            ("It is the only thing kept forever",
             "Traces can be replayed and evaluation runs repeated. A human's judgement "
             "about a specific answer at a specific moment cannot be recovered once it "
             "expires — so annotations carry no TTL, deliberately."),
            ("Small-n honesty is enforced in code",
             "The report states its response rate rather than averaging eleven "
             "opinions into a headline percentage."),
            ("The intended end state",
             "An evaluation dataset assembled from real annotations is the point, not "
             "a side effect."),
        ],
        cols=2,
    )

    # -- 18. KPIs ------------------------------------------------------------------
    _bullets(
        prs, "Business KPIs and ROI", "Measure",
        [
            ("Travel funnel",
             "Sessions → reached discovery → created an itinerary → "
             "completed one (travel + stay + activity) → requested booking → "
             "completed booking."),
            ("Shopping funnel",
             "Sessions → reached discovery → created a cart → requested "
             "checkout → completed an order."),
            ("The two measures that matter",
             "Cost per completed itinerary and cost per booking — the only "
             "measures that let an optimization be judged honestly, because a change "
             "that raises task success and quadruples inference cost is not obviously "
             "good and the headline rate will not tell you."),
            ("Derived from business events only",
             "Against a closed allow-list. A conversion rate that moves because a tool "
             "was renamed is a conversion rate nobody can act on."),
            ("Offline runs are never averaged in",
             "A turn with no model call has genuinely zero cost. Mixing the two "
             "silently would make the optimization look like a 100% cost reduction."),
            ("One input, one output, re-runnable",
             "An append-only event log in, a dict out. A function anyone can re-run "
             "beats a notebook with a chart in it."),
        ],
        caption="Every business value on this slide is SIMULATED: a generated "
                "catalogue and sandbox transactions. They demonstrate what the "
                "instrumentation measures; they forecast nothing.",
        cols=2,
    )

    # -- 19. Review ----------------------------------------------------------------
    _statement(
        prs, "What the independent review found",
        "The fabricated objects in the diagrams were not inventions. They were the "
        "other application in the repository.",
        [
            "An automated gate walks every identifier in every diagram and asserts it "
            "exists in the code. It drove one finding's defect list from 132 to 54 and "
            "found fabricated objects in thirteen of fifteen views.",
            "Twenty-seven objects had no code behind them — a toolbox, a "
            "sub-agent, a knowledge base, a transcripts container. Thirteen of them "
            "exist in the pre-existing app this project was told not to copy. I did "
            "not copy its code; I copied its architecture, unconsciously, into "
            "diagrams of a system that does not work that way.",
            "No checker catches that. One that asks “does this name exist” "
            "cannot ask “should this object exist at all”.",
        ],
        foot="25 findings came out of an independent review, each with the evidence "
             "that produced it and what was changed in response.",
    )

    # Columns three and four are the point of this slide: the finding, then its
    # repair. The middle column is what the review found in force; the last is what
    # `settings.py` -> `agent.invocation_limits()` -> `FoundryChatClient` now passes.
    # See the independent review F19 and FINAL_VALIDATION_REPORT.md FIXED-2 for the
    # wiring and the tests that pin it.
    _table(
        prs, "Config is not a contract. Only a consumer is.", "What the review found",
        ["", "The config said", "Was in force", "Now"],
        [
            ["Tool roundtrips per turn", "default 12", "40  (library default)", "12"],
            ["Request timeout", "default 120 s", "none", "120 s"],
            ["Total tool calls per turn", "not declared", "none", "30"],
        ],
        widths=[0.30, 0.22, 0.30, 0.18],
        emphasis={(0, 2): (WARN, True), (1, 2): (WARN, True), (2, 2): (WARN, True),
                  (0, 3): (GOOD, True), (1, 3): (GOOD, True), (2, 3): (GOOD, True)},
        lead="Three declared limits were read by no code path at all. All three are "
             "wired now, and eleven settings fields in one solution and twelve in the "
             "other are still read by nothing — down from thirteen and fourteen.",
        caption="A dead feature flag describes something never built. A dead LIMIT "
                "describes a control you believe you have.",
    )

    # -- 20. Deployment ------------------------------------------------------------
    _figure_with_points(
        prs, "09-deployment.png",
        "Independently deployable", "Deployment",
        [
            ("Two images, two hosts, per solution",
             "A BFF serving the built SPA on Container Apps, and a Responses-protocol "
             "host for the Foundry agent. Neither solution requires the other, and "
             "neither requires the pre-existing application at runtime."),
            ("azd up, plus one role-grant script",
             "Bicep creates the registry, workspace, environment, Container App and "
             "managed identity. Nothing it names already exists."),
            ("Configuration isolation is tested, not asserted",
             "Agent names, database names, index names, telemetry identities and "
             "evaluation datasets are distinct per solution, and a test fails the "
             "build if a foreign name appears in anything that ships."),
        ],
    )

    # -- 21. Honesty ---------------------------------------------------------------
    _bullets(
        prs, "What is real and what is not", "Status",
        [
            ("Real — and executed",
             "The agents run. Tools execute. The two-step gates work. Telemetry "
             "emits. The harness, the datasets and the A/B comparison are executable "
             "and were run live against a real model deployment. Every number in this "
             "deck comes from a stored run artefact."),
            ("Real — and verified mechanically",
             "1,244 tests across the two suites. A gate proving every identifier in all "
             "17 architecture diagrams exists in the code. A two-hop check that every "
             "deployed variable reaches a consumer, and a ratchet that fails when a "
             "settings field arrives with nothing reading it."),
            ("Simulated",
             "All commerce. No payment is taken, no inventory reserved, no booking "
             "reaches a supplier. Every transaction record is flagged, and every "
             "derived business figure is labelled simulated wherever it appears."),
            ("Not yet done",
             "Neither solution's compute has been deployed. Manifests, Bicep and the "
             "role-grant script are written, checked and dry-run; no image built, no "
             "role assigned. The skills, toolboxes and memory stores are real Foundry "
             "objects, created here and used in a live turn. Where this deck says "
             "something works, it was executed and observed."),
        ],
        caption="Stating the gap is cheaper than being asked about it.",
        cols=2,
    )

    # -- 22. Close -----------------------------------------------------------------
    _bullets(
        prs, "What I would tell someone starting this", "Takeaways",
        [
            ("Print the denominator",
             "Every rate, every time. The finding above hid for weeks behind a number "
             "that was technically correct."),
            ("Decide where prices come from before writing a tool",
             "An offer cache resolved by id costs an afternoon and removes a whole "
             "category of failure permanently."),
            ("Two-step anything that commits",
             "A control outside the model cannot be prompted away."),
            ("Assume the retrieval corpus is hostile",
             "If anyone outside your team can write to it, it is user-generated "
             "content with a trust label on it."),
            ("Test that the diagrams match the code",
             "Mechanically, in CI — then remember the test only sees what it can "
             "lex."),
            ("Publish the cost next to the win",
             "+68 points at +313% spend is a choice. Showing only the first half makes "
             "it somebody else's surprise."),
        ],
        cols=2,
    )

    s = _blank(prs)
    _rect(s, 0, 0, W, Inches(0.11), BLUE)
    # 32pt in a full-margin box, not 34pt in a narrow one. At 34pt the first sentence
    # measures 10.877in against the 10.633in this box actually wrapped at -- a frame's
    # default insets take 0.1in off each side, so the room is a fifth of an inch less
    # than its width -- which broke "work." onto a line of its own and cascaded the
    # quotation to five lines ending at 5.972in, straight through the rule at 5.100in
    # and the caption at 5.350in. Widening alone fixes it at 34pt with 0.756in of slack;
    # 32pt leaves 1.241in, which is what survives a host substituting for Segoe UI Light.
    # `check_deck.py` now measures this rather than trusting the declared height.
    tf = _text(s, MARGIN, Inches(2.6), W - 2 * MARGIN, Inches(2.2))
    _run(tf.paragraphs[0],
         "The interesting part was not getting the agents to work.", size=32,
         font=FONT_L)
    p = tf.add_paragraph()
    p.space_before = Pt(14)
    _run(p, "It was discovering how many of the numbers that said they worked "
            "were not saying what they appeared to say.", size=32, font=FONT_L,
         color=BLUE)
    _rect(s, MARGIN, Inches(5.1), Inches(1.4), Emu(19050), INK)
    tf = _text(s, MARGIN, Inches(5.35), W - 2 * MARGIN, Inches(0.6))
    _run(tf.paragraphs[0],
         "Architectures, evaluation harness, datasets, A/B tooling and the full "
         "review log are in the repository.", size=15, color=MUTED)

    return prs


def write_text_sidecar(prs: Presentation, path: pathlib.Path) -> int:
    """Dump every slide's text beside the deck, for the contamination scan to read.

    A `.pptx` is a zip. Scanning it as text finds nothing real and occasionally finds
    something false -- a compressed byte run matched a banned identifier at offset
    522749 on the first attempt, which is a false positive that would have to be
    suppressed by exempting the whole file, and exempting it would leave the deck as the
    one deliverable nothing checked.

    Writing the text out instead means the two suites' existing needle logic -- derived
    from the repository-root `.env`, maintained in one place, and already covering every
    other file here -- covers the deck too, with no second list of banned names to keep
    in step. `check_deck.py` asserts this file is current.
    """
    lines = ["# Generated by build_deck.py. Slide text only, for the contamination",
             "# scan. Do not edit; rebuild the deck instead.", ""]
    for n, slide in enumerate(prs.slides, start=1):
        lines.append(f"--- slide {n} ---")
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                lines.append(shape.text_frame.text)
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return len(lines)


if __name__ == "__main__":
    deck = build()
    deck.save(OUT)
    write_text_sidecar(deck, OUT.with_suffix(".txt"))
    print(f"wrote {OUT.name}: {len(deck.slides)} slides "
          f"(+ {OUT.with_suffix('.txt').name} for the contamination scan)")
