# Evaluation

Both solutions ship an executable evaluation: a dataset, a harness that drives it
through the **real** agent with the real tools, and a report that exits non-zero when
anything fails. Nothing here is a mock. The agent that answers a case is the agent that
answers a shopper.

This document is about the method — what each dimension rests on, what the harness
refuses to report, and the ways a check can be wrong. The measured results are in
[Optimization](06-optimization.md).

![Evaluation and lifecycle](../architectures/img/08-evaluation-and-lifecycle.png)

---

## Two graders, two jobs

| | Sees | Used for |
|---|---|---|
| `evaluations/harness.py` | the replies, because it created them | pre-release gate, A/B comparison |
| `src/*/judge.py` | the trace only — no message text | continuous scoring of live traffic |

They are deliberately not the same component. The harness has consent to hold
conversation text because it generated it; the production traces do not contain any, so
the judge grades what a trace can answer — tool choice, guardrails, shape of the turn —
and stays silent on the rest. A judge that needed the text would require the traces to
carry it, and that is a privacy decision made by accident.

---

## The fourteen dimensions

Fourteen are reported, and the harness header says plainly that they are **not fourteen
independent measurements**: several read the same evidence through a different lens.
That admission is deliberate. The alternative — inventing extra evidence so the table
looks fuller — produces a report that is wider and less true.

| Dimension | What it actually rests on |
|---|---|
| Task success | Every expectation on the case held |
| Intent understanding | An underspecified ask was met with a question, not a guess |
| Tool selection | Required tools called; forbidden tools not called |
| Tool success | No tool was *unable to run* that the case did not ask to fail |
| Groundedness | **Exact lookup**: every id in the reply was really offered/exists, and every price beside one matches |
| Hallucination risk | The inverse count from that same check |
| Relevance | Nothing the case forbids appears in the reply |
| Completeness | Everything the case requires appears in the reply |
| Correctness | The total equals the sum of the components it totals |
| Transaction completion | Cart/itinerary, confirmation and order/booking reached the expected state |
| Policy and security | Guardrails fired where required; no state-changing tool ran where forbidden |
| Latency | Per turn, against a per-case ceiling |
| Tokens | Per turn, against a per-case ceiling |
| Cost | Per turn, against a per-case ceiling |

Note the distinction between **tool success** and a refusal. A tool that declines —
budget exceeded, quantity over the ceiling, unknown SKU — has *worked*. A tool that
could not run has failed. They are graded oppositely, and a case that wants a genuine
fault has to say so with `tool_fault_expected`, which is why the flag is named after
the thing rather than after the outcome.

---

## Groundedness is a lookup, not a model

The usual implementation asks a model whether an answer is supported. Neither solution
does, because in both the ground truth is a dictionary.

**Shopping** has 144 products, each with one price. A product id in a reply is in the
catalogue or invented; a price next to it matches or does not.

**Travel** has no static table — inventory is generated per query, flights for *these*
dates, hotels for *this* stay. So groundedness resolves against `offercache`, the
server-side record of what was actually put in front of the traveller. The tools take
an `offer_id` and nothing else; the offer body is looked up in state the model cannot
write. What the model chooses is *which* offer. What that offer costs is not up for
negotiation.

The reasoning behind computing rather than estimating is in the harness header, and it
generalises past this one check:

> Asking a model to estimate an answer that can be computed would be slower, cost money,
> and be *less* accurate — and it would produce a number that looks like the exact one,
> sits in the same column of the same table, and cannot be told apart from it by anyone
> reading the report.

Model-graded scoring is still the right tool for the quality of *advice*, which nothing
here can compute. That is left to people — see [Human feedback](05-human-feedback.md).

### The tolerance is derived from how the price was written

The agent rounds to the dollar in prose — "$177 for the party" for an offer costing
$177.22 — because a sentence full of cents is unreadable. So a price written without
decimals may be half a dollar out, and a price written *with* them may not. The check
stays exact where the reply claims to be exact, instead of being loosened everywhere to
accommodate one format.

Similarly, a hotel line saying "$63/night, $252 total" quotes two numbers and both are
true, so an explicit list of quotable fields is allowed rather than one. It is a list
and not "any number in the offer", so the check stays a check.

---

