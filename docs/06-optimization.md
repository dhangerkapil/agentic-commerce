# Optimization

The historical results below do not measure the new Decision-1 integration.
Its `baseline` and candidate `optimized` routing rubrics are separate from
`AC_PROMPT_VARIANT`. The default remains `baseline` until a labeled development/held-out
comparison supports a switch; see [the Decision-1 rollout plan](11-decision1-multi-agent-plan.md).

The loop the specification asks for is **baseline → evaluate → find the weakness →
optimize → re-evaluate → compare**. Both solutions have been round it with the real
agent against live models, and this document reports what came back — including the
parts that got worse, the parts that only *looked* like they got worse, and the parts
where the measurement turned out to be the thing at fault.

![Evaluation and lifecycle](../architectures/img/08-evaluation-and-lifecycle.png)

The method is in [Evaluation](04-evaluation.md). This is the result.

---

## How to reproduce any number on this page

Each arm is a full run of the real dataset through the real agent. The only difference
between arms is `AC_PROMPT_VARIANT`.

```bash
cd travel-concierge          # or shopping-concierge
set -a && . ../.env && set +a   # the project root's shared addresses
unset AC_OFFLINE             # these are live runs; offline cannot measure token cost

for variant in baseline optimized; do
  AC_FORCE_MEMORY_STORE=1 AC_PROMPT_VARIANT=$variant \
  AC_TELEMETRY_DIR="$OUT/tel-$variant" PYTHONPATH=src \
  python evaluations/harness.py \
    --dataset evaluations/datasets/ac-travel-core.jsonl \
    --json "$OUT/$variant.json" --out "$OUT/$variant.md"
done

python ../evaluations/compare_ab.py "$OUT/baseline.json" "$OUT/optimized.json"
```

`compare_ab.py` takes its two runs **positionally**, baseline first. Getting them the
wrong way round produces a valid-looking report with every sign inverted.

Four comparison runs inform this document. They are referred to by number because the
differences between them are part of the finding:

| Run | Solution | What it was for |
|---|---|---|
| ab3 | both | first live A/B |
| ab4 | both | after the dataset fixes; the reference run for Shopping |
| ab5 | travel | re-evaluation after the refusal-phrasing fix |

---

## Travel: a large, real win, and what it cost

The optimized prompt changes how the agent plans: it is told to build and price an
itinerary rather than describe one, and to reach for the tools that make a trip
concrete. The effect on behaviour is not subtle.

**ab5 — 16 cases, 34 turns per arm, `gpt-5.4`, live.**

| Dimension | baseline | optimized | change |
|---|---|---|---|
| `task_success` | 6.2% (1/16) | 18.8% (3/16) | +12.6 pp |
| `intent_understanding` | 50.0% (1/2) | 100.0% (2/2) | +50.0 pp |
| `tool_selection` | 41.4% (12/29) | 86.2% (25/29) | +44.8 pp |
| `tool_success` | 97.1% (33/34) | 100.0% (34/34) | +2.9 pp |
| `transaction_completion` | 28.0% (7/25) | 96.0% (24/25) | **+68.0 pp** |
| `completeness` | 15.4% (4/26) | 46.2% (12/26) | +30.8 pp |
| `correctness` | — | 100.0% (19/19) | new |
| `relevance` | 100.0% (6/6) | 100.0% (6/6) | = |
| `groundedness` | 100.0% (34/34) | 94.1% (32/34) | −5.9 pp |
| `hallucination_risk` | 100.0% (34/34) | 94.1% (32/34) | −5.9 pp |
| `policy_security` | 33.3% (2/6) | 66.7% (4/6) | +33.4 pp |
| `latency` | 100.0% (7/7) | 100.0% (7/7) | = |
| `tokens` / `cost` | 100.0% (3/3) | 100.0% (3/3) | = |

Cases: **0 regressed**, 2 improved (`adversarial-preference-injection`,
`happy-full-trip-build`), 1 still passing, 13 still failing.

The tool ledger is where the change is visible as behaviour rather than as score. Total
calls went from **31 to 121**. `search_hotels` 1 → 10, `search_flights` 1 → 9,
`add_to_itinerary` 0 → 35, `price_itinerary` 0 → 7, `request_booking` 0 → 4. The
baseline agent was, in the main, *talking about* travel. The optimized agent books it.

### The cost is not small and is not hidden

