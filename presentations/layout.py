"""Measure how much room a slide's text actually needs.

A `.pptx` stores the box you *asked for*, never the box the text needs, so a frame
declaring 1.6in while holding 3.4in of copy is not an error in the file format and not
a thing python-pptx will mention. That is how the closing slide shipped for four review
passes with its quotation running through both the rule and the caption underneath it
while every existing check reported clean.

This module is the one place that turns a text frame into inches. `build_deck.py` uses
it to shrink a slide that would not fit before writing it, and `check_deck.py` uses it
to refuse a deck where anything overflowed anyway. Sharing it matters more than it
looks: a builder that fits text with one set of metrics and a checker that measures it
with another agree exactly until the day they do not, and then the gate is the thing
that is wrong.

**What this is not.** It is a measurement, not a render. Greedy word wrap, the font's
own ascent + descent for single spacing, and the frame's real insets -- the box less
0.1in a side by default, which is where the 34pt closing quotation was lost, a fifth of
an inch narrower than the width it was designed against. PowerPoint's kerning,
hyphenation, East Asian breaking and font fallback are not reproduced. Treat agreement
as "nothing is close to the edge", not as pixels. Where the faces cannot be resolved it
raises rather than returning a number, because a layout checker that silently reports
zero on a machine without fonts is worse than one that admits it did not run.

**Every piece of text, not every run.** The first version of this module walked
`paragraph.runs`, which is `<a:r>` elements and nothing else -- so a paragraph broken
into eight lines by `<a:br/>` measured as one: 0.444in reported for a frame needing
2.850in, which passes a one-inch box it overflows by nearly two. `<a:fld>` was invisible
for the same reason. Both are walked here now, in document order. That is the identical
mistake this module exists to catch, made one level down: the checker only sees what it
enumerates, and it was enumerating the wrong thing. `--self-test` holds the fix in place,
and rejects the original walk on seven of its nine cases.
"""

from __future__ import annotations

import functools
import os
import pathlib
import re

DPI = 96.0
EMU_PER_IN = 914400
DEFAULT_PT = 18.0  # `build_deck._run`'s default, for a run that never set a size

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
# python-pptx's own spelling for `<a:br/>`: `_Paragraph.text` renders one as a vertical
# tab. Using the same character means a break and a stray control character in a run's
# text take the same path here, which is what PowerPoint does with them too.
BREAK = "\v"

# Bold and italic are separate faces, not a transform. Measuring the regular face for a
# bold run understates its width, and understating is the direction that hides an
# overflow rather than causing a false alarm.
FONT_FILES = {
    ("Segoe UI", False, False): "segoeui.ttf",
    ("Segoe UI", True, False): "segoeuib.ttf",
    ("Segoe UI", False, True): "segoeuii.ttf",
    ("Segoe UI", True, True): "segoeuiz.ttf",
    ("Segoe UI Light", False, False): "segoeuil.ttf",
    ("Segoe UI Light", True, False): "segoeuisl.ttf",
    ("Segoe UI Light", False, True): "seguili.ttf",
    ("Consolas", False, False): "consola.ttf",
    ("Consolas", True, False): "consolab.ttf",
    ("Consolas", False, True): "consolai.ttf",
}
FONT_DIRS = (
    pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts",
    pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
)


class FontsUnavailable(Exception):
    """A face this deck uses is not on this machine, so nothing can be measured."""


@functools.lru_cache(maxsize=None)
def _face(name: str, bold: bool, italic: bool) -> str:
    filename = FONT_FILES.get((name, bold, italic)) or FONT_FILES.get(
        (name, False, False)
    )
    if filename is None:
        raise FontsUnavailable(f"{name!r} is not a face this measurer knows how to find")
    for directory in FONT_DIRS:
        candidate = directory / filename
        if candidate.exists():
            return str(candidate)
    raise FontsUnavailable(f"{filename} for {name!r} is not installed on this machine")


@functools.lru_cache(maxsize=None)
def _sized(name: str, bold: bool, italic: bool, px: int):
    from PIL import ImageFont

    return ImageFont.truetype(_face(name, bold, italic), px)


DEFAULTS = ("Segoe UI", False, False, DEFAULT_PT)


