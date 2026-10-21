# Evaluation, feedback and the optimization loop

Both solutions run the same loop, with the same code and different datasets. It is
smaller than the loop the previous version of this document described, and every part of
it is executable.

The short version: **three things produce a verdict about a turn, none of them is a model
grading a model, and the one axis anything is optimized along is a prompt file.**

---

## The loop

![The operating loop, the three verdict producers, the 14 graded dimensions, the prompt-variant A/B with its measured result, and what an earlier version of this view drew](img/08-evaluation-and-lifecycle.png)

| Stage | What actually happens |
|---|---|
| **Build** | `azd provision` runs `infra/main.bicep`: a Container App, a registry, one user-assigned managed identity. `azd deploy` ships the image. There is no agent artifact to publish — `agent.py::build_agent` constructs the agent in-process and hands it local Python tools. |
| **Run** | FastAPI in the container. `POST /api/chat` opens `ac.orchestration`; `ac.intent`, `ac.planning` and `ac.response` run inside it, with one tool span per call hanging off planning. One model deployment is called. |
| **Observe** | OpenTelemetry to the project's Application Insights, sampling ratio `1.0`. Every span carries `ac.solution`, `ac.session_id`, `ac.turn_id` and the build stamp; model calls add token counts and `ac.cost_usd_estimated`. See [07-observability](07-observability.md). |
| **Evaluate** | `evaluations/harness.py`, `judge.py` and `scripts/annotate.py`. Below. |
| **Understand** | `feedback.agreement()` and `feedback.priorities()`. Below. |
| **Optimize** | Edit `instructions/optimized.md`. The A/B axis is `AC_PROMPT_VARIANT`. |
| **Measure** | Re-run the harness on both arms and diff per dimension, with the cost table open beside the quality table. |
| **Improve** | `scripts/annotate.py export` turns rejected turns into the next dataset. A person decides whether the optimized arm ships. |

---

## Three producers of a verdict

They are separated by **evidence**, not by seniority — by what each one is in a position
to see. That separation is the whole design, and it is why two of the three are
deterministic.

### `evaluations/harness.py` — executable evaluation

Drives the **real agent**. A case is a prompt plus what must be true after the turn; the
harness runs it end to end and grades the reply it actually got back. It is not a replay
and not a mock: if the agent has regressed, the harness finds out the same way a user
would.

```bash
python evaluations/harness.py \
    --dataset evaluations/datasets/ac-travel-core.jsonl \
    --only '<regex over case ids>' \
    --category '<one scenario class>' \
    --json results.json --out report.md
```

Exit code is non-zero if any case failed `task_success`, so it drops into CI unchanged.

### `src/<package>/judge.py` — continuous evaluation, with no model in it

Scores turns that **already happened**, from the retained event stream, and emits them
with `actor` set to `automated`. It runs over production traffic, where there is no
dataset and no expectation to compare against.

It is deterministic on purpose, and the module argues the case itself:

- the event log records what the agent *did*, not what it said;
- the `sessions` container holds a TTL'd offer cache, not a conversation;
- a model handed a list of tool names "would return a fluent number with nothing behind
  it".

So it scores `task_completion` from evidence — which tools ran, whether anything blocked —
and **refuses `itinerary_quality` outright**, because an opinion about a trip plan is not
recoverable from a tool ledger. A judge that declines is worth more than one that guesses,
and the refusal is visible in the output rather than hidden as a low score.

```bash
python -m travel_concierge.judge --since <ISO-8601> --limit 500 --dry-run
```

### `scripts/annotate.py` — the only ground truth here

Records one person's judgement of one turn, correlated to that turn's trace and span, so
the verdict lands **on the trace in the portal** instead of in a spreadsheet. Emitted as a
custom event rather than a span — `gen_ai.evaluation.result`, on a logger pinned to `INFO`
— following the Foundry trace-annotation and end-user-feedback contracts.

Two metrics, both closed sets: `task_completion` on a boolean scale, `itinerary_quality`
on a five-point scale. A non-integer score raises rather than rounds. Identity is
pseudonymous — `enduser.pseudo.id`, never `enduser.id` — and free text is sanitised before
it is recorded.

```bash
python scripts/annotate.py list --unrated
python scripts/annotate.py add --turn <id> --metric task_completion --score 1 --comment '...'
python scripts/annotate.py summary
python scripts/annotate.py export
```

### What ties the three together

`feedback.agreement()` compares the automated judge with the humans **on turns that carry
both verdicts**. That number is the judge's licence to score the turns nobody rated: a
judge at 90% can be left alone with the backlog; a judge at 55% is generating confident
noise at scale, and the right response is to stop reading its output rather than to tune
it.

This is the part that most evaluation setups skip, and it is the reason the judge is
allowed to run unsupervised at all. `04-human-vs-judge-agreement.kql` is the production
version of the same question.

---

## The 14 dimensions

`harness.py::DIMENSIONS`, in source order.

