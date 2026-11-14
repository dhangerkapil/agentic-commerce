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

## In the deployed apps: one store for every replica

The local event log is a file on the serving container's own disk. That suits the command
line and the evaluation harness, which read one run's log. It did not suit the drawer in
the deployed apps: each Container Apps API scales to zero after about five idle minutes,
and a container's disk goes with it, so the drawer counted only what the replica answering
it had seen since it started.

> On 13 November 2026 a Shopping order was approved at 23:36:20 UTC. That replica scaled
> to zero at 23:41:35, a new one started at 23:43:10, and the drawer it served showed one
> event and no order. Travel did the same that evening.

So when the store is durable, the API also hands every record to `eventstore.py`. A
background task writes them, a batch at a time, to the `events` Cosmos DB container, and
`GET /api/kpi` folds the last 30 days of them, everything the container keeps, with the same `kpi.report()`. The drawer
then says it counts every server process's activity over that window.

| | |
|---|---|
| Partition | A day, `kpi-events:<solution>:<YYYY-MM-DD>`, never a shopper. Only the aggregate `/api/kpi` reads the container, so no shopper route can reach it, and no query crosses partitions |
| Retention | Each document expires after 30 days |
| Feedback comments | Replaced by a marker. The comment stays with its annotation; the report only counts comments |
| Settings | `AC_KPI_STORE`: `auto` (on with a durable store), `on` or `off`. `AC_KPI_WINDOW_DAYS`: 30 by default, the retention; 1 to 30 |
| Failure | Best-effort and off the request path: a record that cannot be written is logged and dropped, and the local file still has it. If the container can't be read, the drawer falls back to the answering process's own log and says so |

The same change fixed a second error the empty drawer showed. Work outside any request,
such as a replica starting up, runs in an `anon-` pseudo-session. That prefix exists so no
report mistakes it for a conversation, but the funnel counted it, so each replica start was a
"session" in mode "unknown". Those sessions are now skipped.

What it still does not do: a record still waiting to be written when a replica is killed,
rather than shut down, never reaches the drawer. Scaling to zero is a shutdown, and the API
writes what is waiting before it stops. Another replica's newest records can lag by a
couple of seconds.

---

## What fills each part of the drawer

Every row is computed from what sessions actually did, so a row reads zero until the thing it
counts has happened in the window.

| Part | Filled by | Reads zero or "—" when |
|---|---|---|
| Funnel outcomes, stage by stage | Sessions: products or offers shown, a cart or itinerary, a checkout or booking request, an order or booking | A stage nobody reached; a rate whose base is empty shows "—" |
| Value and unit cost | At least one completed order or booking | None completed in the window |
| Promotions applied (Shopping) | A real code applied at the shopper's request: `WELCOME10`, `SHIPFREE` or `BUNDLE25`, the only promotions that exist | No code was applied |
| Budget overruns flagged | The budget check finding a cart or trip over the stated budget | Every checked basket was within budget: 0 is the good answer |
| What sold, top destinations | Completed orders or bookings | None completed |
| Human feedback | A person clicking the thumbs, or rating the advice 1 to 5 | Nobody has rated a turn. The drawer then says the rest is the system's own account |
| Technical | Every turn and tool call | No turns |
| Model-only economics | Completed orders or bookings, with the `AC_KPI_*` assumptions; handling time also accrues on assisted sessions | Nothing completed, except the handling-time rows |

The deployed drawer is filled by real sessions only. Seeding it with
`scripts/seed_kpi_sessions.py` would mix offline runs, with no model cost, into a live window,
and the drawer would then rightly warn that its latency and cost rows are not comparable.
Ratings are never submitted on a person's behalf.

---

## Related

* [Observability](03-observability.md) — the business events these roll up from
* [Optimization](06-optimization.md) — cost per successful transaction, measured
* [Human feedback](05-human-feedback.md) — satisfaction, and why it travels with a response rate
