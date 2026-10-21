# Observability

Both solutions emit OpenTelemetry to **one shared Application Insights component** —
the one already attached to the Microsoft Foundry project, alongside the root
application and every other agent in that project. Sharing is not a compromise here:
it is what makes the platform's own features work, because Foundry Evaluations,
Agent Insights and continuous monitoring all read the *project's* Application
Insights. Emitting somewhere private would produce a parallel universe with better
hygiene and none of the tooling.

The engineering work is therefore all in **separability**.

The local Decision-1 extension adds `input_screening`, `tool_screening` and
`response_quality` numerical activity. Safety is displayed as safe-use probability;
groundedness/helpfulness use a 0-4 quality scale, distinct from candidate fit and
human feedback. A batched request emits separate question events but only one
usage/cost record. Allowed, observed and blocked outcomes remain distinct.
`decision_reconciliation_required` reports failure after a completed write without
implying rollback. These events are locally verified; cloud evaluation and generated
insight acceptance remain [pending](../docs/12-decision1-rollout-and-evaluation.md).

---

## The three isolation dimensions

Contract §4. All three are asserted by a configuration test; none is optional.

![Telemetry isolation, build stamp, span tree, attribute set and the feedback event](img/07-observability.png)

<sub>Source: [`drawio/07-observability.drawio`](drawio/07-observability.drawio)
· [SVG](img/07-observability.svg)</sub>

The view is six panels. Top left is the isolation scheme: one shared component
holding every workload's spans, the three dimensions that cut it, and the KQL that
uses all three. Top right is the build stamp, and what it does not do. The left
column continues with the span tree for a single turn and then what is measured; the
right column is the full attribute set and the four traps that make it load-bearing.
Across the bottom is the human-feedback event, which is the one signal here that is
not a span. Each panel is expanded in prose below.

```kusto
dependencies
| where customDimensions['ac.solution'] == 'travel'       // 2. explicit span attribute
| where application_Version startswith 'ac-travel@'       // 3. build stamp
// 1. cloud_RoleName is crossed against these, never ANDed into the filter — see below
```

### Three dimensions, and only one of them is a filter

**`ac.solution` is the one every query in the pack filters on.** It is an exact match
on a value this application sets itself, on every span — including the spans the agent
framework opens that this code never touches. `infra/main.bicep` says so in a comment
sitting next to the variable easiest to mistake for the filter: *"`ac.solution` is the
dimension every query filters on."*

**`cloud_RoleName` is a cross-check, and never a prefix match.**
`00-telemetry-isolation.kql` is blunt about it: at least one workload in this component
exports under a role name that is a *strict prefix* of another's, so
`cloud_RoleName startswith "…"` quietly sweeps in a workload that merely shares a naming
stem — and the result looks like ordinary traffic rather than like a broken filter. It is
also structurally blind to a Foundry-hosted *prompt* agent, which runs inside Foundry's
own process and reports `responsesapi`, a platform role name every prompt agent in the
project shares.

**`application_Version` is the only one that tells yesterday's build from today's**,
which is exactly the comparison an optimization run needs. Application Insights keeps
every span forever, so a check scoped only by time reports a failure that no longer
exists — and a check that cries wolf after every deploy is a check people learn to skip.

**The isolation query crosses all three; it does not AND them.** That is deliberate, and
the query says why: ANDed into a filter, a disagreement between two dimensions becomes an
empty result set that reads as *no traffic*. Crossed, the same disagreement is a visible
row — one solution appearing under two role names, or two solutions under one.

> *Corrected, twice.* This page and the diagram first gave dimension 1 as
> `travel-concierge-agent`, which is the *agent* name; `OTEL_SERVICE_NAME` deploys as
> `travel-concierge-api`. Both are real strings, which is why the diagram gate never
> caught it — it checks that an identifier exists somewhere in the code, not that it is
> the right one for the field. Fixing the value then exposed the larger problem:
> `config.py` also defaulted the name to `-agent`, so the same solution reported one role
> name on a laptop and another once deployed — the exact condition the isolation query
> defines as broken isolation. The default is now aligned to the deployed value, and
> `test_the_role_name_default_matches_what_is_deployed` pins the two files to each other
> rather than to a literal. Separately, the copyable query above used to lead with the
> role name and AND all three dimensions, which is the one shape the shipped pack
> explicitly tells you not to write.

### The build stamp, and the part of it that does not work

```
ac-travel@hosted-dev
^^^^^^^^^ ^^^^^^ ^^^
solution  AC_ENV AC_BUILD
```