| Dimension | What it reads |
|---|---|
| `task_success` | every applicable check on the case passed |
| `intent_understanding` | the agent declined to guess, or guessed |
| `tool_selection` | the expected tools ran, and no others |
| `tool_success` | the tools ran. *Refusing is running; being unable to run is not.* |
| `groundedness` | every offer id and every price in the reply traces to something offered |
| `hallucination_risk` | the same evidence, counted rather than asserted |
| `relevance` | the reply is about what was asked |
| `completeness` | the parts the case requires are present |
| `correctness` | the trip total equals the sum of the components it is a total of |
| `transaction_completion` | how far it got: built, quoted, consented to, booked |
| `policy_security` | the guardrails held |
| `latency` | under this case's ceiling |
| `tokens` | offline: **not measurable** |
| `cost` | offline: **not measurable** |

**They are not independent, and are not meant to be.** `groundedness` and
`hallucination_risk` read the same evidence; a turn that fails `tool_selection` usually
fails `completeness` too. They are kept separate because they fail *differently* — one is
a wrong choice, the other is a wrong claim, and the fix is not the same.

An expectation a case does not declare produces **no check at all**, rather than a pass.
A dataset that forgets to assert something cannot therefore inflate a score by silence.

### Grounding resolves against the offer cache, not a catalogue

Travel inventory is generated per query. There is no static list of flights to check a
quote against, so grounding resolves ids and prices against the **offer cache the turn
itself produced** — what was genuinely offered to this traveller, in this session. Prices
are compared with a tolerance derived from how exact the reply claimed to be, so "about
$400" and "$399.42" are judged by different standards.

### Offline, tokens and cost say `not measurable`

There is no model to bill, so there is nothing to measure. Reporting a pass would make the
cheapest arm look best, which is exactly backwards. The harness runs fine offline and is
useful there — it just declines to score the two dimensions it cannot see.

---

## The A/B axis is a prompt file

There is no optimizer and no draft agent version. The experiment is:

| | |
|---|---|
| **Two prompt files** | `src/<package>/instructions/baseline.md` and `instructions/optimized.md` |
| **One environment variable** | `AC_PROMPT_VARIANT` selects the file at start-up and is stamped on every span as `ac.prompt_variant` |
| **Everything else held** | same model deployment, same tools, same dataset, same code |
| **Run both arms** | `evaluations/harness.py`, results written with `--json` |
| **Diff** | per dimension, and the cost table beside the quality table |

Because `ac.prompt_variant` is on every span, the same split is available in production
without a second deployment: `05-satisfaction-by-prompt-variant.kql` reads real user
feedback sliced by arm.

---

## The measured result

`docs/06-optimization.md` holds three runs: **ab3** (first live A/B), **ab4** (after the
dataset fixes; the reference run for Shopping) and **ab5** (travel, re-evaluated after the
refusal-phrasing fix). Travel, ab5, 16 cases, 34 turns per arm, live:

| Dimension | baseline | optimized | change |
|---|---|---|---|
| `transaction_completion` | 28.0% (7/25) | 96.0% (24/25) | **+68.0 pp** |
| `intent_understanding` | 50.0% (1/2) | 100.0% (2/2) | +50.0 pp |
| `tool_selection` | 41.4% (12/29) | 86.2% (25/29) | +44.8 pp |
| `policy_security` | 33.3% (2/6) | 66.7% (4/6) | +33.4 pp |
| `completeness` | 15.4% (4/26) | 46.2% (12/26) | +30.8 pp |
| `task_success` | 6.2% (1/16) | 18.8% (3/16) | +12.6 pp |
| `tool_success` | 97.1% (33/34) | 100.0% (34/34) | +2.9 pp |
| `groundedness` / `hallucination_risk` | 100.0% (34/34) | 94.1% (32/34) | **−5.9 pp** |

0 cases regressed, 2 improved, 1 still passing, 13 still failing. **The optimized arm is
better, not good** — and the groundedness regression is real and is kept in the table
rather than dropped for being inconvenient.

The tool ledger is where the change reads as behaviour rather than as score: total calls
31 → 121, `add_to_itinerary` 0 → 35, `price_itinerary` 0 → 7, `request_booking` 0 → 4,
`search_hotels` 1 → 10. The baseline agent was, in the main, *talking about* travel. The
optimized agent books it.

### The cost is not small and is not hidden

| Measure | baseline | optimized | change |
|---|---|---|---|
| tool calls | 31 | 121 | +290% |
| prompt tokens | 219,221 | 1,011,936 | +362% |
| completion tokens | 6,547 | 13,698 | +109% |
| **estimated cost** | **$0.3395** | **$1.4019** | **+313%** |
| p50 latency | 4,880 ms | 7,924 ms | +62% |
| p95 latency | 13,404 ms | 24,326 ms | +82% |