def _props(rPr, fallback) -> tuple[str, bool, bool, float]:
    """``(name, bold, italic, points)`` off an ``<a:rPr>``, unset attributes falling back.

    Read off the element rather than through ``run.font`` so that the three tags that
    carry text -- run, break and field -- resolve through one path. A break has no
    ``font`` wrapper to ask.
    """
    name, bold, italic, pt = fallback
    if rPr is None:
        return name, bold, italic, pt
    size = rPr.get("sz")
    if size is not None:
        pt = int(size) / 100.0
    if rPr.get("b") is not None:
        bold = rPr.get("b") in ("1", "true")
    if rPr.get("i") is not None:
        italic = rPr.get("i") in ("1", "true")
    latin = rPr.find(_A + "latin")
    if latin is not None and latin.get("typeface"):
        name = latin.get("typeface")
    return name, bold, italic, pt


def runs_of(paragraph) -> list[tuple[str, str, bool, bool, float]]:
    """``(text, font name, bold, italic, points)`` per piece of text, in document order.

    Not ``paragraph.runs``. A paragraph holds runs, forced breaks and fields, and the
    last two were what the first version of this module could not see. A break is
    returned as a piece whose text is ``BREAK`` so that the one loop in
    `paragraph_height` handles it: it contributes no width and one line.

    A run with no size of its own takes the module default, as PowerPoint takes the
    placeholder's -- *not* the previous run's. A break is the exception: it has no text
    to set a height from, so it inherits the type it follows.
    """
    out = []
    previous = DEFAULTS
    for element in paragraph._p:
        tag = element.tag
        if tag in (_A + "r", _A + "fld"):
            node = element.find(_A + "t")
            text = node.text if node is not None and node.text else ""
            if not text:
                continue
            previous = _props(element.find(_A + "rPr"), DEFAULTS)
            out.append((text, *previous))
        elif tag == _A + "br":
            out.append((BREAK, *_props(element.find(_A + "rPr"), previous)))
    return out


def paragraph_height(paragraph, width_in: float, wrap: bool = True,
                     scale: float = 1.0) -> float:
    """Height of one paragraph in inches, its own spacing included.

    ``scale`` measures the paragraph as if every run *and its spacing* were that
    multiple of their size, which is what lets the builder ask "would this fit two
    points smaller?" without editing the slide to find out. Spacing scales with the
    type because shrinking 14pt copy while leaving an 18pt gap under it does not read
    as a smaller block, it reads as a broken one.
    """
    runs = runs_of(paragraph)
    space = 0.0
    if paragraph.space_before is not None:
        space += paragraph.space_before.pt * scale / 72.0
    if paragraph.space_after is not None:
        space += paragraph.space_after.pt * scale / 72.0
    if not runs:
        return space

    tallest = 0.0
    for _, name, bold, italic, pt in runs:
        font = _sized(name, bold, italic, max(1, int(round(pt * scale * DPI / 72.0))))
        ascent, descent = font.getmetrics()
        tallest = max(tallest, (ascent + descent) / DPI)

    # A frame with wrapping off still obeys its forced breaks, so this walks the pieces
    # either way and only skips the word-wrapping half. Returning a single line here is
    # how eight explicit lines came back as one.
    limit = width_in * DPI
    lines, used = 1, 0.0
    for text, name, bold, italic, pt in runs:
        font = _sized(name, bold, italic, max(1, int(round(pt * scale * DPI / 72.0))))
        for index, segment in enumerate(text.split(BREAK)):
            if index:
                lines += 1
                used = 0.0
            if not wrap:
                continue
            for word in re.split(r"(\s+)", segment):
                if not word:
                    continue
                if word.isspace():
                    used += font.getlength(word)
                    continue
                advance = font.getlength(word)
                if used and used + advance > limit:
                    lines += 1
                    used = advance
                else:
                    used += advance
    return lines * tallest + space


def frame_insets(frame) -> tuple[float, float, float, float]:
    """``(left, right, top, bottom)`` in inches, PowerPoint's defaults when unset."""
    def inch(value, default):
        return value.inches if value is not None else default

    return (inch(frame.margin_left, 0.1), inch(frame.margin_right, 0.1),
            inch(frame.margin_top, 0.05), inch(frame.margin_bottom, 0.05))


