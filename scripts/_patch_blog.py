#!/usr/bin/env python
"""Rework the blog post to the AWS-style shape the brief asked for.

Four changes, all of them subtractive except the last two:

  * the two diagrams that draw both agents on one canvas come out (the brief:
    "remove the architecture which has both agents in one diagram");
  * the per-solution reference architectures are swapped for the new simple
    service-flow views, and every other diagram embed is dropped, leaving two
    images in the whole post ("Blog should be as simple as aws not so many
    diagrams");
  * the three evaluation sections gain Microsoft Learn links, which was the one
    part of the earlier instruction still outstanding;
  * a demo-video section is appended, as the reference post does.

Idempotent: every replacement asserts it found its target exactly once, so a
second run fails loudly rather than corrupting the file.
"""

from __future__ import annotations

import sys
from pathlib import Path

BLOG = Path(__file__).resolve().parent.parent / "blog" / "agentic-commerce-on-microsoft-foundry.md"

# (label, find, replace)
PATCHES: list[tuple[str, str, str]] = [
    # ---------------------------------------------------------------- combined view 1
    (
        "drop 00-executive-overview (both agents on one canvas)",
        """money on someone's behalf has to be measurable before it is allowed to be useful.

![Executive overview](../architectures/img/00-executive-overview.png)

Which is where this stops""",
        """money on someone's behalf has to be measurable before it is allowed to be useful.

Which is where this stops""",
    ),
    # ---------------------------------------------------------------- travel diagram
    (
        "swap Travel reference architecture for the flow view",
        """![Travel Concierge solution architecture](../architectures/img/01-solution-architecture-travel.png)

<sub>Full component table and the decisions behind it:
[`architectures/01-solution-architecture-travel.md`](../architectures/01-solution-architecture-travel.md)
· [HD SVG](../architectures/img/01-solution-architecture-travel.svg)</sub>""",
        """![Travel Concierge — Azure architecture: a hosted agent, its model deployment, twenty
tools and a confirmation gate inside a Microsoft Foundry boundary, with the Container App
in front of it, Cosmos DB beside it and the cross-cutting services
below](../architectures/img/11-flow-travel.png)

<sub>[HD SVG](../architectures/img/11-flow-travel.svg) · the dense reference view, with
the full component table and the decisions behind each one, is
[`architectures/01-solution-architecture-travel.md`](../architectures/01-solution-architecture-travel.md)</sub>""",
    ),
    (
        "drop the Travel sequence diagram",
        """
![Travel request sequence](../architectures/img/10a-sequence-travel.png)

The itinerary is the durable object.""",
        """
The itinerary is the durable object.""",
    ),
    # ---------------------------------------------------------------- shopping diagram
    (
        "swap Shopping reference architecture for the flow view",
        """![Shopping Concierge solution architecture](../architectures/img/02-solution-architecture-shopping.png)

<sub>Full component table and the decisions behind it:
[`architectures/02-solution-architecture-shopping.md`](../architectures/02-solution-architecture-shopping.md)
· [HD SVG](../architectures/img/02-solution-architecture-shopping.svg)</sub>""",
        """![Shopping Concierge — Azure architecture: the same shape in a second domain, with its
own hosted agent, its own twenty-four tools and its own Cosmos database inside a
Microsoft Foundry boundary](../architectures/img/12-flow-shopping.png)

<sub>[HD SVG](../architectures/img/12-flow-shopping.svg) · the dense reference view, with
the full component table and the decisions behind each one, is
[`architectures/02-solution-architecture-shopping.md`](../architectures/02-solution-architecture-shopping.md)</sub>""",
    ),
    (
        "drop the Shopping sequence diagram",
        """
![Shopping request sequence](../architectures/img/10b-sequence-shopping.png)

And Shopping reads text""",
        """
And Shopping reads text""",
    ),
    # ---------------------------------------------------------------- combined view 2
    (
        "drop 10c-flows-compared (both agents on one canvas) and retitle the section",
        """### The two, side by side

![Travel and Shopping flows compared](../architectures/img/10c-flows-compared.png)

With both architectures on the table, the comparison is the useful artefact. The
differences are small and specific, and they are the parts worth arguing about:""",
        """### Where the two differ

With both flows on the table, the comparison is the useful artefact. The differences are
small and specific, and they are the parts worth arguing about:""",
    ),
    # ---------------------------------------------------------------- remaining embeds
    (
        "drop the tool-orchestration and confirmation-gate diagrams",
        """![Tool orchestration and the trust tiers](../architectures/img/04-tool-orchestration.png)

Tools are sorted into three tiers by what they can damage: those that persist nothing,
those that write the offer cache, and those that write durable state or money. Only the
third tier passes through the confirmation gate.

![The confirmation gate](../architectures/img/06b-confirmation-gate.png)

`request_booking` issues""",
        """Tools are sorted into three tiers by what they can damage: those that persist nothing,
those that write the offer cache, and those that write durable state or money. Only the
third tier passes through the confirmation gate — the yellow box in both diagrams above.

`request_booking` issues""",
    ),
    (
        "drop the lifecycle diagram",
        """Here is the loop the whole thing exists to run:

![Evaluation and lifecycle](../architectures/img/08-evaluation-and-lifecycle.png)

Build, run, observe, evaluate, understand, optimize, measure, improve. Written down it
is a truism. Executed against a real agent it produces results that need reading
carefully.

The optimization axis is a prompt file.""",
        """Here is the loop the whole thing exists to run: build, run, observe, evaluate,
understand, optimize, measure, improve. Written down it is a truism — and it is also,
near enough, the shape Foundry documents as the [agent development
lifecycle](https://learn.microsoft.com/azure/foundry/agents/concepts/development-lifecycle).
Executed against a real agent it produces results that need reading carefully.

The harness here is custom, because the checks that matter are domain-specific: does the
offer id in this reply exist in the offer cache, did the cart total come out of
`estimate_order_total` or out of the model. For the parts that are not domain-specific the
platform ships its own —
[built-in evaluators](https://learn.microsoft.com/azure/foundry/concepts/built-in-evaluators)
for groundedness, relevance, coherence and fluency, and separate [agent
evaluators](https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/agent-evaluators)
for intent resolution, tool call accuracy and task adherence. The dimension names in the
tables below are this project's own, but where they overlap that list the intent is the
same, and a reader should be able to map one onto the other.

The optimization axis is a prompt file.""",
    ),
    # ---------------------------------------------------------------- cost section link
    (
        "add the monitoring-dashboard link to the cost section",
        """A four-fold inference bill for a threefold task success rate is a defensible trade for a
concierge that completes bookings, and an indefensible one for a product that only needs
to answer questions.""",
        """Cost and latency are not footnotes to quality here, and the platform takes the same view:
Foundry's [agent monitoring
dashboard](https://learn.microsoft.com/azure/foundry/observability/how-to/how-to-monitor-agents-dashboard)
puts token usage, request volume and latency on the same surface as evaluation results,
so a quality win that arrived with a spend increase cannot be read without the spend.

A four-fold inference bill for a threefold task success rate is a defensible trade for a
concierge that completes bookings, and an indefensible one for a product that only needs
to answer questions.""",
    ),
    # ---------------------------------------------------------------- A/B section link
    (
        "add the continuous-evaluation link to the A/B section",
        """If you are reporting a 5-point gain on a small dataset, you are reporting noise. Publish
the variance alongside the delta, or do not publish the delta.""",
        """If you are reporting a 5-point gain on a small dataset, you are reporting noise. Publish
the variance alongside the delta, or do not publish the delta.

The structural fix is to stop treating evaluation as an event that happens before a
release. Foundry's [observability
guidance](https://learn.microsoft.com/azure/foundry/concepts/observability) frames
evaluation as continuous — sampled against production traffic on a schedule, with the
results landing next to the traces that produced them — and that is the only version of
this that survives ±7 pp of run-to-run noise, because you end up reading a trend across
many runs rather than a delta between two.""",
    ),
    # ---------------------------------------------------------------- observability embed
    (
        "drop the observability diagram",
        """## Observability that can tell two agents apart

![Observability](../architectures/img/07-observability.png)

Both solutions share""",
        """## Observability that can tell two agents apart

Both solutions share""",
    ),
    # ---------------------------------------------------------------- the video
    (
        "append the demo-video section",
        """---

*Both solutions, all fifteen architecture views, the evaluation harness, the datasets,""",
        """---

## See it run

Both errands from the top of this post, end to end, with nothing cut: a trip stated in one
sentence, searched, assembled, priced and booked — then a laptop found under a budget,
compared against a rival on the constraint that was actually asked about, carted and
ordered. Both confirmation gates appear in it, stopping and waiting for an explicit yes.

<video src="media/agentic-commerce-demo.mp4"
       poster="media/agentic-commerce-demo-poster.png"
       controls
       playsinline
       width="100%"></video>

<sub>If the player does not render in your Markdown viewer, the file is
[`blog/media/agentic-commerce-demo.mp4`](media/agentic-commerce-demo.mp4). Every frame is
the real interface driven by the real agents. All inventory and all money in it are
simulated — see the last section.</sub>

---

*Both solutions, all fifteen architecture views, the evaluation harness, the datasets,""",
    ),
]


def main() -> int:
    text = BLOG.read_text(encoding="utf-8")
    original = text
    for label, find, repl in PATCHES:
        n = text.count(find)
        if n != 1:
            print(f"ABORT: {label!r} matched {n} times, expected 1", file=sys.stderr)
            return 1
        text = text.replace(find, repl)
        print(f"  ok  {label}")

    if text == original:
        print("nothing changed", file=sys.stderr)
        return 1

    BLOG.write_text(text, encoding="utf-8")
    images = [ln for ln in text.splitlines() if ln.startswith("![")]
    print(f"\nwrote {BLOG.name}: {len(text.splitlines())} lines, {len(text):,} bytes")
    print(f"images remaining: {len(images)}")
    for ln in images:
        print(f"  {ln}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
