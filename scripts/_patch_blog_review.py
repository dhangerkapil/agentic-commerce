#!/usr/bin/env python
"""Review pass over the reworked blog post.

Six findings, in descending order of how much they matter:

R14/R15  The video caption claimed "Every frame is the real interface driven by
         the real agents" and the lead-in claimed the walkthrough was "end to
         end, with nothing cut". Neither is true. The video is built from
         `scripts/build_demo_video.py`, which pans over thirteen still
         screenshots and composites captions and section cards on top. The
         screenshots are real; the artefact is a narrated walkthrough, not a
         screen recording. A post whose thesis is "published config is a claim"
         cannot ship a caption that overstates its own evidence.

R12      That same caption pointed at "the last section" for the simulation
         disclaimer. The disclaimer is now *above* the video, because the video
         moved to the end.

R1       `cancel_checkout` was explained twice, four paragraphs apart, in nearly
         the same words.

R2       Removing the tool-orchestration diagram left its two caption paragraphs
         orphaned under a bullet list, with no lead-in.

R9       The monitoring-dashboard aside landed between the cost table and the
         sentence that reads the cost table, separating a claim from its number.

R10/R11  The continuous-evaluation paragraph landed *after* the section's
         closing line, blunting it, and reused the word "fix" for a second
         meaning inside four lines of the first.
"""

from __future__ import annotations

import sys
from pathlib import Path

BLOG = Path(__file__).resolve().parent.parent / "blog" / "agentic-commerce-on-microsoft-foundry.md"

PATCHES: list[tuple[str, str, str]] = [
    (
        "R1+R2 — fold the orphaned gate paragraphs together, drop the repeat",
        """Tools are sorted into three tiers by what they can damage: those that persist nothing,
those that write the offer cache, and those that write durable state or money. Only the
third tier passes through the confirmation gate — the yellow box in both diagrams above.

`request_booking` issues a confirmation with a TTL and returns it. `confirm_booking`
requires that confirmation id back. Shopping has the same pair plus a `cancel_checkout`
that Travel lacks. Every record written by either path carries `"simulated": true`,
because no real money moves anywhere in this system.

None of the above is the interesting part.""",
        """One thing both diagrams show that neither makes obvious: the tools are sorted into three
tiers by what they can damage — those that persist nothing, those that write the offer
cache, and those that write durable state or money. Only the third tier reaches the yellow
box. `request_booking` issues a confirmation with a TTL and returns it, and
`confirm_booking` will not run without that id handed back. Every record either path
writes carries `"simulated": true`, because no real money moves anywhere in this system.

None of the above is the interesting part.""",
    ),
    (
        "R9 — put the cost table's reading directly under the cost table",
        """Cost and latency are not footnotes to quality here, and the platform takes the same view:
Foundry's [agent monitoring
dashboard](https://learn.microsoft.com/azure/foundry/observability/how-to/how-to-monitor-agents-dashboard)
puts token usage, request volume and latency on the same surface as evaluation results,
so a quality win that arrived with a spend increase cannot be read without the spend.

A four-fold inference bill for a threefold task success rate is a defensible trade for a
concierge that completes bookings, and an indefensible one for a product that only needs
to answer questions. The number is published next to the win so that the trade is *made*
rather than inherited. A prompt change that quadruples spend is a business decision
wearing an engineering costume.""",
        """A four-fold inference bill for a threefold task success rate is a defensible trade for a
concierge that completes bookings, and an indefensible one for a product that only needs
to answer questions. The number is published next to the win so that the trade is *made*
rather than inherited. A prompt change that quadruples spend is a business decision
wearing an engineering costume.

This is not a local convention. Foundry's [agent monitoring
dashboard](https://learn.microsoft.com/azure/foundry/observability/how-to/how-to-monitor-agents-dashboard)
puts token usage, request volume and latency on the same surface as evaluation results,
for the same reason: a quality number that arrives without its spend beside it is only
half of a result.""",
    ),
    (
        "R10+R11 — let the section's closing line close the section",
        """If you are reporting a 5-point gain on a small dataset, you are reporting noise. Publish
the variance alongside the delta, or do not publish the delta.

The structural fix is to stop treating evaluation as an event that happens before a
release. Foundry's [observability
guidance](https://learn.microsoft.com/azure/foundry/concepts/observability) frames
evaluation as continuous — sampled against production traffic on a schedule, with the
results landing next to the traces that produced them — and that is the only version of
this that survives ±7 pp of run-to-run noise, because you end up reading a trend across
many runs rather than a delta between two.""",
        """The structural answer is to stop treating evaluation as an event that happens once before
a release. Foundry's [observability
guidance](https://learn.microsoft.com/azure/foundry/concepts/observability) frames it as
continuous — sampled against production traffic on a schedule, with the results landing
next to the traces that produced them. That is the only version of this that survives
±7 pp of noise, because it has you reading a trend across many runs instead of a delta
between two.

Until that is running: if you are reporting a 5-point gain on a small dataset, you are
reporting noise. Publish the variance alongside the delta, or do not publish the delta.""",
    ),
    (
        "R12+R14+R15 — describe the video accurately",
        """Both errands from the top of this post, end to end, with nothing cut: a trip stated in one
sentence, searched, assembled, priced and booked — then a laptop found under a budget,
compared against a rival on the constraint that was actually asked about, carted and
ordered. Both confirmation gates appear in it, stopping and waiting for an explicit yes.""",
        """Both errands from the top of this post, in about a minute and three quarters: a trip
stated in one sentence, searched, assembled, priced and booked — then a laptop found under
a budget, compared against a rival on the constraint that was actually asked about, carted
and ordered. Both confirmation gates are in it, stopping and waiting for an explicit yes.""",
    ),
    (
        "R12+R14 — the caption stops overclaiming",
        """<sub>If the player does not render in your Markdown viewer, the file is
[`blog/media/agentic-commerce-demo.mp4`](media/agentic-commerce-demo.mp4). Every frame is
the real interface driven by the real agents. All inventory and all money in it are
simulated — see the last section.</sub>""",
        """<sub>If the player does not render in your Markdown viewer, the file is
[`blog/media/agentic-commerce-demo.mp4`](media/agentic-commerce-demo.mp4). To be exact
about what this is, since the rest of the post is strict about it: the interface frames are
screenshots of the two applications actually running, and the captions and section cards
are composited on top by
[`scripts/build_demo_video.py`](../scripts/build_demo_video.py). It is a narrated
walkthrough, not a screen recording. All inventory and all money in it are simulated, as
the section above says.</sub>""",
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
