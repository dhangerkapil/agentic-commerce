"""Validate the built deck against the rules the rest of this project is held to.

Five things are checked, and each exists because the corresponding mistake was actually
made somewhere in this repository:

1. **No tenant identifier reaches a slide.** The needles are *derived from the
   repository-root `.env` at run time*, never written down here. The first version of
   this file listed them literally -- and the contamination suite caught it within
   minutes, because a file that spells out the names it exists to ban is the leak it was
   written to prevent. That is F19's lesson from the other end: the artefact asserting a
   property was the one violating it.

2. **The text sidecar is current** -- by content *and* by timestamp. `build_deck.py`
   writes every slide's text to `.txt` beside the `.pptx`, because a `.pptx` is a zip and
   scanning it as text finds byte-offset false positives rather than real leaks. The
   sidecar is what the two test suites read, so if it drifts from the deck the suites are
   checking a deck that no longer exists. The timestamp half was added after this file
   reported clean on a deck both suites rejected: re-exporting the PDF had opened the
   `.pptx` through PowerPoint COM, which bumps its mtime without changing a word, so every
   text block still matched.

3. **Every embedded picture is byte-identical to the export it came from.** A deck is a
   copy, and a copy goes stale silently -- the slide keeps showing a diagram that the
   `.drawio` source no longer produces, and nothing anywhere says so. This is the deck
   version of F21: evidence that looks current because nobody re-derived it.

4. **The deck is newer than both its generators and newer than every export it embeds.**
   If `build_deck.py`, `layout.py` or a diagram changed after the `.pptx` was written,
   the `.pptx` is a claim about a state that no longer exists.

5. **No text frame overflows its own box into something placed below it, or off the
   slide.** The closing slide shipped for four review passes with its quotation running
   0.872in through both the rule and the repository caption underneath it, while checks
   1-4 all reported clean -- because a `.pptx` stores the box you *asked for*, not the
   box the text needs, and nothing here had ever measured the difference. A declared
   height of 1.6in holding 3.372in of text is not an error in any file format. This is
   the deck's version of the lesson the rest of the project keeps relearning: a gate
   only sees what it lexes, and layout was the part nothing lexed.

   This one is measured, not exact, and it says so. It lays each paragraph out with the
   real TTF metrics at the frame's effective wrap width -- the box less its insets,
   which is where the 34pt version was lost, a fifth of an inch narrower than the width
   it was designed against. PowerPoint's own kerning, hyphenation and font fallback are
   not reproduced, so treat a pass as "no frame is close to overflowing" rather than as
   a render. When the fonts cannot be resolved it reports NOT PERFORMED instead of
   passing, for the same reason the name scan does.

   Its first version then made the mistake it was written to catch, one level down: it
   walked `paragraph.runs`, so eight lines separated by `<a:br/>` measured as one and a
   frame overflowing a one-inch box by nearly two reported clean. `--self-test` is the
   answer to that -- nine cases on the measurer itself, seven of which reject the
   original walk. Run it after touching `layout.py`; a gate nobody checks is a gate.

    python check_deck.py
    python check_deck.py --self-test

Exits non-zero and prints what failed. Silent success prints one line.
"""

from __future__ import annotations

import hashlib
import pathlib
import re
import sys

from pptx import Presentation

from layout import EMU_PER_IN, FontsUnavailable, frame_extent

HERE = pathlib.Path(__file__).resolve().parent
IMG = HERE.parent / "architectures" / "img"
DECK = HERE / "agentic-commerce-on-microsoft-foundry.pptx"
SIDECAR = DECK.with_suffix(".txt")
# Both of them. `layout.py` decides how much room the builder gives every block of text,
# so a deck older than it is exactly as stale as one older than `build_deck.py` -- and
# watching only the obvious file is the mistake this check already exists to catch.
GENERATOR = (HERE / "build_deck.py", HERE / "layout.py")
# The project root, which is `HERE.parent`. This used to be `HERE.parent.parent` -- the
# workspace that happened to contain the project during development, which is not part of
# the repository and does not exist in a clone. Reading it meant the needles came from
# outside the tree being checked, so the check quietly stopped deriving any the moment the
# project was moved or published.
ROOT_ENV = HERE.parent / ".env"

GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

# The variables whose *values* name a real tenant resource. Mirrors `_tenant_needles`
# in both suites' `test_no_contamination.py`; kept short deliberately, since the suites
# are the exhaustive check and this is the fast one you run while iterating on slides.
TENANT_VARS = (
    "AZURE_RESOURCE_GROUP",
    "AZURE_SUBSCRIPTION_ID",
    "COSMOS_ACCOUNT",
    "COSMOS_ENDPOINT",
    "SEARCH_ENDPOINT",
    "AZURE_AI_PROJECT_ENDPOINT",
    "AZURE_OPENAI_ENDPOINT",
    "AZURE_CONTAINER_REGISTRY_ENDPOINT",
)


def _tenant_needles() -> dict[str, str]:
    """``needle -> the variable it came from``, read out of the repository-root ``.env``.

    Returns ``{}`` when there is no ``.env`` -- on a clean clone there is nothing to
    leak, and a checker that refuses to run without secrets present is a checker nobody
    runs. Endpoints are decomposed to their host label as well as the whole URL, because
    banning ``https://<account>.documents.azure.com`` does nothing about a slide that
    names ``<account>`` on its own.
    """
    if not ROOT_ENV.exists():
        return {}
    needles: dict[str, str] = {}
    for raw in ROOT_ENV.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key not in TENANT_VARS or len(value) < 5:
            continue
        needles[value.lower()] = key
        if "://" in value:
            host = value.split("://", 1)[1].split("/", 1)[0]
            label = host.split(".", 1)[0]
            if len(label) >= 5:
                needles[label.lower()] = key
    return needles


def _slide_text(prs) -> list[tuple[int, str]]:
    out = []
    for n, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if shape.has_text_frame:
                out.append((n, shape.text_frame.text))
    return out


def _overflows(prs) -> list[str]:
    """Frames whose measured text leaves their box and lands on something, or falls off.

    Text drawn *over* a shape is how half this deck is composed -- a caption on a filled
    card is deliberate -- so a collision only counts against a shape that begins at or
    below the bottom of the declared box. That is the difference between "designed to
    sit on top of it" and "grew into it", and it is the second one that shipped.
    """
    problems: list[str] = []
    slide_h = prs.slide_height
    for n, slide in enumerate(prs.slides, start=1):
        frames = [s for s in slide.shapes
                  if s.has_text_frame and s.text_frame.text.strip()]
        for shape in frames:
            bottom = frame_extent(shape)
            declared = shape.top + shape.height
            if bottom <= declared:
                continue
            over = (bottom - declared) / EMU_PER_IN
            label = shape.text_frame.text.strip().splitlines()[0][:44]
            if bottom > slide_h:
                problems.append(
                    f"slide {n}: {label!r} runs {(bottom - slide_h) / EMU_PER_IN:.2f}in "
                    f"off the bottom of the slide"
                )
                continue
            for other in slide.shapes:
                if other is shape or other.top < declared:
                    continue
                if other.left >= shape.left + shape.width or \
                        other.left + other.width <= shape.left:
                    continue
                if other.top < bottom:
                    problems.append(
                        f"slide {n}: {label!r} overflows its box by {over:.2f}in and "
                        f"runs {(bottom - other.top) / EMU_PER_IN:.2f}in into the "
                        f"{other.shape_type} below it"
                    )
                    break
    return problems


