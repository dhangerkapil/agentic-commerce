#!/usr/bin/env python
"""Split the single combined demo video into one per agent.

The brief: "there should be two separate videos for blog for each agent". The
combined cut opened on a shared title card and used PART ONE / PART TWO dividers,
which only make sense inside a two-part film; `build_demo_video.py` now emits a
per-solution opening card instead and slices SHOTS by capture filename.

The closing paragraph is kept honest for the same reason it was rewritten in the
review pass: these are narrated walkthroughs built from real screenshots, not
screen recordings, and the post says so rather than implying otherwise.

Asserts every media file it references actually exists before writing, so a
patch can never leave the post pointing at a video that was not rendered.
"""

from __future__ import annotations

import sys
from pathlib import Path

BLOG_DIR = Path(__file__).resolve().parent.parent / "blog"
BLOG = BLOG_DIR / "agentic-commerce-on-microsoft-foundry.md"

MEDIA = [
    "media/agentic-commerce-travel-demo.mp4",
    "media/agentic-commerce-travel-demo-poster.png",
    "media/agentic-commerce-shopping-demo.mp4",
    "media/agentic-commerce-shopping-demo-poster.png",
]

OLD = """## See it run

Both errands from the top of this post, in about a minute and three quarters: a trip
stated in one sentence, searched, assembled, priced and booked — then a laptop found under
a budget, compared against a rival on the constraint that was actually asked about, carted
and ordered. Both confirmation gates are in it, stopping and waiting for an explicit yes.

<video src="media/agentic-commerce-demo.mp4"
       poster="media/agentic-commerce-demo-poster.png"
       controls
       playsinline
       width="100%"></video>

<sub>If the player does not render in your Markdown viewer, the file is
[`blog/media/agentic-commerce-demo.mp4`](media/agentic-commerce-demo.mp4). To be exact
about what this is, since the rest of the post is strict about it: the interface frames are
screenshots of the two applications actually running, and the captions and section cards
are composited on top by
[`scripts/build_demo_video.py`](../scripts/build_demo_video.py). It is a narrated
walkthrough, not a screen recording. All inventory and all money in it are simulated, as
the section above says.</sub>"""

NEW = """## See them run

One walkthrough per agent, just under a minute each — the same two errands this post
opened with, carried all the way to a confirmation.

### Travel Concierge

A trip stated in one sentence, then searched, assembled, priced and booked. The
confirmation gate appears near the end and does the thing that matters: it stops, and
waits for an explicit yes.

<video src="media/agentic-commerce-travel-demo.mp4"
       poster="media/agentic-commerce-travel-demo-poster.png"
       controls
       playsinline
       width="100%"></video>

<sub>Direct file:
[`blog/media/agentic-commerce-travel-demo.mp4`](media/agentic-commerce-travel-demo.mp4)</sub>

### Shopping Concierge

A laptop found under a budget, compared against a rival on the constraint that was
actually asked about, carted and ordered — through the same two-step gate, in the domain
where the retrieval corpus is the one a stranger can write into.

<video src="media/agentic-commerce-shopping-demo.mp4"
       poster="media/agentic-commerce-shopping-demo-poster.png"
       controls
       playsinline
       width="100%"></video>

<sub>Direct file:
[`blog/media/agentic-commerce-shopping-demo.mp4`](media/agentic-commerce-shopping-demo.mp4)</sub>

<sub>To be exact about what these are, since the rest of the post is strict about it: the
interface frames are screenshots of the two applications actually running, and the
captions and title cards are composited on top by
[`scripts/build_demo_video.py`](../scripts/build_demo_video.py). They are narrated
walkthroughs, not screen recordings. All inventory and all money in them are simulated, as
the section above says.</sub>"""


def main() -> int:
    missing = [m for m in MEDIA if not (BLOG_DIR / m).exists()]
    if missing:
        print("ABORT: media not rendered yet:", file=sys.stderr)
        for m in missing:
            print(f"  {m}", file=sys.stderr)
        return 1

    text = BLOG.read_text(encoding="utf-8")
    n = text.count(OLD)
    if n != 1:
        print(f"ABORT: the combined-video section matched {n} times, expected 1", file=sys.stderr)
        return 1
    text = text.replace(OLD, NEW)
    BLOG.write_text(text, encoding="utf-8")

    for m in MEDIA:
        print(f"  ok  {m}  {(BLOG_DIR / m).stat().st_size:,} bytes")
    print(f"\n{BLOG.name}: {len(text.splitlines())} lines, {len(text):,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