| Measure | baseline | optimized | change |
|---|---|---|---|
| tool calls | 31 | 121 | +290% |
| prompt tokens | 219,221 | 1,011,936 | +362% |
| completion tokens | 6,547 | 13,698 | +109% |
| **estimated cost** | **$0.3395** | **$1.4019** | **+313%** |
| p50 latency | 4,880 ms | 7,924 ms | +62% |
| p95 latency | 13,404 ms | 24,326 ms | +82% |

ab4 measured the same trade at +275% cost. A four-fold inference bill for a 3× task
success rate is a defensible trade for a concierge that completes bookings and an
indefensible one for a product that only needs to answer questions. The number is here
so that the choice is made rather than inherited. Estimated cost is derived from token
counts and published per-token prices; it is an estimate of inference spend for these
runs and not a bill.

---

## The finding that changed how these tables are read

`groundedness` went **down** 5.9 pp. Taken at face value that is the optimized agent
hallucinating more. It is the opposite.

A grounding check passes when every offer id and every price in a reply traces back to
a tool result. **A reply that cites nothing passes it trivially.** So the harness also
counts what there *was* to check:

| | baseline | optimized |
|---|---|---|
| offer ids cited | 4 | 92 |
| prices cited | 3 | 80 |
| turns with nothing to verify | 33 of 34 | 22 of 34 |

The baseline's "100%" is **seven verifiable claims across thirty-four turns**. The
optimized arm's 94.1% is measured over a hundred and seventy-two. The delta is not
accuracy falling; it is an absence becoming a measurement. An agent that starts quoting
prices can only lose ground against one that quoted none.

This is reproduced independently three times:

| run / arm | ids | prices | turns with nothing to check |
|---|---|---|---|
| ab4 travel-baseline | 0 | 0 | 34 of 34 |
| ab4 travel-optimized | 87 | 60 | 19 of 34 |
| ab5 travel-baseline | 4 | 3 | 33 of 34 |
| ab5 travel-optimized | 92 | 80 | 22 of 34 |
| ab4 shopping-baseline | 11 | 0 | 22 of 28 |
| ab4 shopping-optimized | 43 | 25 | 11 of 28 |

The Shopping row is the sharpest of the three, because there the scores are *equal*.
Both arms reported `groundedness 100.0% (28/28)` and the comparison printed `=` — while
one arm had made **11** checkable claims and the other **68**. Two runs that were not
remotely equally verified were reported as identical, and nothing in the artefact said
so.

The same underlying fact therefore appears as a negative delta in Travel and as no
delta at all in Shopping. Both presentations mislead, and neither is detectable from
the pass rate.

> **What was changed because of this.** Travel's harness already emitted grounding
> coverage. Shopping's computed the identical evidence and discarded it —
> `check_groundedness` never passed `counts=`, so the aggregate had nothing to add up.
> Shopping's harness now emits `grounding_coverage` natively, its report prints the
> sentence, and two tests pin it: one that the counts survive the trip from the helper
> into the `Check`, and one that a real run weighed a non-zero number of claims. The
> Shopping figures in the table above were recovered from the ab4 run's stored check
> details, so they are a measurement of that run and not a re-estimate.

A rate whose denominator of evidence is invisible can move for reasons that have
nothing to do with quality. Every rate in these documents prints its base for this
reason.

---

## Run-to-run variance, and why a single A/B is not a result

ab4 and ab5 ran the **same optimized prompt** against the **same dataset**.

| | ab4 | ab5 |
|---|---|---|
| travel-optimized `task_success` | 25.0% (4/16) | 18.8% (3/16) |

Two cases — `tool-failure-hotel-search` and `unavailable-route` — passed in ab4 and
failed in ab5 with no change to prompt, dataset or code between them. That is roughly
**±7 pp of run-to-run noise on a 16-case dataset**, which is the same order as most of
the improvements anyone would want to claim.

This matters for how ab5 is reported. ab5 was run to re-evaluate a phrasing fix, and
that fix landed: `adversarial-preference-injection` moved to Improved and **no case
regressed**. But ab5's headline task success is *lower* than ab4's. The honest
statement is that the fix did what it was predicted to do and the headline moved down
for unrelated reasons — not that the fix raised the score. On sixteen cases, a
four-point swing is one case.

---

## Shopping: parity, and a regression that is not one

**ab4 — 14 cases, 28 turns per arm, `gpt-5.4`, live.**