def main() -> int:
    if not DECK.exists():
        print(f"FAIL: {DECK.name} does not exist. Run build_deck.py.")
        return 1

    prs = Presentation(str(DECK))
    problems: list[str] = []

    # -- 1. names -----------------------------------------------------------------
    needles = _tenant_needles()
    for slide_no, text in _slide_text(prs):
        low = text.lower()
        for needle, var in needles.items():
            if needle in low:
                problems.append(f"slide {slide_no}: contains the value of {var}")
        for guid in GUID.findall(text):
            problems.append(f"slide {slide_no}: contains a GUID {guid[:8]}...")

    # -- 2. the sidecar the suites actually read -----------------------------------
    if not SIDECAR.exists():
        problems.append(
            f"{SIDECAR.name} does not exist -- the contamination suites read it "
            f"instead of the binary deck, so without it nothing scans these slides"
        )
    else:
        have = SIDECAR.read_text(encoding="utf-8")
        missing = [
            n for n, text in _slide_text(prs)
            if text.strip() and text.strip() not in have
        ]
        if missing:
            problems.append(
                f"{SIDECAR.name} is stale: {len(missing)} text block(s) on slide(s) "
                f"{sorted(set(missing))[:5]} are not in it -- rebuild the deck"
            )
        # Containment is not recency. Opening the deck through PowerPoint COM to
        # re-export the PDF bumps its mtime without changing a word, so every text
        # block still matched and this checker reported clean -- while both suites
        # failed on `test_the_deck_is_scanned_through_its_text_sidecar`, which
        # compares the two timestamps. A fast local check that passes what the suites
        # reject is worse than no fast check, so it carries the same arm. One second
        # of slack, matching the suites: the two files are written back to back.
        elif SIDECAR.stat().st_mtime < DECK.stat().st_mtime - 1:
            problems.append(
                f"{SIDECAR.name} is older than {DECK.name}: the text every "
                f"contamination scan reads is not the text on these slides -- "
                f"rebuild the deck, and export the PDF from a copy so that opening "
                f"it does not touch the deck"
            )

    # -- 3. pictures match their exports -------------------------------------------
    known = {}
    for path in IMG.glob("*.png"):
        known[hashlib.sha256(path.read_bytes()).hexdigest()] = path.name

    embedded = 0
    for n, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if not hasattr(shape, "image"):
                continue
            try:
                blob = shape.image.blob
            except (AttributeError, ValueError):
                continue
            embedded += 1
            digest = hashlib.sha256(blob).hexdigest()
            if digest not in known:
                problems.append(
                    f"slide {n}: embeds a picture that matches no file in "
                    f"architectures/img/ -- the deck is stale or the image was "
                    f"edited in place"
                )

    if embedded == 0:
        problems.append("the deck embeds no pictures at all")

    # -- 4. staleness ---------------------------------------------------------------
    deck_mtime = DECK.stat().st_mtime
    for source in GENERATOR:
        if source.stat().st_mtime > deck_mtime:
            problems.append(f"{source.name} is newer than the deck: rebuild it")
    newer = [p.name for p in IMG.glob("*.png") if p.stat().st_mtime > deck_mtime]
    if newer:
        problems.append(
            f"{len(newer)} export(s) are newer than the deck "
            f"({', '.join(sorted(newer)[:3])}{'...' if len(newer) > 3 else ''}): "
            f"rebuild it"
        )

    # -- 5. text that outgrew its box -----------------------------------------------
    try:
        problems.extend(_overflows(prs))
    except ImportError:
        layout = "layout NOT MEASURED -- Pillow is not installed"
    except FontsUnavailable as exc:
        layout = f"layout NOT MEASURED -- {exc}"
    else:
        layout = "no frame overflows into anything"

    if problems:
        print(f"FAIL: {len(problems)} problem(s)")
        for p in problems:
            print(f"  - {p}")
        return 1

    # Everything except the name scan is absolute: it either passed or it did not. The
    # name scan is only as good as the needles, and with no `.env` there are none -- so
    # say which of the two happened rather than printing one word that covers both. A
    # missing source is not a clean result, and the line that reports it should not read
    # like one.
    if needles:
        checked = f"no tenant identifiers ({len(needles)} needle(s) from .env)"
    else:
        checked = (
            "name scan NOT PERFORMED -- no .env at the project root, so no needles "
            "were derived; only the GUID pattern was applied"
        )
    print(
        f"clean: {len(prs.slides)} slides, {embedded} embedded diagrams all matching "
        f"architectures/img/, sidecar current, {checked}, {layout}"
    )
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv[1:]:
        from layout import _self_test

        sys.exit(_self_test())
    sys.exit(main())