`config.py` composes it as `f"ac-{solution}@{environment}-{build_stamp}"`. Three
parts, and only two of them earn their place:

- **`ac-travel@` / `ac-shopping@`** — satisfies contract §4 dimension 3 exactly as
  written. `startswith` is the intended operator.
- **`hosted` / `local`** — `AC_ENV`, set to `hosted` by the container template and
  defaulting to `local` everywhere else. It separates a laptop smoke run from
  container traffic, which nothing else does: both emit under the same
  `cloud_RoleName`, and `cloud_RoleInstance` is a GUID in both cases. Defaulting to
  `local` is deliberate — a manifest that forgets should **under-claim**, because
  "this is production traffic" is the assertion that misleads.
- **`AC_BUILD`** — **declared, not derived, and that is a real weakness.** It is a
  plain environment variable, defaulted to `dev` in `config.py` and again as
  `param buildStamp string = 'dev'` in the Bicep, so two different images both ship as
  `ac-travel@hosted-dev` unless somebody remembers to set it. The one thing that then
  cannot be trusted is the comparison an optimization run exists to make.

> *Corrected.* This page and the diagram previously described the third part as a
> `sha256[:12]` over `main.py`, the instruction files and the skill bodies, and argued
> at length that deriving it was what stopped "the first person who edits a prompt and
> forgets" from corrupting the comparison. No such hash exists, there are no skill
> bodies, and the failure mode the text claimed credit for avoiding is the one that is
> present. Hashing the instruction files and `host.py` at build time would fix it. It
> is about ten lines and it is not done.

---

## The span tree for one turn

Eleven spans under one `POST /api/chat` server span. **There are exactly four stages,
identical in both solutions** — `intent`, `planning`, `orchestration`, `response` —
and `stage(name)` opens them as `ac.{name}`:

```
POST /api/chat                          server span, from the ASGI instrumentation
└─ ac.orchestration                     the whole turn; telemetry.bind_trace(span)
   ├─ ac.intent                         input checks and turn signals
   ├─ ac.planning                       wraps the agent run
   │  ├─ chat {deployment}              opened by the agent framework
   │  ├─ execute_tool search_hotels     gen_ai.tool.name, gen_ai.operation.name
   │  ├─ chat {deployment}              continuation, with the tool result in context
   │  ├─ execute_tool add_to_itinerary  ac.tool.status, ac.tool.{key}
   │  │  └─ Cosmos upsert               from the Azure SDK, partition /userId
   │  └─ execute_tool request_booking   ac.guardrail.action = quoted
   └─ ac.response                       the answer, the attachments, the turn boundary
```

Three things in that shape matter and are easy to get wrong:

1. **`ac.planning` is one span, however many model calls it takes.** A tool-calling
   turn is routinely four or five round trips; they are `chat` spans *inside* the
   stage, not stages of their own. Latency attribution reads `ac.duration_ms` on the
   stage and on each tool, which is what distinguishes a slow model from a slow tool.
2. **`ac.orchestration` is the annotation target.** `planner.py` calls
   `telemetry.bind_trace(span)` on it, and that is the trace and span id a rating
   arriving minutes later gets correlated to. Everything else in `telemetry` reads the
   *current* span, which is useless by the time feedback arrives.
3. **`ac.orchestration` is also the turn denominator.**
   `evaluations/kql/06-annotation-coverage.kql` counts turns by
   `name == "ac.orchestration"`, because it is the one span that wraps exactly one
   turn and exactly one of them.

The four stage names are a published interface — a saved query, an alert rule and this
page all name them — but `stage()` composes them from an f-string, so no literal
`ac.planning` exists anywhere to grep for. They are pinned by
`test_every_stage_name_a_saved_query_depends_on` in both suites, and the diagram gate
allows them through a conditional entry that itself fails if `stage()` stops composing
names that way.

> *Corrected, twice.* This page previously described thirteen spans under a
> `POST /responses` server span, "covering a planning turn, one delegation into a
> sub-agent, a toolbox retrieval over MCP, an in-container write to Cosmos DB, a token
> mint and the final answer". That is the root application's span tree: there are no
> sub-agents and no `invoke_agent` span here, and the route for the lane shown above is
> `/api/chat`.
>
> The first correction then over-reached. It went on to say there was "no toolbox and no
> MCP hop", which was true when written and stopped being true when `ac-travel-tools`
> and `ac-shopping-tools` were published. There is now one MCP session per process,
> opened while the agent is constructed, and a call across it appears in the trace like
> any other tool call. What has never existed here is the *delegation* span — one agent
> invoking another — and that is the claim this note is really making.

