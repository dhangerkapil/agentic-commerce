# KQL pack — human feedback and continuous evaluation

Kusto queries against the Application Insights component this solution exports to. They
read the trace annotations described in
[Annotate traces with human feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-annotations)
and [Log end user feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/log-end-user-feedback),
which is the same signal the Shopping Concierge writes when a shopper answers *"Did that
get you what you needed?"* in the UI, when a reviewer annotates a trace in the Foundry
portal, and when the continuous-evaluation judge scores a finished turn.

**Where to run them.** Application Insights → *Logs*, or the Foundry portal's tracing
view. Paste one file at a time; each is self-contained, with its own `let` header, so
nothing has to be assembled from two places.

## The queries

| File | Answers |
| --- | --- |
| `00-telemetry-isolation.kql` | Is this solution actually separable from the others sharing the component? **Run this first.** |
| `01-pass-rate-by-eval-type.kql` | Of the judgements people left, what share passed? |
| `02-feedback-by-source-and-day.kql` | Is satisfaction moving, split by builder vs end user? |
| `03-negative-feedback-drilldown.kql` | Every failing judgement, with trace ids to click through. The working queue. |
| `04-human-vs-judge-agreement.kql` | Is the automated judge worth trusting? |
| `05-satisfaction-by-prompt-variant.kql` | Did the optimized prompt make people happier? The before/after. |
| `06-annotation-coverage.kql` | What fraction of turns was judged at all? The denominator behind every rate above. |

Read them in that order the first time. Each one qualifies the one before it: a pass
rate means nothing until you know the coverage it was computed over, and a comparison
between prompt variants means nothing until you know both samples are real.

## What gets emitted

One `customEvents` row per annotation, named `gen_ai.evaluation.result`.

| Attribute | Notes |
| --- | --- |
| `gen_ai.evaluation.name` | `task_completion` (binary) or `recommendation_quality` (likert5) |
| `gen_ai.evaluation.score.value` / `.label` | `0.0`/`1.0` or `1.0`–`5.0`; `pass`/`fail` |
| `gen_ai.evaluation.explanation` | The annotator's words, already sanitised |
| `microsoft.gen_ai.evaluation.actor.type` | `human` or `automated` |
| `microsoft.gen_ai.human_evaluation.source` | `end_user` or `builder` — **present only when the actor is human** |
| `internal_properties` | JSON string: scale type, min, max, threshold, desirable direction, agent version |
| `microsoft.gen_ai.evaluation.tags.*` | `prompt_variant`, `execution_mode`, and `judge` on automated scores |
| `ac.solution` | Isolation dimension 2 |
| `operation_Id` / `operation_ParentId` | The annotated turn's trace and root span |

Two properties of this shape are load-bearing and easy to break:

**Automated scores carry no `human_evaluation.source`.** The judge emits the same event
so the two are directly comparable, but omitting the source attribute is what keeps it
out of the portal's human-feedback filters and out of every satisfaction number derived
from them. A judge counted as a customer is a model marking its own homework.

**Annotations append; they never overwrite.** A trace accumulates a history. Queries
that count satisfaction therefore take the latest judgement per trace and metric
(`arg_max`) rather than counting rows — otherwise one reviewer who changed their mind
votes twice.

## The two metrics are scoped differently, and the queries respect it

`task_completion` judges one turn: did the shopper get what they asked for this time.
`recommendation_quality` judges the advice, once, at the end of a session — because no
single turn produces a recommendation. A need is stated in one turn, options compared in
the next, a constraint applied three turns later. Asking "was that reply good" after each
of those measures conversational politeness; asking about the advice once measures
whether the shopper was steered somewhere they wanted to go.

The consequence for these queries is a denominator, not a filter. In
`06-annotation-coverage.kql`, human coverage is turns-with-any-annotation over turns, so
a session that produced exactly one advice rating reads as low turn coverage and is not
a defect. `01` and `05` group by `EvalName` for the same reason: the two metrics have
different natural sample sizes and averaging across them would let a chatty session
outvote a considered rating.

## Two deliberate divergences from the published samples

Both Learn samples were followed except where they do not work against this pipeline.
The corrections are repeated in comments at the point of use in each file.

**1. `gen_ai.evaluation.name`, not `task_completion`.** The samples on the
trace-annotations page read `customDimensions["task_completion"]` — a lookup for a
dimension *named* `task_completion`. No such dimension exists: the attribute is
`gen_ai.evaluation.name` and `task_completion` is one of its *values*. Left as
published, the column is empty on every row and the `summarize` collapses two different
metrics into one group. The sample on the log-end-user-feedback page uses the correct
key; this pack follows that one.

**2. `operation_Id`, not `customDimensions["trace_id"]`.** The Azure Monitor OTel
exporter maps a log record's trace context onto the `operation_Id` and
`operation_ParentId` **columns**; it does not copy them into `customDimensions`. The
sample's key is empty on every row, which reads as *annotations are not correlated to
traces* when in fact they are. `operation_Id` is also indexed and is what joins to
`dependencies`, `requests` and `traces`.

## Telemetry isolation

The component is shared. Three dimensions separate this solution's records:

| # | Dimension | Value | Set by |
| --- | --- | --- | --- |
| 1 | `cloud_RoleName` | `shopping-concierge-agent` | `OTEL_SERVICE_NAME`, via the OTel `Resource` |
| 2 | `customDimensions["ac.solution"]` | `shopping` | the application, on every span and annotation |
| 3 | `application_Version` | starts `ac-shopping@` | OTel `SERVICE_VERSION` |

The queries filter on **dimension 2** and treat the other two as things to check rather
than filter by, because each fails differently: a role name is reusable by anyone, an
application attribute is missing if instrumentation never initialised, and only the
version prefix distinguishes today's build from yesterday's. `00-telemetry-isolation.kql`
crosses all three instead of ANDing them — ANDed, a disagreement between the dimensions
returns an empty result that looks exactly like *no traffic*.

Dimension 1 is also the one to be careful with: role names in this component are not
prefix-unique, so an exact match is safe and `startswith` is not. `00` says more.

## You do not need Application Insights to evaluate

Every annotation is also written to the local JSONL event log, and `feedback.py`,
`kpi.py` and `judge.py` all read from there. That is why the evaluation harness, the KPI
drawer and the judge run offline, in CI, and on a laptop with no Azure role assignment —
and why an ingestion delay never blocks a result. This pack is the production view of
the same signal: across machines, across deployments, and over a retention window longer
than a local file.
