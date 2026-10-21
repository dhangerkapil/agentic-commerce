# Human feedback

Everything else these agents record, they record about themselves. This is the one place
a *person* writes into the system's own account of how it is doing — a traveller clicking
thumbs-down, a reviewer annotating a trace in the Foundry portal — and it is the only
signal here that is expensive to collect and impossible to regenerate. Everything else
can be re-run.

It implements two Microsoft Foundry observability features against one event shape:

* [Annotate traces with human feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-annotations)
* [Log end user feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/log-end-user-feedback)

---

## The point is not the dashboard

A satisfaction chart nobody acts on is a more expensive way of not knowing. Each of the
five stages downstream of *observe* consumes this signal directly:

| Stage | How |
|---|---|
| **Evaluation** | `feedback.regressions()` turns every thumbs-down into a dataset row *with the turn that produced it*, so the next run replays the exact turns real people disliked rather than the turns whoever wrote the fixture imagined |
| **Continuous evaluation** | a scheduled judge re-scores those same turns, emitting the *same* `gen_ai.evaluation.result` shape with `actor="automated"` |
| **Optimization** | the satisfaction rate is a row in `kpi.COMPARED`, so a prompt change that improves tool success and annoys people cannot be reported as a win |
| **Insights** | `feedback.summary()` splits by source, by metric and by prompt variant |
| **Prioritisation** | `feedback.priorities()` ranks failures by the tool that ran during them |

---

## What people are asked

A question, not a label — *"Was this helpful?"* gets an answer, *"Feedback"* gets a
shrug.

| Solution | Metric | Scale | Question | Scope |
|---|---|---|---|---|
| Travel | `task_completion` | boolean | "Did that get you what you needed?" | turn |
| Travel | `itinerary_quality` | likert5 | "How good is this trip plan?" | **session** |
| Shopping | `task_completion` | boolean | "Did that get you what you needed?" | turn |
| Shopping | `recommendation_quality` | likert5 | "How useful was the shopping advice?" | **session** |

`boolean` is `0.0`/`1.0` with a threshold of `1.0`; `likert5` is `1.0`–`5.0` with a
threshold of `3.0`. Both are Foundry's defaults and are kept rather than tuned — *a
threshold nobody else shares is a number that has to be explained every time it is
quoted*. Every Foundry project is preseeded with the boolean template against the name
`task_completion`, so those annotations are readable in the portal with no setup.

### The two metrics are scoped differently, on purpose

`task_completion` judges one turn. `itinerary_quality` / `recommendation_quality` judges
the whole session, once, at the end — because no single turn produces an itinerary. The
destination is chosen in one turn, flights compared in the next, the budget reconciled
three turns later. Asking "was that reply good" after each measures conversational
politeness; asking once about the trip measures whether the traveller got a trip they
want.

The consequence is a **denominator, not a filter**. In `06-annotation-coverage.kql`,
human coverage is turns-with-any-annotation over turns, so a session that produced
exactly one quality rating reads as low turn coverage and that is not a defect. `01` and
`05` group by metric name for the same reason: the two metrics have different natural
sample sizes, and averaging across them lets a chatty session outvote a considered
rating.

---

## The event

One `customEvents` row named `gen_ai.evaluation.result`, emitted **inside the annotated
turn's trace context** so it correlates to the turn it judges.

| Attribute | Notes |
|---|---|
| `gen_ai.evaluation.name` | the metric |
| `gen_ai.evaluation.score.value` / `.label` | the score, and `pass`/`fail` against the threshold |
| `gen_ai.evaluation.explanation` | the annotator's words, already sanitised |
| `microsoft.gen_ai.evaluation.actor.type` | `human` or `automated` |
| `microsoft.gen_ai.human_evaluation.source` | `end_user` or `builder` — **present only when the actor is human** |
| `internal_properties` | JSON: scale type, min, max, threshold, desirable direction, agent version |
| `microsoft.gen_ai.evaluation.tags.*` | `prompt_variant`, `execution_mode`, and `judge` on automated scores |
| `ac.solution` | the isolation dimension |
| `operation_Id` / `operation_ParentId` | the annotated turn's trace and root span |

### Two properties are load-bearing and easy to break

**Automated scores carry no `human_evaluation.source`.** The judge emits the same event
so the two are directly comparable, but omitting the source attribute is what keeps it
out of the portal's human-feedback filters and out of every satisfaction number derived
from them.

