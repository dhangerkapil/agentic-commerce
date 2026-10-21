"""Rebuild `07-observability` so it draws the telemetry that is actually emitted.

The independent review, F12 and F17. This view carried more
drifted identifiers than any other -- twenty-one -- and, unlike view 06, most of them were
not invented. They were the *root application's* telemetry: a delegation tier with its own
spans, a Foundry Toolbox reached over MCP, a throttling/failover attribute family. None of
it exists here. One concierge holds every tool, in-process, and opens four stages.

**The span tree was somebody else's.** `invoke_agent`, a `discovery_agent` child, a
`delegate` span and an outbound MCP HTTP hop: five of thirteen nodes. The real tree is a
server span, one `ac.orchestration` parent, three sibling stages and the tool and chat
spans beneath `ac.planning`.

**Seven attribute rows described attributes nothing sets.** `ac.delegated_to`,
`ac.user_intent`, `ac.delegation_tool_calls`, `ac.model_primary` and its two siblings,
`ac.rate_limited`, `ac.throttle_scope`. Meanwhile twelve real attributes were missing from
the table entirely, including every one that the tool spans and the cost ledger depend on.

**`gen_ai.agent.version` was drawn as "every span -- LOAD-BEARING", with a note about an
`agent_filter` that selects evaluation input by a name-and-version pair.** `agent_filter`
appears nowhere in either solution. The version is not on any span: it is set once, inside
the `internal_properties` JSON of the human-feedback event, from `AC_AGENT_VERSION`, which
nothing sets -- so today it is the empty string. The real trap is smaller and true, and it
is now what the panel says.

**And the build-stamp panel inverted its own subject (F17).** It described
`application_Version` as a `sha256[:12]` over `host.py`, the instruction files and the
skill bodies, "DERIVED, NOT DECLARED, because a hand-bumped number is correct only until
the first person who edits a prompt and forgets". `config.py` reads `AC_BUILD` and defaults
it to `dev`; `infra/main.bicep` declares `param buildStamp string = 'dev'` and passes it
through. It is declared, it is hand-set, and the failure mode the old panel claimed credit
for avoiding is exactly the one present. The panel now says so.

**One defect built entirely from real tokens, which is why the gate never saw it -- and a
second, larger one underneath it (F18).** Isolation dimension 1 read
`travel-concierge-agent` / `shopping-concierge-agent`, while `infra/main.bicep:224` sets
`OTEL_SERVICE_NAME` to `travel-concierge-api`. Both are real strings, so the gate was
blind to it. Correcting the value was not the end of it: `config.py` *also* defaulted the
name to `-agent`, so the same solution reported one `cloud_RoleName` on a laptop and
another once deployed -- the precise condition `00-telemetry-isolation.kql` calls broken
isolation. The default was aligned to the deployed value and
`test_the_role_name_default_matches_what_is_deployed` now pins the two together.

And the copyable query was wrong in a way the value fix would not have reached. It ANDed
all three dimensions and led with the role name. The shipped pack does neither: it filters
on `ac.solution` alone (`main.bicep`: "ac.solution is the dimension every query filters
on"), never prefix-matches the role name, and `00-telemetry-isolation.kql` deliberately
*crosses* the three rather than ANDing them -- because ANDed, a disagreement between two
dimensions is an empty result set that reads as no traffic.

Everything below was read out of the source: span names and attributes from
`telemetry.py::stage`, `tool_call`, `record_model_call`, `guardrail_event`,
`SolutionSpanProcessor.on_start` and `annotate`; the stage nesting from `planner.py`; the
route from `api.py`; the service name, environment and build stamp from `infra/main.bicep`.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "07-observability.drawio"
STYLE_SRC = HERE / "_07-observability.styles.drawio"

W = 2330

#: The connector colour the old tree used. Drawn as thin rectangles rather than edges so
#: the elbow lands on an exact pixel -- an orthogonal edge between two left-aligned boxes
#: routes around them and produces a different shape for each indent level.
RAIL = "html=1;fillColor=#8FA6BC;strokeColor=none;"

#: (depth, style donor, label). Outline colour says who *opens* the span, which is the
#: whole reason `SolutionSpanProcessor` exists: green is this project's telemetry module,
#: brown the agent framework, blue instrumentation this project only configures.
#:
#: Tool names are Travel's, to match the `ac-travel@` examples in the panels above.
#: `add_to_itinerary` is the one that writes durable state, so the Cosmos child hangs
#: there rather than under the search.
TREE = [
    (0, "n0", "POST /api/chat        server span, opened by the ASGI instrumentation"),
    (1, "n6", "ac.orchestration        the whole turn - and the span telemetry.bind_trace() "
              "records, so it is what a later annotation attaches to"),
    (2, "n6", "ac.intent        input checks and turn signals, before anything is planned"),
    (2, "n6", "ac.planning        wraps the agent run - one stage, however many model calls "
              "it takes"),
    (3, "n3", "chat {deployment}        opened by the agent framework"),
    (3, "n6", "execute_tool search_hotels        gen_ai.tool.name, gen_ai.operation.name"),
    (3, "n3", "chat {deployment}        continuation, with the tool result in context"),
    (3, "n6", "execute_tool add_to_itinerary        ac.tool.status and one ac.tool.{key} "
              "per scalar the tool returned"),
    (4, "n0", "Cosmos upsert - partition /userId        opened by the Azure SDK"),
    (3, "n6", "execute_tool request_booking        ac.guardrail.action = quoted"),
    (2, "n6", "ac.response        the answer, the state attachments and the turn boundary"),
]

#: (attribute, on which spans, set by, why it is there). Read off the setter bodies rather
#: than remembered -- `stage` at telemetry.py:397, `tool_call` at :438, `record_model_call`
#: at :495, `guardrail_event`, and `SolutionSpanProcessor.on_start` at :832.
ATTRS = [
    ("ac.solution", "every span", "SolutionSpanProcessor", "isolation dimension 2"),
    ("ac.session_id", "every span", "SolutionSpanProcessor", "groups a conversation"),
    ("ac.turn_id", "every span", "SolutionSpanProcessor", "groups one turn - the key that works"),
    ("gen_ai.agent.name", "every span", "SolutionSpanProcessor", "what the portal groups by"),
    ("gen_ai.agent.id", "every span", "SolutionSpanProcessor", "the canonical name:version"),
    ("ac.agent, ac.env", "spans this project opens", "_stamp", "which agent, and laptop vs container"),
    ("ac.prompt_variant", "spans this project opens", "_stamp", "which A/B arm produced the turn"),
    ("gen_ai.conversation.id", "spans this project opens", "_stamp", "the conventional name, for the portal"),
    ("ac.stage", "stage and tool spans", "stage, tool_call", "intent, planning, orchestration, response - and tool_execution"),
    ("ac.duration_ms", "stage and tool spans", "stage, tool_call", "measured, not subtracted from timestamps"),
    ("ac.{kwarg}", "stage spans", "stage", "every keyword passed in: mode on orchestration, model on planning"),
    ("gen_ai.tool.name", "tool spans", "tool_call", "which tool ran"),
    ("gen_ai.operation.name", "tool spans", "tool_call", "always execute_tool"),
    ("gen_ai.tool.arguments", "tool spans", "tool_call", "JSON, capped at 4000 - only when record_content is on"),
    ("ac.tool.status", "tool spans", "tool_call", "the TOOL's own outcome, not a transport status"),
    ("ac.tool.{key}", "tool spans", "tool_call", "every scalar in the tool's result, so a claim is queryable"),
    ("ac.guardrail, ac.guardrail.action", "any span, at the point of refusal", "guardrail_event", "quoted, committed, blocked, confirmation_rejected"),
    ("gen_ai.request.model", "whichever span is current", "record_model_call", "which deployment answered"),
    ("gen_ai.usage.input_tokens / output_tokens", "whichever span is current", "record_model_call", "the only true token source in the system"),
    ("ac.cost_usd_estimated", "whichever span is current", "record_model_call", "tokens x the configured rate - an upper bound, labelled"),
    ("ac.model.retries", "whichever span is current", "record_model_call", "how many attempts the call took"),
]

#: (attribute, what it carries). The human-feedback event, `telemetry.annotate()`.
FEEDBACK = [
    ("microsoft.custom_event.name", "always gen_ai.evaluation.result - this is what makes it an evaluation row"),
    ("gen_ai.evaluation.name", "the metric. task_completion is preseeded in every project, so it needs no setup"),
    ("gen_ai.evaluation.score.value", "a whole number. 3.5 renders as neither three stars nor four, so it is refused"),
    ("gen_ai.evaluation.score.label", "pass or fail, derived from the scale's threshold rather than passed in"),
    ("gen_ai.evaluation.type", "boolean or ordinal, from the scale: thumbs, or a five-point rating"),
    ("gen_ai.evaluation.min_value / max_value / threshold", "the scale, so a score is readable without the code that produced it"),
    ("gen_ai.evaluation.desirable_direction", "increase. It is what tells the portal which way to colour a trend line"),
    ("gen_ai.evaluation.explanation", "free text, truncated at 1000"),
    ("microsoft.gen_ai.evaluation.actor.type", "human, or the automated re-scorer"),
    ("microsoft.gen_ai.human_evaluation.source", "end_user or builder - and ONLY when the actor is human"),
    ("gen_ai.agent.version", "inside the internal_properties JSON. Empty unless AC_AGENT_VERSION is set"),
    ("ac.solution, enduser.pseudo.id", "the same isolation dimension every span carries, and a pseudonymous annotator"),
]


def build() -> str:
    g = Graph(styles_of(STYLE_SRC))

    g.box("title", "title",
          "Observability: one shared component, three isolation dimensions", 20, 14, 1600, 40)
    g.box("subtitle", "subtitle",
          "Both solutions emit OpenTelemetry to ONE shared Application Insights component, "
          "alongside every other workload in the project. Sharing is not a compromise - "
          "Foundry Evaluations, Agent Insights and continuous monitoring all read the "
          "project's component, so emitting somewhere private would produce a parallel "
          "universe with better hygiene and none of the tooling. The engineering work is "
          "therefore all in SEPARABILITY.",
          20, 54, 2300, 46)

    # ------------------------------------------------------------ isolation dimensions
    g.box("iso", "iso", "The three isolation dimensions", 30, 116, 1150, 740)
    g.box("iso-appi", "iso-appi", "Application Insights (shared)", 60, 60, 65, 52, parent="iso")
    g.box("iso-mix", "iso-mix",
          "Every span from every workload in the project:  the pre-existing application, "
          "roughly twenty other agents, and both of these solutions.",
          230, 50, 880, 76, parent="iso")

    dims = [
        ("1.  cloud_RoleName\nOTEL_SERVICE_NAME - cross-check, not filter",
         "travel-concierge-api", "shopping-concierge-api"),
        ("2.  customDimensions ac.solution\nexplicit span attribute - THE filter",
         "travel", "shopping"),
        # "composed", not "derived" - the panel opposite is about exactly that distinction,
        # and the word this label used to carry was the claim that turned out to be false.
        ("3.  application_Version\ncomposed from AC_ENV and AC_BUILD", "ac-travel@hosted-...", "ac-shopping@hosted-..."),
    ]
    for i, (label, tv, sv) in enumerate(dims):
        y = 162 + i * 92
        g.box(f"dim-{i}", f"dim-{i}", label, 60, y, 400, 68, parent="iso")
        g.box(f"dim-t{i}", f"dim-t{i}", tv, 520, y + 2, 280, 30, parent="iso")
        g.box(f"dim-s{i}", f"dim-s{i}", sv, 520, y + 38, 280, 30, parent="iso")

    # This query is meant to be copied, so it has to be the one the shipped pack actually
    # uses. The role name is deliberately NOT in it - see the note below.
    g.box("kql", "kql",
          "dependencies\n"
          "| where customDimensions['ac.solution'] == 'travel'\n"
          "| where application_Version startswith 'ac-travel@'\n"
          "\n"
          "// the role name is checked, not filtered",
          830, 164, 280, 156, parent="iso")

    g.box("iso-why", "iso-why",
          "THREE DIMENSIONS, AND ONLY ONE OF THEM IS A FILTER\n\n"
          "ac.solution is the one every query in the pack filters on. It is an exact match "
          "on a value this application sets itself, on every span, including spans the agent "
          "framework opens that this code never touches.\n\n"
          "cloud_RoleName is a cross-check, not a filter, and NEVER a prefix match. At least "
          "one workload in this component exports under a role name that is a strict prefix "
          "of another's, so startswith quietly sweeps in a workload that merely shares a "
          "naming stem - and the result looks like ordinary traffic rather than a broken "
          "filter. It is also structurally blind to a Foundry-hosted prompt agent, which "
          "reports a platform role name every prompt agent in the project shares.\n\n"
          "application_Version is the only one that tells yesterday's build from today's, "
          "which is exactly the comparison an optimization run needs. App Insights keeps "
          "every span forever, so a check scoped only by time reports a failure that no "
          "longer exists.\n\n"
          "00-telemetry-isolation.kql CROSSES all three rather than ANDing them, and says "
          "why: ANDed into a filter, a disagreement between two dimensions is an empty "
          "result set that reads as no traffic. Crossed, the disagreement is a visible row.",
          60, 440, 1050, 290, parent="iso")

    # ----------------------------------------------------------------- the build stamp
    g.box("stamp", "stamp", "The build stamp - and what it does not do", 1210, 116, 1120, 260)
    g.box("stamp-v", "stamp-v", "ac-travel@hosted-dev", 40, 50, 520, 48, parent="stamp")
    g.box("stamp-p", "stamp-p",
          "ac-travel@ / ac-shopping@   -   the solution. startswith is the intended "
          "operator.\n\n"
          "hosted / local   -   AC_ENV, set to hosted by the container template and "
          "defaulting to local everywhere else. It separates a laptop smoke run from "
          "container traffic, which nothing else does: both emit under the same "
          "cloud_RoleName, and cloud_RoleInstance is a GUID in both cases. Defaulting to "
          "local is deliberate - a manifest that forgets should UNDER-claim, because "
          "\"this is production traffic\" is the assertion that misleads.\n\n"
          "AC_BUILD   -   DECLARED, NOT DERIVED, and that is a real weakness rather than a "
          "design. It is a plain environment variable, defaulted to dev in config.py and "
          "again in the Bicep parameter, so two different images both ship as "
          "ac-travel@hosted-dev unless somebody remembers to set it. An optimization run "
          "that compares builds is the one thing that then cannot be trusted. Hashing the "
          "instruction files and host.py at build time would fix it and is not done.",
          40, 112, 1040, 130, parent="stamp")

    # -------------------------------------------------------------------- the span tree
    g.box("tree", "tree", "The span tree for one turn", 30, 886, 1150, 800)

    tops: dict[int, tuple[int, int]] = {}  # depth -> (x, bottom y) of the last node there
    for i, (depth, donor, label) in enumerate(TREE):
        x = 60 + depth * 56
        y = 936 + i * 42
        g.box(f"n{i}", donor, label, x, y, 1060 - depth * 56, 36)
        if depth:
            px, pbottom = tops[depth - 1]
            # Rail down from the parent's underside, then a tick in to this node's edge.
            g.box(f"rail-n{i}", "", "", px + 14, pbottom, 2, y + 18 - pbottom, style=RAIL)
            g.box(f"tick-n{i}", "", "", px + 14, y + 17, x - px - 14, 2, style=RAIL)
        tops[depth] = (x, y + 36)

    g.box("tree-note", "tree-note",
          "Outline colour is WHO OPENS THE SPAN. Green is this project's telemetry module; "
          "brown the agent framework; blue instrumentation this project only configures. "
          "Every span in the tree carries ac.solution and the session and turn ids, "
          "including the ones this project never creates - which is why identity is "
          "stamped by a SpanProcessor and not by constructor arguments. id= and name= on an "
          "Agent reach the framework's own spans and nothing underneath them.",
          60, 1420, 1090, 84)
    g.box("tree-note2", "tree-note2",
          "Three sharp constraints on that processor:   on_start is the only writable hook "
          "- OpenTelemetry freezes attributes at on_end and drops later writes with a "
          "warning.   Register it AFTER configure_azure_monitor - registering before "
          "attaches it to the no-op default provider and does nothing at all, with no "
          "error, which looks exactly like the bug being fixed.   Subclass the SDK's "
          "SpanProcessor rather than duck-typing it: MultiSpanProcessor also calls a "
          "private _on_ending on each child, and a processor without it raises from inside "
          "span.end() - a 500 on every request, and only ever with a real exporter "
          "installed, so the whole suite passes.",
          60, 1512, 1090, 100)

    # ------------------------------------------------------------------ the attributes
    g.box("attr", "attr", "Span attributes: what is set, where, and by what",
          1210, 406, 1120, 1520)

    cols = [(30, 300), (350, 185), (545, 225), (780, 300)]
    for j, (head, (cx, cw)) in enumerate(zip(("Attribute", "On", "Set by", "Why"), cols)):
        g.box(f"at-h{j}", "at-h0", head, cx, 46, cw, 22, parent="attr")
    for i, row in enumerate(ATTRS):
        for j, (cx, cw) in enumerate(cols):
            g.box(f"at-{i}-{j}", "at-0-0", row[j], cx, 74 + i * 34, cw, 30, parent="attr")

    notes = [
        ("attr-v", "attr-v-t", 780, 100,
         "gen_ai.agent.version is not on a single span",
         "It is set in one place: the internal_properties JSON of the human-feedback event "
         "below, from AC_AGENT_VERSION, which nothing in either template sets - so today it "
         "is the empty string. Two KQL queries read it (03-negative-feedback-drilldown, "
         "05-satisfaction-by-prompt-variant) and will group every annotation under one blank "
         "version. That is the real trap, and it is a small one: the queries do not error "
         "and do not return zero rows, they return a single bucket that looks like a "
         "finding. Until a release process sets the variable, application_Version is the "
         "field that separates builds, and it is on every span."),
        ("attr-c", "attr-c-t", 940, 100,
         "gen_ai.conversation.id cannot be relied on for grouping",
         "A span processor can only write at on_start, and the agent framework writes this "
         "same attribute later in the span's life. Last writer wins and it is not us, so the "
         "value is ours on the spans this project opens and the framework's on the rest. The "
         "consequence is not noise, it is a wrong number that looks right: summarize by "
         "conversation over spans that mostly lack our key does not error and does not "
         "return zero rows - it buckets them under the empty string and reports ONE "
         "conversation. ac.session_id and ac.turn_id exist for that reason. They are names "
         "the framework has no opinion about, so they are correct on 100% of spans."),
        ("attr-s", "attr-s-t", 1100, 120,
         "Sampling: sampling_ratio = 1.0, keep everything",
         "This is NOT the default. With neither sampling nor sampling_ratio set, "
         "azure-monitor-opentelemetry falls back to a rate-limited sampler at a few spans "
         "per second - and one orchestrated turn emits the server span, four stages, a chat "
         "span per model call and an execute_tool span per tool, well inside a second. What "
         "that costs is not throughput, it is TRUTH: the sampler drops whole spans and marks "
         "survivors with an itemCount, so portal aggregates stay roughly right while "
         "individual traces lose their PARENT. Everything downstream - the trace-based "
         "evaluations, the funnel, the ROI ledger - joins on those parents."),
        ("attr-t", "attr-t-t", 1280, 120,
         "Token usage: collected in middleware, or every turn prices at zero",
         "record_model_call writes onto whichever span is current, and the calls that matter "
         "are the ones INSIDE the tool-calling loop: one turn is routinely four or five "
         "model calls, so instrumenting only the outer one under-reports cost by most of it. "
         "That is why it is a ChatMiddleware subclass and not a wrapper around the agent, "
         "and why it subclasses rather than duck-types - the framework silently declines "
         "middleware it cannot classify, logs one line at INFO, and every call then reports "
         "zero tokens. Usage itself is read from a dict with .get and from an object with "
         "getattr, because both shapes really occur; a miss degrades to 0, which is "
         "indistinguishable from a free call, so test_agent.py pins both shapes."),
    ]
    for hid, tid, y, th, head, text in notes:
        g.box(hid, hid, head, 30, y, 1050, 34, parent="attr")
        g.box(tid, tid, text, 30, y + 40, 1050, th, parent="attr")

    # ---------------------------------------------------------------- what is measured
    g.box("measure", "measure",
          "WHAT IS MEASURED.   Is it working - turn success rate, ac.guardrail.action "
          "distribution, ac.tool.status other than ok.   Is it fast - end-to-end turn "
          "latency from the server span, and ac.duration_ms per stage and per tool, which "
          "is what says whether a slow turn was the model or a tool.   Is it correct - "
          "trace-based evaluations against ac-travel-quality / ac-shopping-quality.   Is it "
          "grounded - did the answer cite a field present in the retrieval payload.   What "
          "does it cost - gen_ai.usage.* and ac.cost_usd_estimated per conversation.   Is it "
          "recovering - ac.model.retries.   Which prompt - ac.prompt_variant, the axis the "
          "optimization loop moves.   Which build - application_Version.   What did people "
          "think - the evaluation events below, split by actor.\n\n"
          "ALERTING SCOPES ON ALL THREE DIMENSIONS, NOT ONE. A rule scoped only by "
          "cloud_RoleName is one prompt agent away from being wrong; a rule scoped only by "
          "ac.solution cannot tell this build from the last one; and a rule scoped only by "
          "time reports last week's fixed bug.\n\n"
          "WHAT IS NOT MEASURED, AND SHOULD SAY SO. Time to first token: the streaming "
          "route exists and nothing times its first chunk. Per-tool cost attribution: cost "
          "lands on whichever span is current, so it is per turn and not per tool.",
          30, 1716, 1150, 270)

    # ------------------------------------------- human feedback: an event, not a span
    g.box("fb", "attr",
          "Human feedback closes the loop - and it is an EVENT, not a span attribute",
          30, 2026, 2300, 420)
    g.box("fb-h0", "at-h0", "Attribute on the evaluation event", 30, 46, 420, 22, parent="fb")
    g.box("fb-h1", "at-h0", "What it carries", 470, 46, 550, 22, parent="fb")
    for i, (name, meaning) in enumerate(FEEDBACK):
        y = 76 + i * 26
        g.box(f"fb-{i}-0", "at-0-0", name, 30, y, 420, 22, parent="fb")
        g.box(f"fb-{i}-1", "at-0-0", meaning, 470, y, 550, 22, parent="fb")

    g.box("fb-c0", "attr-v", "Correlated by hand, and visibly when it fails",
          1090, 70, 1180, 34, parent="fb")
    g.box("fb-c0t", "attr-v-t",
          "An annotation arrives on a later HTTP request, long after the turn's span "
          "ended, so there is no current span to attach it to. The turn's trace and span "
          "ids are carried back through the API and re-entered around the emit, which is "
          "what makes the feedback clickable through to the trace it is about - and the "
          "span it re-enters is ac.orchestration, the one bind_trace() recorded. When the "
          "ids cannot be parsed the event is still emitted and a warning is logged: "
          "feedback on a turn whose identity this process no longer holds is still a "
          "satisfaction data point, and dropping it would understate the signal while "
          "silently correlating it would overstate how much is actionable.",
          1090, 110, 1180, 130, parent="fb")
    g.box("fb-c1", "attr-c", "Only a human judgement carries a human source",
          1090, 254, 1180, 34, parent="fb")
    g.box("fb-c1t", "attr-c-t",
          "microsoft.gen_ai.human_evaluation.source is written only when the actor is "
          "human. An automated re-score emitted with it set would be swept into the "
          "portal's human-feedback filters and into every satisfaction number derived from "
          "them - a model marking its own homework, counted as a customer. The two are kept "
          "apart for the same reason end_user and builder are: a builder's thumbs-down is a "
          "bug report, a customer's is a satisfaction signal, and averaging them produces a "
          "number that answers neither question.",
          1090, 294, 1180, 110, parent="fb")

    return g.render("Observability", "observability")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
