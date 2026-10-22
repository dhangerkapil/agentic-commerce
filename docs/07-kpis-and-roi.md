# KPIs and ROI

> **Every business number on this page is simulated.** The inventory is a generated
> catalogue and the transactions are sandbox transactions. Booked value, order value and
> everything derived from them describe a simulation. They demonstrate what the
> instrumentation measures; they forecast nothing.
>
> That warning is repeated in the header of every rendered table rather than stated once
> here, because a reader skimming to the chart will miss it here.

---

## Why this is a module and not a notebook

```
one input   →  *-events.jsonl (append-only)
one output  →  kpi.report()   → dict
one render  →  kpi.render_markdown() → the tables the docs include verbatim
```

> A notebook with a chart in it is an assertion. A function that reads an append-only
> log and returns a dict is a claim anyone can re-run and check, which is the only kind
> of business metric worth printing next to an architecture diagram.

```bash
PYTHONPATH=src python -m travel_concierge.kpi --help
```

---

## The funnel

Derived from **business events only**, against a closed list. Tool and model events feed
the technical series and never the funnel — *a conversion rate that moves because a tool
was renamed is a conversion rate nobody can act on.*

| Travel | Shopping |
|---|---|
| Sessions started | Sessions started |
| Reached discovery (offers presented) | Reached discovery (products presented) |
| Created an itinerary | Created a cart |
| Completed an itinerary (travel + stay + activity) | Requested checkout |
| Requested booking | Completed an order |
| Completed booking | |

A session counts for a stage if it reached it **at any point**. Funnels are about how
far people got, not about ordering, and a traveller who books and then browses more has
still booked.

"Complete" for an itinerary means somewhere to sleep, a way to get there, and something
to do — *the three things a traveller would notice the absence of*, rather than an
arbitrary item count.

Event names are an explicit allow-list. Anything else in the log is ignored rather than
guessed at, because adding an event changes published numbers and that should be a
deliberate act.

---

## The business measures

| Travel | Shopping |
|---|---|
| Itinerary completion rate | Discovery success rate |
| Booking completion rate | Cart creation rate |
| Conversion rate | Checkout completion rate |
| Average trip value *(simulated)* | Conversion rate |
| Abandoned sessions | Average order value *(simulated)* |
| **Cost per completed itinerary** | Cart abandonment |
| **Cost per booking** | **Cost per completed order** |

The bold ones are the point. They are the only measures that let an optimization be
judged honestly, because a change that raises task success and quadruples inference cost
is not obviously good and the headline rate will not tell you. See
[Optimization](06-optimization.md), where exactly that case appears.

---

## Four honesty rules, enforced in code

**1. The values are invented.** Every structure carries `simulated: True` and every
rendered table says so in its own header.

**2. The model cost is estimated.** Token counts multiplied by a configured rate
(`AC_COST_PER_1K_*`), not an invoice. **The rate that produced a figure is printed beside
it.**

**3. Offline runs are labelled and never averaged in.** A turn taken by the
deterministic planner has no model call, so its cost is genuinely zero and its latency
is not comparable to a live turn's.

> Mixing the two silently would make the optimization loop look like it achieved a 100%
> cost reduction.

`report()` splits every technical series by mode and refuses to average across them.

**4. The ROI assumptions are someone's opinion.** Take rate, consultant minutes and
hourly cost come from configuration, and the values used are echoed into the report:

> The arithmetic is reproducible; the inputs are a position, and `AC_KPI_*` changes
> them.

That is the difference between a model a reader can argue with and a number they have to
accept.

---

## The ROI hypothesis

Two benefit lines, each a hypothesis for a pilot to test, not a demonstrated return:

* **Commission** on transactions actually completed — revenue the funnel produced.
* **Handling time avoided** on itineraries assembled without a consultant — cost the
  funnel removed. It accrues on every *completed itinerary*, including the ones that did
  not convert, because the consultant would have spent the time either way.

Against one cost line: estimated model spend.

**Every other cost is excluded, not assumed small.** Infrastructure, operations,
integration (including the payment rail and merchant fulfilment, neither of which is
built) and payment processing are not modelled, because this PoC has no measurement of
them. So the "benefit less model cost" line and the multiple are **model-only
economics, not a net ROI**, and the report and the KPI drawer label them that way. A
pilot that wants an ROI needs a comparable baseline and those costs measured.

The multiple on estimated model cost is suppressed entirely when model spend is zero:

> No model spend in this window — the run was offline, so a ratio would divide by zero
> and a large multiple would be an artefact of the mode.

---

## Before/after comparison, with the direction of good declared

`kpi.compare()` runs a baseline against a candidate across a fixed list, and each row
declares **which direction is an improvement** — so abandonment falling and conversion
rising both read as green without anyone deciding per-table.

Every row also names its **denominator path**, and a metric is marked *not comparable*
when that denominator has moved more than 10%:

> Ten percent is a judgement call and a deliberately low bar: the cost of a false "not
> comparable" is a sentence asking someone to look, and the cost of a false "improved"
> is a decision.

### Satisfaction is in the list, and needs its base most of all

> First among the technical rows and last in the list of things a prompt change is
> allowed to break. Its denominator is the *number of annotations*, not the number of
> turns, which is the whole reason it needs one: a change that makes people stop
> bothering to rate the agent shrinks the base and can move this rate in either
> direction without anyone's opinion having changed.

This is why the feedback **response rate** is reported as its own row rather than folded
into the satisfaction figure. See [Human feedback](05-human-feedback.md).

---

## Seeding a demo

```bash
PYTHONPATH=src python scripts/seed_kpi_sessions.py
```

Writes simulated sessions to the local event log so the KPI drawer has a funnel to
draw. The output is labelled simulated at every appearance, like everything else here —
seeded data and real offline runs are not distinguished by *hoping nobody mixes them*,
they are distinguished by the mode split in rule 3.

---

## Related

* [Observability](03-observability.md) — the business events these roll up from
* [Optimization](06-optimization.md) — cost per successful transaction, measured
* [Human feedback](05-human-feedback.md) — satisfaction, and why it travels with a response rate