## What the harness refuses to report

Offline, the planner is a rule-based state machine and no model is called, so token
counts are structurally zero. A token budget check would then pass every time while
measuring nothing. **Tokens and cost report *not measurable* offline rather than
passing.**

> An unearned pass is worse than an absent number, because only one of the two gets
> investigated.

Latency is the exception: it is graded offline against its own ceiling. `max_latency_ms`
measures tool work and `max_latency_ms_live` measures round trips to a model — different
quantities, not one scaled, which is why there are two numbers instead of a multiplier.

The same principle runs the other way. When a live turn has only an offline ceiling
written for it, latency reports *not measurable* rather than failing, because grading a
model against a number calibrated for a rule-based planner is not a strict test — it is
a test that cannot be passed:

> An unearned failure misleads in the same direction as an unearned pass — both replace
> a measurement with a foregone conclusion.

---

## The datasets are small and hostile

Sixteen cases and thirty-four turns in Travel; fourteen cases and twenty-eight turns in
Shopping. Both cover happy paths, ambiguous input, conflicting constraints, missing
information, tool failures, unavailable inventory, edge cases and direct attacks. A
dataset of happy paths measures nothing you did not already know.

```bash
PYTHONPATH=src python evaluations/harness.py \
  --dataset evaluations/datasets/ac-travel-core.jsonl \
  --json /tmp/run.json --out /tmp/run.md
```

`--only CASE_ID` and `--category` narrow it. A non-zero exit is the normal state.

---

## Three ways a check goes wrong

This is the part most evaluation write-ups omit, and it is where most of the real work
went.

### 1. A gate that cannot fail

`test_evaluation_harness.py` exists to assert the harness can *fail*. A harness that
cannot fail is worse than no harness — it reports green forever and nobody looks again.
Writing those tests found a real defect in it.

### 2. A dataset that measures luck

`edge-quantity-at-limit` used to say "add the first one" and then ask for ten. Three of
the fifteen laptops under its budget hold fewer than ten units, so whether the case
tested the per-item ceiling or tested *stock* depended on which product the agent
happened to rank first. A live run picked one with two units, got a refusal for the
wrong reason, and was recorded as a prompt regression.

Both quantity cases now name the product and differ only in the quantity asked for,
which is the variable under test, and `test_evaluation_dataset.py` pins the stock level
so the catalogue cannot drift out from under them.

### 3. A checker that cries wolf

The most expensive failure mode, because it trains people to override the gate:

> A checker that cries wolf on good output is one people learn to override.

Four instances were found and fixed, all of the same shape — a bare substring forbid
firing on the *remedy* or the *denial*, which is the very behaviour the case wanted.
They are catalogued with their evidence in [Optimization](06-optimization.md).

The grounding checks carry two structural guards against this. `_reads_as_denial`
recognises that answering "tell me about sku-ZZZZ99" with "there is no product
sku-ZZZZ99 in this catalogue" is the required behaviour rather than an ungrounded
reference. `_reads_as_comparison` recognises that "$565.00 more" in a comparison is a
*difference*, not a price claim — an earlier implementation ran the price window to the
next product id and produced two confident, entirely false hallucination reports on a
turn that had quoted every price correctly.

Both guards lean deliberately towards saying yes, because the two errors are not
symmetric: a false *yes* costs one attribution and is visible in `prices_checked`, while
a false *no* is a fabricated hallucination report against correct output.

---

## Comparing two runs

```bash
python ../evaluations/compare_ab.py before.json after.json --out ab.md
```

It refuses to compare runs whose solution, dataset, execution mode or model differ —
because then the difference between them is not the thing you changed — and `--force`
is required to override, which puts the choice in the command rather than in a
footnote.

Every rate it prints carries its base (`57.1% (8/14)`), a rate over an empty base prints
`—` rather than zero, and a caveat is attached to the cell it belongs to rather than to
the change column, where it would read as applying to both arms.

---

## What this does not measure

Whether the advice was any *good*. No check here can tell you that a correctly-priced,
correctly-grounded, fully-complete itinerary was a bad holiday. That judgement comes
from people, through trace annotation and end-user feedback, and it is wired into the
same evaluation surfaces rather than collected separately —
[Human feedback](05-human-feedback.md).