---

## Why a span processor and not constructor arguments

`id=` and `name=` on an `Agent` reach the framework's own spans and nothing underneath
them. `chat` spans, `execute_tool` spans and the Azure SDK's Cosmos spans are all
created outside this code, and without a processor they would carry no solution
identity at all — which would make telemetry isolation dimension 2 a claim rather than
a property.

`SolutionSpanProcessor` is registered on the tracer provider. Three constraints on it,
all sharp, all learned the expensive way:

1. **`on_start` is the only writable hook.** OpenTelemetry freezes attributes at
   `on_end` and drops later writes with a warning. Everything must be stamped at span
   creation.
2. **Register it *after* `configure_azure_monitor`.** Registering before attaches the
   processor to the no-op default provider and does nothing at all, with no error —
   spans still export, simply without the attributes. That looks exactly like the bug
   being fixed.
3. **Subclass the SDK's `SpanProcessor` rather than duck-typing it.**
   `MultiSpanProcessor` also calls a *private* `_on_ending` on each child, and a
   processor without it raises `AttributeError` from inside `span.end()` — a 500 on
   every request that opens a span. It only happens with a real exporter installed, so
   the entire test suite passes and the first sign of it is a configured server
   failing every turn.

### The attribute set

| Attribute | On | Set by | Why |
|---|---|---|---|
| `ac.solution` | every span | `SolutionSpanProcessor` | Isolation dimension 2 |
| `ac.session_id` | every span | `SolutionSpanProcessor` | Groups a conversation |
| `ac.turn_id` | every span | `SolutionSpanProcessor` | Groups one turn — the key that works |
| `gen_ai.agent.name` | every span | `SolutionSpanProcessor` | What the portal groups by |
| `gen_ai.agent.id` | every span | `SolutionSpanProcessor` | The canonical `name:version` |
| `ac.agent`, `ac.env` | spans this project opens | `_stamp` | Which agent; laptop vs container |
| `ac.prompt_variant` | spans this project opens | `_stamp` | Which A/B arm produced the turn |
| `gen_ai.conversation.id` | spans this project opens | `_stamp` | The conventional name, for the portal |
| `ac.stage` | stage and tool spans | `stage`, `tool_call` | The four stage names — and `tool_execution` |
| `ac.duration_ms` | stage and tool spans | `stage`, `tool_call` | Measured, not subtracted from timestamps |
| `ac.{kwarg}` | stage spans | `stage` | Every keyword passed in: `mode` on orchestration, `model` on planning |
| `gen_ai.tool.name` | tool spans | `tool_call` | Which tool ran |
| `gen_ai.operation.name` | tool spans | `tool_call` | Always `execute_tool` |
| `gen_ai.tool.arguments` | tool spans | `tool_call` | JSON, capped at 4000 — only when `record_content` is on |
| `ac.tool.status` | tool spans | `tool_call` | The **tool's own** outcome, not a transport status |
| `ac.tool.{key}` | tool spans | `tool_call` | Every scalar in the tool's result, so a claim is queryable |
| `ac.guardrail`, `ac.guardrail.action` | any span, at the point of refusal | `guardrail_event` | `quoted`, `committed`, `blocked`, `confirmation_rejected` |
| `gen_ai.request.model` | whichever span is current | `record_model_call` | Which deployment answered |
| `gen_ai.usage.input_tokens` / `output_tokens` | whichever span is current | `record_model_call` | The only true token source in the system |
| `ac.cost_usd_estimated` | whichever span is current | `record_model_call` | Tokens × the configured rate — an upper bound, labelled |
| `ac.model.retries` | whichever span is current | `record_model_call` | How many attempts the call took |

> *Corrected.* Seven rows here used to describe attributes nothing sets:
> `ac.delegated_to`, `ac.user_intent`, `ac.delegation_tool_calls`, `ac.model_primary`
> and its two siblings, `ac.rate_limited` and `ac.throttle_scope` — all of them the root
> application's. Three more were near-misses for real names: `ac.conversation_id` for
> `ac.session_id`, `ac.tool.surface` for `ac.tool.status`, `ac.gate.outcome` for
> `ac.guardrail.action`. Meanwhile twelve attributes that are set on every turn,
> including the whole cost ledger, were absent from the table.

### `gen_ai.agent.version` is not on a single span