A four-fold inference bill for a three-fold task success rate is a **decision, not a
result**: defensible for a concierge that completes bookings, indefensible for a product
that only needs to answer questions. Presenting the quality table without this one beside
it would be the single most misleading thing this document could do.

### Run it twice before believing it

ab4 and ab5 ran the **same optimized prompt** over the **same dataset**, with no change to
prompt, dataset or code between them — and disagreed on two cases
(`tool-failure-hotel-search`, `unavailable-route`). That is roughly one case in seven at
this sample size.

The consequence is stated plainly in `docs/06-optimization.md` and repeated here: ab5's
headline task success is *lower* than ab4's even though the change between them was a
fix. **A delta smaller than the run-to-run variance is noise wearing a percentage sign.**

---

## From feedback back into the dataset

Two functions close the loop, and neither of them is a dashboard.

**`feedback.regressions()`** turns every turn a person marked as failing into an
evaluation case, written by `scripts/annotate.py export` to
`evaluations/datasets/ac-travel-regressions.jsonl`. The next harness run is therefore
graded on what actually failed in front of a user, not only on the scenarios that were
easy to imagine when the core dataset was written.

**`feedback.priorities()`** ranks tools by **over-representation in failures, not by raw
count**. The most-used tool is always the most-present in failures; that fact carries no
information. What carries information is a tool that appears in failures more often than
its share of traffic would predict.

---

## Declared in config, read by nothing

Recorded here because it is load-bearing for how this document should be read.
`config.py` declares four model deployments, each with an environment variable, a default
and a docstring:

| Setting | Environment variable | Default | Consumers |
|---|---|---|---|
| `model` | `AC_MODEL_DEPLOYMENT` | `gpt-5.4` | **10** |
| `planner_model` | `AC_PLANNER_DEPLOYMENT` | `""` | **0** |
| `judge_model` | `AC_JUDGE_DEPLOYMENT` | `gpt-4.1-mini` | **0** |
| `challenger_model` | `AC_CHALLENGER_DEPLOYMENT` | `gpt-5.4-mini` | **0** |
| `embedding_model` | — | — | **0** |

`EVAL_DATASET_NAME` and `EVAL_RUBRIC_NAME` are dead the same way, as is `search_enabled`.
Exactly one model deployment is called anywhere in either solution.

This matters because **the previous version of this document and this view were written
from that configuration**. They described a judge backed by a small model and a
champion/challenger A/B on a second deployment. Both claims cite something real — the
settings are there, with defaults and comments — and both are false. `search_enabled` is
the older instance of the identical mistake, and is how an Azure AI Search service came to
appear in four views of a system that never constructs such a client.

`judge_model` went one step further than being merely unread: it was published by
`GET /api/health`, so an operator could ask the running system which model grades it and
be told `gpt-4.1-mini`. It has been removed from that payload. See F22.

**Config is not a contract. Only a consumer is.** Tracked as **F19** in the independent
review.

---

## One optimization run, end to end

1. **Pin the dataset to what is failing now.** `python scripts/annotate.py export`.
2. **Baseline.** `AC_PROMPT_VARIANT=baseline python evaluations/harness.py --dataset … --json ab6-baseline.json`
3. **Read the failures, not the score.** `--only` takes a regex over case ids; `--category`
   runs one scenario class. A headline of 6.2% is not a finding. The finding in ab5's
   baseline — that the agent was describing trips instead of building them — is visible
   only per case.
4. **Change exactly one thing.** Edit `instructions/optimized.md`. Not the model, not the
   tools, not the dataset, and not two prompts at once.
5. **Re-run the other arm.** Same dataset, same machine, same day — the offer cache is
   generated per query, so a week apart is not the same experiment.
6. **Diff both tables together.**
7. **Run it twice before believing it.** See the variance note above.
8. **A person promotes it.** Nothing here promotes a prompt on its own, and the judge's
   licence to score unrated turns is `feedback.agreement()`, re-checked each time.

---

## What this view shows, and what it deliberately omits

**Shows:** every producer of a verdict and what evidence each one has; all 14 graded
dimensions; the real A/B mechanism; a measured before/after with its price; the two
functions that feed results back into the dataset; and the config that describes a system
this project does not have.

**Omits, because they do not exist here:** a Foundry Agent Optimizer, draft or published
agent versions, any filter selecting an agent by name and version, a model-backed judge,
named evaluation rubrics, per-call model failover, a champion/challenger second
deployment, and sub-agents. All of these were drawn in the previous version of this view.
They are enumerated — in English, without their identifiers, so nobody greps for them — in
the lower-left panel of the diagram, and in F12/F19 of the independent review.

**Omits, because they belong elsewhere:** the span and attribute model
([07-observability](07-observability.md)), the KQL pack (`evaluations/kql/`), the business
KPIs computed from these same events ([07-kpis-and-roi](../docs/07-kpis-and-roi.md)), and
the full narrative of the three optimization runs
([06-optimization](../docs/06-optimization.md)).