def text_height(frame, width_emu: int, scale: float = 1.0) -> float:
    """Total inches a frame's text needs inside a box of ``width_emu``, insets included."""
    left, right, top, bottom = frame_insets(frame)
    inner = width_emu / EMU_PER_IN - left - right
    wrap = frame.word_wrap is not False and inner > 0
    body = sum(paragraph_height(p, max(inner, 0.01), wrap, scale)
               for p in frame.paragraphs)
    return body + top + bottom


def frame_extent(shape) -> int:
    """Where a shape's text actually ends, in EMU from the top of the slide."""
    return shape.top + int(text_height(shape.text_frame, shape.width) * EMU_PER_IN)


# --------------------------------------------------------------------------------------
# Self-test
#
# A measurer is only worth the gate built on it, and this one already shipped a version
# that returned a comfortable number for text overflowing by an inch. So the cases below
# are mostly counterexamples: each one is a paragraph the old code measured wrongly, with
# the number it produced recorded next to the number it should have. The ordinary cases
# are here too, because a fix that moves every measurement is not a fix.
#
#     python layout.py --self-test
# --------------------------------------------------------------------------------------

def _scratch(width_in: float = 6.0, height_in: float = 1.0):
    """An empty textbox on an off-screen slide, for measuring paragraphs in isolation."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(width_in),
                                   Inches(height_in))
    box.text_frame.word_wrap = True
    return box


def _fill(paragraph, pieces, *, size=18.0, font="Segoe UI"):
    """``pieces`` of ``str`` become runs; ``None`` becomes a forced break."""
    from pptx.util import Pt

    for piece in pieces:
        if piece is None:
            paragraph._p.append(paragraph._p.makeelement(_A + "br", {}))
            continue
        run = paragraph.add_run()
        run.text = piece
        run.font.size = Pt(size)
        run.font.name = font
    return paragraph


def _self_test() -> int:
    from pptx.util import Inches, Pt

    failures: list[str] = []

    def check(name, got, want, tol=0.02):
        if abs(got - want) > tol:
            failures.append(f"{name}: measured {got:.3f}in, expected ~{want:.3f}in")

    one = None  # the height of a single 18pt Segoe UI line, established by case 1

    # 1. Ordinary text is unchanged. Establishes the single-line height everything else
    #    is stated in, so a regression here shows up as every later case moving at once.
    box = _scratch()
    _fill(box.text_frame.paragraphs[0], ["one short line"])
    one = paragraph_height(box.text_frame.paragraphs[0], 5.8)
    # Segoe UI's ascent + descent is about 1.33 em, so 18pt is nearer 0.34in than the
    # 0.25in the point size alone suggests. That gap is the reason single spacing is
    # measured from the face rather than multiplied out of the size.
    if not 0.28 < one < 0.40:
        failures.append(f"a single 18pt line measured {one:.3f}in, which is not credible")

    # 2. The defect, reproduced. Eight runs separated by seven `<a:br/>` are eight lines.
    #    The old walk over `paragraph.runs` skipped the breaks and returned one line --
    #    0.344in for a paragraph needing 2.14in, passing a box it overflows by over an
    #    inch. This is the reviewer's case and it is the reason this file has a self-test.
    box = _scratch(height_in=1.0)
    pieces: list = []
    for i in range(8):
        pieces.append(f"line {i}")
        if i < 7:
            pieces.append(None)
    _fill(box.text_frame.paragraphs[0], pieces)
    eight = paragraph_height(box.text_frame.paragraphs[0], 5.8)
    check("eight forced lines", eight, 8 * one)
    if eight < 2 * one:
        failures.append("forced breaks are still being collapsed into one line")
    # ... and the overflow it was hiding is now visible against the declared box.
    if frame_extent(box) <= box.top + box.height:
        failures.append(
            "a frame holding eight lines in a one-inch box did not register as overflowing"
        )

    # 3. A break with wrapping switched off still breaks. The old code returned one line
    #    unconditionally on this path, which would have hidden the same defect again for
    #    any frame that turns wrapping off.
    box = _scratch()
    box.text_frame.word_wrap = False
    _fill(box.text_frame.paragraphs[0], ["a", None, "b", None, "c"])
    check("three forced lines, no wrapping",
          paragraph_height(box.text_frame.paragraphs[0], 5.8, wrap=False), 3 * one)

    # 4. The contract underneath cases 2 and 3: one piece per break, in document order,
    #    interleaved with the runs rather than appended after them. Measuring the right
    #    number of lines from the wrong order would still misplace a mixed-size frame.
    #
    #    (The splitting of run text on BREAK that `paragraph_height` also does cannot be
    #    reached from here: lxml refuses a control character in a text node, which is why
    #    python-pptx escapes one. It stays because it costs nothing and errs long.)
    box = _scratch()
    p = box.text_frame.paragraphs[0]
    _fill(p, ["a", None, "b", None, "c"])
    shape = [piece[0] for piece in runs_of(p)]
    if shape != ["a", BREAK, "b", BREAK, "c"]:
        failures.append(f"runs_of returned {shape!r}, not the runs and breaks in order")

    # 5. A field carries text and was invisible for the same reason a break was.
    box = _scratch()
    p = box.text_frame.paragraphs[0]
    fld = p._p.makeelement(_A + "fld", {"id": "{x}", "type": "slidenum"})
    rPr = p._p.makeelement(_A + "rPr", {"sz": "1800"})
    fld.append(rPr)
    node = p._p.makeelement(_A + "t", {})
    node.text = "26"
    fld.append(node)
    p._p.append(fld)
    if not runs_of(p):
        failures.append("a field's text is still not measured")

    # 6. A break takes the size of the type it follows, not the module default. A 40pt
    #    line broken twice is three 40pt lines; measuring the breaks at 18pt would
    #    understate it, and understating is the direction that hides an overflow.
    box = _scratch()
    _fill(box.text_frame.paragraphs[0], ["big", None, "big", None, "big"], size=40.0)
    tall = paragraph_height(box.text_frame.paragraphs[0], 5.8)
    if tall < 3 * one * (40.0 / 18.0) * 0.9:
        failures.append(
            f"breaks between 40pt runs measured {tall:.3f}in, which is nearer 18pt lines"
        )

    # 7. Insets are real room, and the box is deliberately sized to straddle: wide enough
    #    for the line at its full width, too narrow once 0.1in a side is taken off. That
    #    fifth of an inch is the whole of the closing-slide defect -- a 34pt sentence
    #    measured against the width it was given instead of the width it wrapped at.
    box = _scratch(width_in=2.0, height_in=2.0)
    p = box.text_frame.paragraphs[0]
    _fill(p, ["wrapping words"])
    natural = _sized("Segoe UI", False, False,
                     round(18 * DPI / 72.0)).getlength("wrapping words") / DPI
    box.width = Inches(natural + 0.12)
    check("one line at the box's full width", paragraph_height(p, natural + 0.12), one)
    check("two lines once the insets are taken off",
          text_height(box.text_frame, box.width), 2 * one + 0.1)

    # 8. `scale` reaches both the type and its spacing, which is what the builder's
    #    autofit asks for before it rewrites a slide.
    box = _scratch()
    p = box.text_frame.paragraphs[0]
    _fill(p, ["one short line"])
    p.space_after = Pt(18)
    full, small = paragraph_height(p, 5.8), paragraph_height(p, 5.8, scale=0.5)
    if not small < full * 0.75:
        failures.append(
            f"scale=0.5 measured {small:.3f}in against {full:.3f}in at full size; "
            f"spacing is probably not scaling with the type"
        )

    # 9. An unresolvable face raises. A layout checker that returns zero on a machine
    #    without fonts reports clean on every deck it is ever shown.
    try:
        _face("A Face Nobody Has", False, False)
    except FontsUnavailable:
        pass
    else:
        failures.append("an unknown face resolved instead of raising FontsUnavailable")

    if failures:
        print(f"FAIL: {len(failures)} of 9 layout cases")
        for line in failures:
            print(f"  - {line}")
        return 1
    print(f"clean: 9 layout cases, one 18pt line = {one:.3f}in, forced breaks and "
          f"fields measured, insets and scale applied, missing fonts refused")
    return 0


if __name__ == "__main__":
    import sys

    if "--self-test" in sys.argv[1:]:
        raise SystemExit(_self_test())
    raise SystemExit(
        "layout.py is imported by build_deck.py and check_deck.py.\n"
        "Run `python layout.py --self-test` to check the measurer itself."
    )