> A judge counted as a customer is a model marking its own homework.

**Annotations append; they never overwrite.** A trace accumulates a history. Queries
that count satisfaction take the latest judgement per trace and metric (`arg_max`)
rather than counting rows — otherwise one reviewer who changed their mind votes twice.

---

## Builder and end user are kept apart

`end_user` is a person using the product. `builder` is a reviewer working in a Microsoft
observability surface. They answer different questions — a builder's thumbs-down is a
bug report, a traveller's is a satisfaction signal — and averaging them produces a
number that is neither. `feedback.summary()` splits on it and the KQL pack splits on it.

---

## What is trusted, and what is not

The score and the metric come from the client; both are checked against closed sets. The
**trace and span being annotated do not come from the client** — they are resolved from
this process's own telemetry, so a caller can annotate a turn it was served and nothing
else. Without that, feedback is a write primitive pointed at arbitrary traces.

"A turn it was served" was not tight enough on its own, and the gap is worth stating
because it is the shape these defects usually take. The turn id is the only identifier
in a feedback body; the lookup behind it resolved *anyone's* turn from that id. Every
read route was already owner-scoped, so one shopper could not see another's turn — and
could still annotate it, because the write went through a different function. Invisible
and writable is worse than either alone. `telemetry.turn_trace_ids` now requires an
owner and matches on it, and a foreign turn is answered exactly like a turn that has
aged out of the window: no ids, `correlated: false`, the rating recorded against the
caller's own id. Identical on purpose — a distinct refusal would confirm the guessed id
exists. `test_identity.py` holds it, with the unscoped lookup put back to prove the test
fails without the fix.

The free-text comment is treated as hostile input on the way in, because it is written
to a telemetry attribute that an operator reads and that the continuous-evaluation judge
may later be shown. A comment that fails the scan is sanitised and the event
`feedback_sanitised` is recorded — the judgement is kept, the payload is not.

### The identity that is deliberately absent

`enduser.id` — the signed-in identity — is never set. The attribute exists and Foundry
accepts it. The reason it is left empty:

> the traveller id here is also the Cosmos partition key, so writing it into an events
> table would put an identifier with data-access meaning into a surface with different
> retention and a much wider audience.

A pseudonymous id is written instead, which is enough to count distinct annotators —
the only question the satisfaction numbers ask of it.

---

## Is the judge worth trusting?

`feedback.agreement()` answers it, and it is the number that *licenses* continuous
evaluation at all:

> A judge that agrees with people 92% of the time can be left to score the other
> thousand turns nobody rated; one that agrees 55% of the time is generating confident
> noise, and the honest response is to say so rather than to publish its scores beside
> theirs.

Only turns carrying **both** a human and a machine score are counted, and the count is
printed next to the rate — *agreement over nine turns is an anecdote*. Below twenty
paired scores the result carries `"too few paired scores to draw a conclusion"` rather
than a bare percentage. `04-human-vs-judge-agreement.kql` is the production view of the
same comparison.

---

## What to fix first

`feedback.priorities()` groups rejected turns by the tools that ran during them, and is
careful about what it is claiming:

> A ranked list of *suspects*, not causes. The claim is only that these tool paths are
> over-represented among turns people disliked — a tool that ran in nine of the ten
> rejected turns and in most of the accepted ones as well is a coincidence, so the
> accepted-turn rate is printed alongside.

It also intersects both sets with the turns the event stream actually contains, because
an annotation can name a turn from another run. Such a turn contributes nothing to the
numerator while still counting in the denominator, which understates the accepted share
and so *overstates* the key the table is sorted by. Naming the direction of a known bias
is the difference between a caveat and a disclaimer.

---

## Storage

Annotations go to a dedicated Cosmos container, `annotations`, separate from the local
event log rather than derived from it — the JSONL is bounded by whatever one process
wrote and disappears with the container.

They are also written to the local log, so `feedback.py`, `kpi.py`, `judge.py` and the
evaluation harness all work with no Log Analytics workspace, no ingestion delay and no
RBAC on either.

```bash
python scripts/annotate.py --help     # annotate a finished turn from the command line
```

---

## Related

* [Observability](03-observability.md) — the KQL pack and the two corrections to the published samples
* [Evaluation](04-evaluation.md) — what the automated grader can and cannot see
* [KPIs and ROI](07-kpis-and-roi.md) — why satisfaction is reported with a response rate rather than as a headline