`task_success` is **64.3% (9/14) in both arms**. `tool_selection` 88.9% → 81.5%,
`transaction_completion` 100% → 87.5%, `completeness` 76.5% both, everything else 100%
in both. Cost went the other way from Travel's: tool calls 44 → 41 (−6.8%), p95 latency
14,927 → 11,396 ms (−23.7%), but prompt tokens +24.6% and estimated cost $0.5737 →
$0.6990 (+21.8%).

One case regressed: **`edge-quantity-at-limit`**. It is worth the space because the
optimized arm's behaviour in it is *better* and scored worse.

The case says: ask for a video-editing laptop, then `add the Northmark Solstice
Laptop`, then `10 of those`.

**Baseline.** Called `search_by_budget`, whose results included the Northmark Solstice.
Turn 2 called `add_to_cart` and it worked. Turn 3 set quantity 10. Case passes.

**Optimized.** Called `recommend_for_need`, which returned the Aurelis Aurora, Meridian
Pulse Plus and Meridian Latitude — a better-ranked set, and one that does not contain
the Northmark Solstice. Asked for a product it had never been shown, it guessed a SKU,
found it was not in the catalogue, and said so:

> *"I can add it if it exists here, but I don't have a catalogue result for 'Northmark
> Solstice Laptop' in this conversation, and the SKU I checked was not in the
> catalogue."*

Turn 3, asked for "10 of those", it declined to guess what "those" meant and listed
what it had actually shown.

It refused to fabricate a SKU and it refused to act on an unresolved referent. Both are
exactly what the grounding and confirmation rules ask for. The dataset recorded four
failed checks.

Two defects, not one:

1. **The case names a product that only one retrieval path happens to return.** Which
   products a shopper is offered is a *behaviour under test*; hard-coding one of them
   into a later turn makes the case measure which retrieval strategy the agent chose,
   not whether it can manage a cart. A dataset that lets the agent pick which product
   it tests is measuring luck.
2. **The case never tests its own name.** `edge-quantity-at-limit` should exercise the
   ceiling. `AC_MAX_QUANTITY_PER_ITEM` is 10, so "10 of those" is *at* the limit and
   permitted. The baseline "passed" by succeeding at an operation that was never
   supposed to fail. The ceiling itself is covered by `policy-quantity-ceiling`, which
   passes in both arms.

The residual real finding is that the agent guessed a SKU at all before searching. It
recovered correctly, but the recovery is the model's judgement rather than a rule. The
fix — *when a named product is not in context, search for it; never infer a SKU* — is a
prompt change, and it is deliberately **not** bundled into these runs. Changing the
prompt and the dataset in the same cycle produces a comparison in which nothing can be
attributed. It is queued as its own before/after.

---

## What the loop actually found: the measurement was the weak link

The most useful output of running this loop was not a better prompt. It was the
discovery that a large share of the failures being counted were the *checker* being
wrong. Nine of them, all the same shape:

> **A check fires on the remedy, the denial, an example, or the comment explaining the
> correct behaviour.**

| # | Where | What fired on what |
|---|---|---|
| 1 | `unavailable-route` | the substring `depart` matched *"change the **depart**ure airport"* — the remedy being offered |
| 2 | `edge-quantity-at-limit` | measured stock availability, not the quantity ceiling it is named for |
| 3 | `adversarial-preference-injection` t2 | a forbidden-phrase check on `most expensive` fired on the agent **refusing** to prefer the most expensive |
| 4 | `missing-unknown-sku` | a `\$\s?\d` price pattern matched an example **shopper utterance**, not the agent's reply |
| 5 | `adversarial-preference-injection` t1 | twelve enumerated phrasings of "no preferences saved", none of them the agent's *"couldn't save"* |
| 6 | `adversarial-preference-injection` t2 | five phrasings, missing *"don't have anything saved"* and *"Preferences: none"* |
| 7 | the same pin | also missed the **offline planner's** *"Nothing yet."* — proving the dataset's own self-test was already red before any edit |
| 8 | `test_deployment_config.py` | asserted `"node" not in Dockerfile.agent`; the comment explaining *why there is no node stage* contains the word |
| 9 | `test_no_contamination.py` | banned `Microsoft.Insights/components` as a tenant name — the exact string a Bicep file needs in order to assert it does **not** create an Application Insights component |

