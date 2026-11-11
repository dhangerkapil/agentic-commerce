"""Builds the executive route: a short copy of the main deck, renumbered, with its own text sidecar.

Usage:  python make_exec.py <main.pptx> <out.pptx> [executive|payments]
Slides are chosen by title, so the route survives renumbering of the main deck. The speaker notes come with each
slide; the sidecar (<exec>.txt) is cut from the main deck's sidecar, which build.js writes with --sidecar.
"""

import re
import sys
from pathlib import Path

from pptx import Presentation
from pptx.util import Emu

# In this order. The first entry is the title slide, which has no title text box of its own.
ROUTES = {"executive": [
    "@title",
    "Your next customer may arrive through an AI agent",
    "Two concierges that plan, compare and buy",
    "Approve once, and Visa",
    "Consent the server enforces, not the prompt",
    "Try to trick it, or approve twice: no extra order",
    "Built on Microsoft Foundry and Azure",
    "Buy, build or combine: where this reference fits",
    "What is real today, and what a pilot adds",
    "A pilot you can measure",
    "Let agents shop.",
    "Sources: market, partners and standards",
    "Sources: Microsoft and the solution",
], "payments": [
    "@title",
    "Every agent purchase raises the same four questions",
    "Consent the server enforces, not the prompt",
    "Approve once, and Visa",
    "Every order carries its own evidence",
    "Try to trick it, or approve twice: no extra order",
    "One payment attempt, with explicit recovery",
    "Built on Microsoft Foundry and Azure",
    "What is real today, and what a pilot adds",
    "A pilot you can measure",
    "Let agents shop.",
    "Payments and fraud: straight answers",
    "Sources: market, partners and standards",
    "Sources: Microsoft and the solution",
]}

# A footer such as "(appendix G)" or "(appendix G and H)" points at this route's own appendix, which keeps no letters.
APPENDIX_FOOTER = re.compile(r"\(appendix [A-Z](?: and [A-Z])?\)")
# A speaker note that sends the presenter to an appendix means the main deck's; a route may not carry that slide.
APPENDIX_NOTE = re.compile(r"\bappendix ([A-Z])\b")


def texts(slide):
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text.strip():
            yield shape


def appendix_slides(prs):
    """The main deck's slide number for each lettered appendix, read from its eyebrow."""
    found = {}
    for i, slide in enumerate(prs.slides, 1):
        for shape in texts(slide):
            m = re.fullmatch(r"(?i)appendix ([a-z])", shape.text_frame.text.strip())
            if m:
                found[m.group(1).upper()] = i
    return found


def to_main_deck(notes, where):
    return APPENDIX_NOTE.sub(lambda m: f"appendix {m.group(1)} of the main deck (slide {where[m.group(1)]})", notes)


def find(prs, title):
    if title == "@title":
        return 0
    for i, slide in enumerate(prs.slides):
        if any(s.text_frame.text.replace("\u00a0", " ").strip().startswith(title) for s in texts(slide)):
            return i
    raise SystemExit(f"no slide titled {title!r} in the main deck")


def main() -> None:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    route = sys.argv[3] if len(sys.argv) > 3 else "executive"
    prs = Presentation(str(src))
    where = appendix_slides(prs)
    picks = [find(prs, t) for t in ROUTES[route]]
    if len(set(picks)) != len(picks):
        raise SystemExit(f"two route entries matched the same slide: {picks}")

    # Reorder the slide list to the route, then drop the slides that aren't on it (and their parts).
    ids = prs.slides._sldIdLst
    entries = list(ids)
    for e in entries:
        ids.remove(e)
    for i in picks:
        ids.append(entries[i])
    for i, e in enumerate(entries):
        if i not in picks:
            prs.part.drop_rel(e.rId)

    width, height = prs.slide_width, prs.slide_height
    for new, (slide, old) in enumerate(zip(prs.slides, picks), 1):
        for shape in texts(slide):
            tf = shape.text_frame
            # The page number: a bare number in the bottom-right corner.
            if tf.text.strip() == str(old + 1) and shape.left > width * 0.8 and shape.top > height * 0.88:
                tf.paragraphs[0].runs[0].text = str(new)
                for extra in tf.paragraphs[0].runs[1:]:
                    extra.text = ""
                continue
            for p in tf.paragraphs:
                for r in p.runs:
                    if re.fullmatch(r"(?i)appendix [a-z]", r.text):
                        r.text = r.text[:8]
                    r.text = APPENDIX_FOOTER.sub("(appendix)", r.text)
        if slide.has_notes_slide:
            for p in slide.notes_slide.notes_text_frame.paragraphs:
                for r in p.runs:
                    if APPENDIX_NOTE.search(r.text):
                        r.text = to_main_deck(r.text, where)
    prs.save(str(dst))

    # The sidecar: the main deck's readable text for each kept slide, renumbered, with the same two rewrites.
    side = src.with_suffix(".txt").read_text(encoding="utf-8")
    head, *blocks = re.split(r"^--- Slide (\d+)\n", side, flags=re.M)
    by_num = {int(blocks[i]): blocks[i + 1] for i in range(0, len(blocks), 2)}
    out = [f"Trusted agentic commerce on Microsoft Foundry, {route} route ({len(picks)} slides): the deck's text and "
           f"speaker notes, slide by slide.\nCut by docs/showcase/deck/src/make_exec.py from the main deck's sidecar. "
           f"This is the readable copy that the repository's scans read.\n"]
    for new, old in enumerate(picks, 1):
        body, sep, notes = by_num[old + 1].partition("\nNotes:\n")
        out.append(f"--- Slide {new}\n{APPENDIX_FOOTER.sub('(appendix)', body)}{sep}{to_main_deck(notes, where)}")
    dst.with_suffix(".txt").write_text("\n".join(out), encoding="utf-8")
    print(f"wrote {dst} ({len(picks)} slides: main deck {', '.join(str(p + 1) for p in picks)}) and its sidecar")


if __name__ == "__main__":
    main()
