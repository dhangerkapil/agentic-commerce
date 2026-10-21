#!/usr/bin/env python
"""Critic pass: read the post as someone looking for reasons to distrust it.

Four findings. The first two are the same defect the review pass just fixed
elsewhere, and one of them I introduced myself in the previous patch.

C2  The heading "Where the two differ" sits above a list of three bullets, two of
    which are explicitly *shared* properties — the offer cache is in both systems
    and "Neither system stores what was said" is a similarity by construction.
    Only the first bullet is a difference. The lead-in doubles down on it ("The
    differences are small and specific"). I retitled that section in the previous
    patch, from "The two, side by side", without re-reading what it contained.

C1  Bullet two restates the offer-cache mechanism in almost the same words used
    for Travel forty lines earlier. Bullet one repeats itself too, but earns it —
    it says "as above" and gives a reason. Bullet two just says it again. The
    genuinely new fact is that the mechanism crossed domains unchanged, so say
    that instead.

C3  "fabricated objects in thirteen of the fifteen views" is a true statement
    about the review as it ran, and it is deliberately not updated to seventeen.
    But the post's last line now says "all seventeen architecture views", and a
    reader has no way to tell the difference between a historical count and an
    inconsistency. Three words fix it without rewriting history.

C4  The post tells the reader to test that their diagrams match their code, and
    then embeds two diagrams built *after* that review, without saying whether
    they are covered. A post this strict about unverified claims should close the
    loop on its own artefacts. Verified before writing it:
    `check_diagrams.py --self-test` reports "clean: every identifier in 17 views
    is named by code, and every label renders in full", and views 11 and 12 are
    two of those seventeen.
"""

from __future__ import annotations

import sys
from pathlib import Path

BLOG = Path(__file__).resolve().parent.parent / "blog" / "agentic-commerce-on-microsoft-foundry.md"

PATCHES: list[tuple[str, str, str]] = [
    (
        "C1+C2 — the section is one difference and two shared decisions; say so",
        """### Where the two differ

With both flows on the table, the comparison is the useful artefact. The differences are
small and specific, and they are the parts worth arguing about:

- **Shopping reads attacker-controlled text and Travel does not**, as above. Worth
  restating here because it is the one asymmetry that changes the *threat model* rather
  than the feature set: the same codebase, the same gate, the same tool tiers — and one of
  the two has a corpus a stranger can write into.
- **Price authority lives in an offer cache, not in the model.** When a search tool
  returns an offer it writes the price into a cache keyed by offer id. When an itinerary
  is priced or a cart is totalled, the tool *resolves* that id. No figure the model
  produced is ever used as money. This is one of the few design decisions here that is
  worth copying verbatim.""",
        """### One difference, and two decisions that travelled

Put the two flows next to each other and the comparison is the useful artefact. What it
surfaces is a single real asymmetry, sitting on top of two decisions that turned out not
to care which domain they were in:

- **Only Shopping reads attacker-controlled text.** This is the one asymmetry that changes
  the *threat model* rather than the feature set: the same codebase, the same gate, the
  same tool tiers — and one of the two has a corpus a stranger can write into.
- **Price authority lives in an offer cache in both.** The indirection described above for
  Travel's offers is, unchanged, what totals a Shopping cart: the tool resolves an id, and
  no figure the model produced is ever used as money. It was designed for one domain and
  needed no adaptation for the other, which is the strongest evidence I have that it is
  worth copying verbatim rather than re-deciding.""",
    ),
    (
        "C3 — mark the fifteen as a count taken at the time, not a contradiction",
        """It drove one finding's defect list from **132 down to 54**, and it found
fabricated objects in **thirteen of the fifteen views**.""",
        """It drove one finding's defect list from **132 down to 54**, and it found
fabricated objects in **thirteen of the fifteen views that existed when it first ran**.""",
    ),
    (
        "C4 — apply rule 5 to this post's own diagrams",
        """5. **Test that your diagrams match your code**, mechanically, in CI. Then remember that
   the test can only see what it can lex — this one was structurally blind to ALL-CAPS
   identifiers and to plain English, which is how a diagram came to assert the existence
   of a transcript store that the source code explicitly documents *not* building.""",
        """5. **Test that your diagrams match your code**, mechanically, in CI. Then remember that
   the test can only see what it can lex — this one was structurally blind to ALL-CAPS
   identifiers and to plain English, which is how a diagram came to assert the existence
   of a transcript store that the source code explicitly documents *not* building. The two
   diagrams in this post are under that check like every other: each service, container and
   tool name drawn in them resolves to something in the source.""",
    ),
]


def main() -> int:
    text = BLOG.read_text(encoding="utf-8")
    for label, find, repl in PATCHES:
        n = text.count(find)
        if n != 1:
            print(f"ABORT: {label!r} matched {n} times, expected 1", file=sys.stderr)
            return 1
        text = text.replace(find, repl)
        print(f"  ok  {label}")
    BLOG.write_text(text, encoding="utf-8")
    print(f"\n{BLOG.name}: {len(text.splitlines())} lines, {len(text):,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
