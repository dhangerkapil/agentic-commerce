# Observability

For the optional Decision-1 path, see [its integration plan](11-decision1-multi-agent-plan.md).
It emits `decision_made`, `agent_delegated`, refusal/abstention events and separate
`decision_*` model purposes. Choice probability and top-two margin are computed from
the response distribution, not the provider's `confidence`. Candidate scores retain
their candidate ID and scale maximum. Missing usage is unknown, not a zero-token call.
These fields are retained in the owner/session activity snapshot, not a transcript.

Two applications write to one Application Insights component, alongside other people's
workloads. Everything below follows from that: the instrumentation has to be rich enough
to answer a question and separable enough that the answer is about *this* application.

![Observability](../architectures/img/07-observability.png)

---

## What is emitted

`telemetry.py` binds a session context — session id, user id, turn id, trace id, span id
— for the duration of a turn, and everything emitted inside it inherits that context.

| Emitter | Records |
|---|---|
| `stage(name)` | one lifecycle stage; duration, and failure as a span status |
| `tool_call(name, args)` | one tool execution; yields a mutable dict the caller fills with the outcome |
| `record_model_call(...)` | tokens, latency and estimated cost for one model call |
| `guardrail_event(name, action=…)` | a security control firing |
| `business_event(name, …)` | a funnel event — `session_started`, `itinerary_created`, `booking_completed` |
| `human_evaluation(...)` | one annotation on a finished turn |

So a single turn produces a span tree, a token and cost record per model call, a record
per tool call, a record per guardrail that fired, and whatever business events the turn
earned. Latency, retries and failures fall out of the spans rather than being counted
separately.

**Traces contain no message text.** What a trace holds is ids, names, durations, token
counts, statuses and guardrail names — enough to find a problem, not enough to leak a
conversation. Text lives in the evaluation harness, which has consent to hold it because
it created it. This is why `judge.py` grades from traces without needing the reply: the
constraint came first and the design followed it.

---

## Everything is written twice

Every event goes to Application Insights **and** to a local append-only JSONL log.

That is not a fallback. `feedback.py`, `kpi.py` and `judge.py` all read the local log,
which is why the evaluation harness, the KPI drawer and the judge run offline, in CI,
and on a laptop with no Azure role assignment — and why an ingestion delay never blocks
a result. Application Insights is the production view of the same signal: across
machines, across deployments, and over a longer retention window.

---

## Three dimensions of isolation

The component is shared, so a filter has to be right for the number above it to mean
anything.

| # | Dimension | Travel | Shopping | Set by |
|---|---|---|---|---|
| 1 | `cloud_RoleName` | `travel-concierge-agent` | `shopping-concierge-agent` | `OTEL_SERVICE_NAME` via the OTel `Resource` |
| 2 | `customDimensions["ac.solution"]` | `travel` | `shopping` | the application, on every span and annotation |
| 3 | `application_Version` | starts `ac-travel@` | starts `ac-shopping@` | OTel `SERVICE_VERSION` |

**Queries filter on dimension 2.** The other two are things to *check*, not to filter
by, because each fails differently: a role name is reusable by anyone, an application
attribute is missing if instrumentation never initialised, and only the version prefix
distinguishes today's build from yesterday's.

`00-telemetry-isolation.kql` crosses all three rather than ANDing them. ANDed, a
disagreement between the dimensions returns an empty result — which looks exactly like
*no traffic*, and would be read as "nothing is running" when the truth is "your
instrumentation disagrees with itself".

> ### The sharp edge
>
> Role names in this component are **not prefix-unique**. Match them exactly; never use
> `startswith`. A `startswith` filter on one of these names also matches a different
> workload's, and the resulting numbers are a blend of two applications with nothing in
> the output to say so.

---

## The KQL pack

Seven queries ship with each solution under `evaluations/kql/`. Each is self-contained
with its own `let` header, so nothing has to be assembled from two places.

| File | Answers |
|---|---|
| `00-telemetry-isolation.kql` | Is this solution actually separable from the others sharing the component? **Run first.** |
| `01-pass-rate-by-eval-type.kql` | Of the judgements people left, what share passed? |
| `02-feedback-by-source-and-day.kql` | Is satisfaction moving, split by builder vs end user? |
| `03-negative-feedback-drilldown.kql` | Every failing judgement, with trace ids to click through. The working queue. |
| `04-human-vs-judge-agreement.kql` | Is the automated judge worth trusting? |
| `05-satisfaction-by-prompt-variant.kql` | Did the optimized prompt make people happier? |
| `06-annotation-coverage.kql` | What fraction of turns was judged at all? The denominator behind every rate above. |

Read them in that order the first time. Each qualifies the one before it: **a pass rate
means nothing until you know the coverage it was computed over**, and a comparison
between prompt variants means nothing until you know both samples are real.

---

## Two corrections to the published samples

Both Microsoft Learn samples were followed except where they do not work against this
pipeline. Each correction is repeated as a comment at its point of use.

**1. `gen_ai.evaluation.name`, not `task_completion`.** The
[trace-annotations](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-annotations)
sample reads `customDimensions["task_completion"]` — a lookup for a dimension *named*
`task_completion`. No such dimension exists: the attribute is `gen_ai.evaluation.name`
and `task_completion` is one of its *values*. Left as published, the column is empty on
every row and the `summarize` silently collapses two different metrics into one group.
The [log-end-user-feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/log-end-user-feedback)
sample uses the correct key; this pack follows that one.

**2. `operation_Id`, not `customDimensions["trace_id"]`.** The Azure Monitor OTel
exporter maps a log record's trace context onto the `operation_Id` and
`operation_ParentId` **columns**; it does not copy them into `customDimensions`. The
sample's key is empty on every row, which reads as *annotations are not correlated to
traces* when in fact they are. `operation_Id` is also indexed, and is what joins to
`dependencies`, `requests` and `traces`.

Both are the same class of bug: a query that returns rows, looks healthy, and answers a
different question than the one asked.

---

## Cost is instrumented, not estimated afterwards

`record_model_call` carries prompt tokens, completion tokens and an estimated cost per
call, so cost is attributable to a turn, a session, a tool path and a prompt variant
rather than arriving as one monthly figure.

That attribution is what makes the optimization argument honest. A prompt change that
raises task success and quadruples inference cost has to be judged on **cost per
successful transaction**, and you cannot compute that ratio from a bill. See
[Optimization](06-optimization.md), where exactly that case appears, and
[KPIs and ROI](07-kpis-and-roi.md).

---

## Related

* [The agentic lifecycle](02-agentic-lifecycle.md) — where in a turn each span is emitted
* [Evaluation](04-evaluation.md) — what the harness sees that a trace cannot
* [Human feedback](05-human-feedback.md) — the annotation event shape in full
* [`architectures/07-observability.md`](../architectures/07-observability.md) — the diagram and its component list