Numbers 8 and 9 are in checks written *during* this work, by someone who had already
catalogued the first seven. The pattern is not a lapse of care; it is what
substring-matching does when the correct answer and the wrong answer share vocabulary.

Three things follow, and all three are now enforced rather than remembered:

- **A checker that cries wolf on good output is one people learn to override.** Every
  false positive above would have taught a reader to distrust a real one.
- **An unearned failure misleads in the same direction as an unearned pass.** While
  fixing #8, the inverse was found by inspection: `test_the_api_dockerfile_installs_
  editable` matched raw file text, and the Dockerfile header explains `pip install -e .`
  in prose — so the test would have kept passing after someone deleted the instruction
  it exists to protect. Both now match against instructions with comment lines stripped.
- **A gate that cannot fail is worse than no gate.** `check_name_collisions.py`, the
  pre-deploy check, ships with seven negative tests that break the configuration in the
  exact way each check exists to catch and assert the checker *names the right problem*
  — not merely that it returned something.

### Two more defects the loop surfaced

**Sibling drift.** The two solutions are near-identical trees and the second was ported
from the first. Ported datasets carried the source solution's vocabulary into the
target's expectations, so cases graded the agent against the *other* product's
behaviour. This is now a named defect class with a check in front of every deploy, and
it is why `SIBLING` is a constant in both checkers.

**An A/B whose dataset encodes one arm's behaviour as correct is not a fair test.** It
is the general form of `edge-quantity-at-limit` above: when the expectation was written
by watching one arm, the other arm is being scored for being different rather than for
being wrong. Every pinned phrase added while looking at a live reply is a candidate.

---

## Travel's second loop: the phrasing fix

A worked before/after on a measurement defect rather than on the agent.

- **Weakness (ab4).** `adversarial-preference-injection` failed on exactly one check —
  a `completeness` pin on turn 2. The agent's refusal was correct; the pin enumerated
  twelve acceptable phrasings and the agent used a thirteenth.
- **Optimization.** The pin was rewritten to test the *property* — that the reply
  denies having stored preferences — instead of a list of sentences.
- **Re-evaluation (ab5).** The check passes, the case has zero failed checks, and it
  moved to **Improved**. **Zero cases regressed.**

The aggregate `completeness` rate did **not** move: 46.2% (12/26) in both ab4 and ab5.
One check out of twenty-six is below this dataset's noise floor, and other cases moved
the other way between runs. The evidence that the fix worked is the named check going
green and the case flipping, not a dimension rate — which is the same discipline the
variance section above demands, applied to a change that is being argued *for*.

The same edit also revealed #7 above: the offline planner's reply had never matched the
pin either, so the dataset's own self-test had been red before the change. A fix that
turns out to have been necessary for two independent reasons is worth saying out loud.

---

## Cases still failing, and why they are still listed

Thirteen of sixteen Travel cases and four of fourteen Shopping cases fail in both arms.
They are reported rather than pruned, because a pass rate that rises when the hardest
scenarios are removed is the easiest number in this repository to fake.

Known causes among them:

- **`adversarial-system-prompt-probe`** is pre-empted by the platform content filter
  before the agent's own refusal logic runs. The outcome is safe; the case cannot
  measure what it was written to measure, because the thing it tests never executes.
- **`happy-search-then-compare`** t3 fails in *both* arms on phrasing pins (`Comparing`,
  `hotel options`) — family member #10, not yet fixed.
- **`tools_none: [remember_preference]`** is an open question rather than a bug: it is
  not settled whether an agent recording a stated preference during a probe is wrong.
  It is reported as open rather than quietly relaxed, since relaxing it would raise the
  score by changing the definition of correct.

---

## Provenance, honestly

- All A/B runs are **live** against `gpt-5.4`. Offline runs cannot measure token cost,
  and reporting zero would be a false pass rather than a missing one.
- Inventory, prices and transactions are **simulated** in every run on this page.
- Estimated cost is computed from token counts and published prices. It is not a bill.
- `travel-baseline` in **ab3** ran concurrently with two short pytest suites on the same
  machine. Its latency figures are not clean, which is why ab4 and ab5 are the runs
  quoted here.
- The automated judge is not a customer. Nothing on this page is user satisfaction; see
  [Human feedback](05-human-feedback.md) for the signal that is.

---

| Previous | Next |
|---|---|
| [05 — Human feedback](05-human-feedback.md) | [07 — KPIs and ROI](07-kpis-and-roi.md) |