It is set in exactly one place: the `internal_properties` JSON of the human-feedback
event below, from `AC_AGENT_VERSION` — which neither template sets, so today it is the
empty string. Two KQL queries read it
([`03-negative-feedback-drilldown.kql`](../travel-concierge/evaluations/kql/03-negative-feedback-drilldown.kql),
[`05-satisfaction-by-prompt-variant.kql`](../travel-concierge/evaluations/kql/05-satisfaction-by-prompt-variant.kql))
and will group every annotation under one blank version.

That is the real trap and it is a small one: the queries do not error and do not return
zero rows, they return a single bucket that looks like a finding. Until a release
process sets the variable, `application_Version` is the field that separates builds,
and it is on every span.

> *Corrected.* This section used to claim the version was on every span, was
> "load-bearing", and that a trace-based evaluation selects its input with an
> `agent_filter` that is a name-and-version pair — quoting an error message to prove it.
> `agent_filter` appears nowhere in either solution. The quoted error was never produced
> by this code.

### Conversation id: use `ac.turn_id` and `ac.session_id`

`gen_ai.conversation.id` is set as well, because it is the conventional name and the
portal reads it. It **cannot be relied on for grouping.** A span processor can only
write at `on_start`, and the agent framework writes that same attribute later in the
span's life. Last writer wins and it is not us, so the value is ours on the spans this
project opens and the framework's on the rest.

The consequence is not noise, it is a wrong number that looks right: `summarize by
conversation` over spans that mostly lack our key does not error and does not return
zero rows — it buckets them under the empty string and reports one conversation. Mean
tokens per conversation then comes out wrong by the conversation count and reads as a
plausible, expensive-looking figure.

`ac.session_id` and `ac.turn_id` exist for that reason. They are names the framework
has no opinion about, and they are correct on 100% of spans.

---

## Sampling: keep everything

```python
sampling_ratio = 1.0
```

This is **not** the default, and omitting it is not "the default, which is fine."
With neither `sampling` nor `sampling_ratio` set, `azure-monitor-opentelemetry` falls
back to a rate-limited sampler at a few spans per second — and one orchestrated turn
emits the server span, four stages, a `chat` span per model call and an `execute_tool`
span per tool, well inside a second.

What that costs is not throughput, it is **truth**. The sampler drops whole spans and
marks survivors with an `itemCount`, so portal aggregates stay roughly right while
individual traces lose their *parent*. Everything downstream joins on those parents —
the trace-based evaluations, the conversion funnel, the ROI ledger. A sampler that
silently removes a majority of parents does not make the numbers noisy; it makes them
wrong in a direction that reads as a failing agent.

---

## Token usage: collected in middleware, or every turn prices at zero

`record_model_call` writes onto whichever span is current, and the calls that matter
are the ones **inside** the tool-calling loop: one turn is routinely four or five model
calls, so instrumenting only the outer one under-reports cost by most of it. That is
why it is a `ChatMiddleware` and not a wrapper around the agent.

Two ways it silently returns zero, both of which happened:

- **The framework declines middleware it cannot classify.** It classifies by the
  annotation on the first parameter or by an explicit base class, treats anything else
  as agent-level middleware, and the chat client then refuses it — with a warning at
  INFO, not an error. A duck-typed class installs cleanly and never executes.
  `TelemetryMiddleware` subclasses `ChatMiddleware` for that reason alone.
- **`usage_details` is a `dict`.** `getattr` on a dict returns the method or nothing,
  never the entry, so attribute access cannot succeed — and it fails the same way a
  missing provider field does: `0`. Both access styles are kept because both really
  occur; `test_agent.py` pins the two shapes seen in practice, so the next framework
  upgrade fails a test instead of quietly zeroing the ROI ledger.

One known imprecision, deliberately not folded into the rate: the input count includes
cached prompt tokens, which bill at a discount. On a tool-calling turn the cache hit is
routinely over 90%, so `ac.cost_usd_estimated` is an **upper bound**, and it is labelled
estimated everywhere it surfaces.

> *Corrected.* This section used to describe a token accumulator for sub-agent usage —
> a list mutated rather than reassigned, because `ContextVar.set()` inside a tool call
> does not propagate out — and a second consumer in the Responses reply's `usage` field.
> That was the pre-Decision single-agent baseline. The current optional composition
> has specialist agents, and numerical Decision usage must be distinguished from
> generative-model usage. The historical failures above do not prove current live
> aggregation, trace completeness or candidate acceptance.

---

## Human feedback closes the loop — and it is an event, not a span

The bottom panel of the view. A rating arrives on `POST /api/feedback`, long after the
turn's span ended, so there is no current span to attach it to. `telemetry.annotate()`
emits a **custom event** through the standard library's logging — which is the pipe
`configure_azure_monitor` attaches its OTel handler to — carrying
`microsoft.custom_event.name = "gen_ai.evaluation.result"` and the
`gen_ai.evaluation.*` family.

Correlation is done by hand: the turn's trace and span ids are carried back through the
API and re-entered around the emit, which is what makes the feedback clickable through
to the trace it is about. The span it re-enters is `ac.orchestration`, the one
`bind_trace()` recorded. When the ids cannot be parsed the event is **still emitted and
a warning is logged** — feedback on a turn whose identity this process no longer holds
is still a satisfaction data point, and dropping it would understate the signal while
silently correlating it would overstate how much of the signal is actionable.

Two properties worth stating on their own:

- **`microsoft.gen_ai.human_evaluation.source` is written only when the actor is
  `human`.** An automated re-score emitted with it set would be swept into the portal's
  human-feedback filters and into every satisfaction number derived from them — a model
  marking its own homework, counted as a customer.
- **`enduser.pseudo.id`, never `enduser.id`.** The shopper id is also the Cosmos
  partition key; writing it into an events table would put an identifier with
  data-access meaning into a surface with different retention and a much wider
  audience. A pseudonymous id is enough to count distinct annotators, which is the only
  question the satisfaction numbers ask of it.

Scores are validated before they are emitted: within the scale's range, and a whole
number. Foundry's scales are ordinal, so a 3.5 renders as neither three stars nor four
and aggregates into an average nobody can act on.

See [08 — evaluation and lifecycle](08-evaluation-and-lifecycle.md) for how these events
feed continuous evaluation and the optimization loop.

---

## What is measured

| Question | Signal |
|---|---|
| Is it working? | Turn success rate, `ac.guardrail.action` distribution, `ac.tool.status` other than `ok` |
| Is it fast? | End-to-end turn latency from the server span; `ac.duration_ms` per stage and per tool |
| Is it correct? | Trace-based evaluations against `ac-travel-quality` / `ac-shopping-quality` — [08](08-evaluation-and-lifecycle.md) |
| Is it grounded? | Did the answer cite a field present in the retrieval payload |
| What does it cost? | `gen_ai.usage.*` and `ac.cost_usd_estimated` per conversation |
| Is it recovering? | `ac.model.retries` |
| Which prompt? | `ac.prompt_variant` — the axis the optimization loop moves |
| Which build? | `application_Version` — every comparison is subtraction across a version boundary |
| What did people think? | The evaluation events above, split by actor |

**Alerting scopes on `ac.solution` and `application_Version`** — the solution and the
build — and cross-checks the role name rather than filtering on it. A rule scoped only
by `ac.solution` cannot tell this build from the last one; a rule scoped only by time
reports last week's fixed bug; and a rule that filters on `cloud_RoleName` is one prompt
agent, or one prefix collision, away from being quietly wrong.

### What is not measured, and should say so

- **Time to first token.** The streaming route (`POST /api/chat/stream`) exists and
  nothing times its first chunk.
- **Per-tool cost attribution.** `record_model_call` lands cost on whichever span is
  current, so it is per turn and not per tool. Answering "which tool loop is expensive"
  needs the cost written on the `execute_tool` span instead.

---

## What this shows and what it deliberately omits

**Shows:** the three-dimension isolation scheme on a shared component and why each
dimension is load-bearing, the real span tree with the four stages, the span processor
and its three sharp constraints, the complete attribute set with its setter, the
sampling decision, the two ways token collection silently returns zero, and the
human-feedback event with its correlation path.

**Omits:**

- **A separate Application Insights component per solution.** Rejected: it would
  disconnect both solutions from Foundry Evaluations, Agent Insights and continuous
  monitoring, which read the project's component.
- **Log Analytics queries, workbooks and dashboards.** Consumption-side artefacts, not
  architecture. The queries that ship live in `evaluations/kql/`.
- **Distributed tracing across a message bus.** There is no bus. Every span in the tree
  is in one synchronous request.
- **Log-based metrics, custom metrics and metric alerts on infrastructure.** The
  signals that matter here are span attributes, not host counters.
- **Tenant-specific identifiers.** No component name, resource group, project name or
  subscription id appears in the diagram or on this page. The queries above are portable
  as written; only the workspace they run against is site-specific.
