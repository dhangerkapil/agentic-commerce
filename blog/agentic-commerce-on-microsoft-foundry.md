# Agentic Commerce on Microsoft Foundry: From Agent Execution to Continuous Agent Optimization

Two agents that spend money on a user's behalf — one that plans and books a trip, one
that fills a cart and checks out — built on Microsoft Foundry, sharing one Azure
platform, instrumented end to end, and then measured until the measurements stopped
agreeing with each other.

This is a report on what that measurement found. The interesting part was not getting
the agents to work. It was discovering how many of the numbers that said they worked
were not saying what they appeared to say.

---

## The errand nobody wants to run

Booking a week away is not one decision. It is about forty.

It starts with something vague — *five days somewhere warm in March, around two thousand
dollars, and I don't want to change planes twice.* Then come the tabs. Flights on two
aggregators, because neither one lists every carrier. Hotels on a third, sorted by a price
that doesn't yet include the resort fee. A fourth to find out whether the one thing you
actually wanted to do there is even open in March. Somewhere around tab seven there's a
flight ninety dollars cheaper that lands at 01:40, and now you're working out what a
night's sleep is worth to you, and whether the hotel will take you at that hour.

None of those steps is difficult. All of them are *stateful*. The budget set at the start
has to survive to the end. The no-double-connection rule has to still hold after the hotel
changes. Every swap invalidates four things you'd already decided. People abandon this task
halfway through not because any single step is hard, but because holding the whole of it in
your head while clicking is genuinely tiring — and the moment you put it down, you have to
rebuild it.

A considered purchase is the same shape with different nouns. *A laptop under $1,200 that
can handle video editing and lasts a working day on battery* is three constraints, and two
of them aren't printed on any spec sheet. Answering it properly means reading the
specifications, then reading what people who own the thing say about the battery, then
noticing that the cheaper configuration reaches that price by removing the exact component
the first constraint needed. Retail search is built to show you products. It is not built
to answer *why is this one better for me than that one*, because that answer is different
for every person who asks it.

Both errands have the same three properties: the goal is stated loosely, the work is
multi-step, and the steps depend on each other. That combination is what a form field, a
filter sidebar and a ranked list of results all handle badly.

## What an agent changes, specifically

Not "you can talk to it". Three things, and they're worth naming precisely, because nearly
all the engineering described in this post exists to serve one of them.

**It carries constraints across steps.** The budget, the connection rule, the video-editing
requirement — stated once, still true eleven tool calls later. This is the whole difference
between a conversation and a search box, and it is why both solutions here extract
structured *slots* from what the user typed and thread them through every subsequent call
rather than re-reading the last message.

**It decides which tools to run, and in what order.** "Compare these two hotels" and "is
this within my budget" are different plans over the same toolset. The model picks; the
platform records what it picked, so the choice can be scored later rather than assumed
correct. Microsoft Foundry publishes evaluators for exactly this — [tool selection, tool
call accuracy and intent
resolution](https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/agent-evaluators)
are graded separately from whether the final answer read nicely, because an agent can reach
a good answer through a bad plan and you want to know when it did.

**It can act, not only advise.** A recommendation you still have to go and execute
somewhere else has saved you the thinking and none of the work. The agents here create
carts, price itineraries and take a booking through to a confirmed order. That is also the
point where the engineering stops being about quality and starts being about safety, which
is why every state-changing tool in both systems sits behind a two-step gate the model
cannot talk its way around.

That third property is the one that makes this *commerce* rather than search with better
manners. It is also the one that means being wrong has a cost, and a system that can spend
money on someone's behalf has to be measurable before it is allowed to be useful.

Which is where this stops being a story about building agents and starts being a story
about measuring them.

---

## The part everyone builds

Both solutions are the same shape, and it is a shape that is now well understood.

A React SPA talks to a FastAPI backend. The backend builds a concierge once at startup
and holds it for the process lifetime. The concierge runs a model from a Foundry project
with a set of local Python tools bound to it — 20 for Travel, 24 for Shopping — and loops
until the model stops asking for tools. Durable state goes to Cosmos DB, partitioned by
user. Spans go to Application Insights. Anything that commits — a booking, a checkout —
goes through a two-step gate that the model cannot skip.

That is the shape they share. They are not, however, one system with two skins, and the
rest of this section is the two of them drawn apart — because the interesting design
decisions are the ones where they diverge.

> **Flow-diagram refresh, 2026-10-20.** The two drawings below now show the
> implemented optional Decision-1 composition: independent API and hosted runtimes,
> each with a coordinator and four specialists. Decision-1 handles numerical
> routing, ranking and assessments; the generative model still writes the answer,
> and deterministic domain controls still authorize every transaction. G0-G3
> safety/quality guards default off. The dated footer distinguishes isolated D136
> candidates from D139 images that are built but not deployed. Model accuracy and
> cloud E2E are not established. See the
> [current flow guide](../architectures/README.md#current-decision-1-views);
> the historical measurements elsewhere in this post are not new rollout evidence.

### Travel Concierge

The errand from the top of this post, made executable: *five days somewhere warm in March,
around two thousand dollars, no double connections.*

![Travel Concierge — independent API and hosted runtimes, each with a coordinator and
offers, itinerary, budget and booking specialists; separate generative and Decision-1
models, conditional guards, twenty domain tools, scoped Cosmos state and a later-turn
sandbox confirmation gate](../architectures/img/11-flow-travel.png)

<sub>[HD SVG](../architectures/img/11-flow-travel.svg) · the dense reference view, with
the full component table and the decisions behind each one, is
[`architectures/01-solution-architecture-travel.md`](../architectures/01-solution-architecture-travel.md)</sub>

Twenty tools, and the ones that matter are the ones that write. `search_flights`,
`search_hotels` and `search_activities` each return offers *and* write every price they
returned into an offer cache keyed by offer id. `itinerary.py` and `budget.py` later
*resolve* those ids. That indirection is the single most important line in the Travel
design: it means the number on the user's budget bar was returned by a search tool, not
produced by a model. `search_destinations` writes nothing to the cache, because a
destination has no offer id and no price.

The itinerary is the durable object. It survives turns, it is re-priced whenever it
changes, and modifying it is a first-class operation rather than a new conversation — which
is what makes this a planning task rather than a chat. State lives in a Cosmos DB database
of its own, partitioned by traveller; the platform reference is
[Azure Cosmos DB](https://learn.microsoft.com/azure/cosmos-db/introduction), and the
per-solution database separation is described in
[`architectures/05-data-and-memory.md`](../architectures/05-data-and-memory.md).

Travel's adversarial surface is small and worth stating plainly: the only text a stranger
could have authored is what the user types. There is no third-party corpus. That is not a
virtue of the design, it is a property of the domain — and it is exactly the property
Shopping does not have.

### Shopping Concierge

The other errand: *a laptop under $1,200 that can handle video editing and lasts a working
day.*

![Shopping Concierge — independent API and hosted runtimes, each with a coordinator and
offers, inventory, cart/pricing and orders specialists; Decision-1 routing, ranking
and assessments alongside the generative model, twenty-four domain tools, conditional
guards and deterministic sandbox checkout confirmation](../architectures/img/12-flow-shopping.png)

<sub>[HD SVG](../architectures/img/12-flow-shopping.svg) · the dense reference view, with
the full component table and the decisions behind each one, is
[`architectures/02-solution-architecture-shopping.md`](../architectures/02-solution-architecture-shopping.md)</sub>

Twenty-four tools, and the distinguishing work is not retrieval — it is **tradeoff
explanation**. A ranked list is easy. "This one, because you said battery life matters more
than weight, and it costs $180 more for four hours" requires the constraints to be held as
structured data and the comparison to be grounded in retrieved fields rather than in the
model's recollection of laptops.

And Shopping reads text that an attacker could have written. Product reviews come from
third parties, which makes every review body untrusted input flowing into a model that can
call tools — the [indirect prompt injection](https://learn.microsoft.com/security/zero-trust/sfi/defend-indirect-prompt-injection)
problem in its textbook form. Every review body is scanned before it can reach the model.
The platform has its own layer for this in
[Prompt Shields](https://learn.microsoft.com/azure/ai-services/content-safety/concepts/jailbreak-detection),
which detects attacks embedded in documents rather than typed by the user; the guidance
worth internalising from that page is that no single control is sufficient, which is why
the scan here sits *in front of* the model rather than instead of anything.

The cart is Shopping's durable object, and it has one extra affordance Travel lacks: a
checkout can be cancelled. Travel has `request_booking`/`confirm_booking`; Shopping has
the same pair plus `cancel_checkout`, because a half-finished cart is a normal state for a
shopper and a half-finished booking is not.

### One difference, and two decisions that travelled

Put the two flows next to each other and the comparison is the useful artefact. What it
surfaces is a single real asymmetry, sitting on top of two decisions that turned out not
to care which domain they were in:

- **Only Shopping reads attacker-controlled text.** This is the one asymmetry that changes
  the *threat model* rather than the feature set: the same codebase, the same gate, the
  same tool tiers — and one of the two has a corpus a stranger can write into.
- **Price authority lives in an offer cache in both.** The indirection described above for
  Travel's offers is, unchanged, what totals a Shopping cart: the tool resolves an id, and
  no figure the model produced is ever used as money. It was designed for one domain and
  needed no adaptation for the other, which is the strongest evidence I have that it is
  worth copying verbatim rather than re-deciding.
- **Neither system stores what was said.** There are six Cosmos containers per solution
  and none of them is a transcript. The event log records what the agent *did*. That is
  a retention decision, and it has a consequence that took a while to appreciate: the
  evaluation judge scores traces, not conversations.

One thing both diagrams show that neither makes obvious: the tools are sorted into three
tiers by what they can damage — those that persist nothing, those that write the offer
cache, and those that write durable state or money. Only the third tier reaches the yellow
box. `request_booking` issues a confirmation with a TTL and returns it, and
`confirm_booking` will not run without that id handed back. Every record either path
writes carries `"simulated": true`, because no real money moves anywhere in this system.

### The half of the tool surface that is not in the container

Everything above ships inside the image. A tool is a Python function, the image is the
unit of change, and editing one word of a docstring the model reads costs a build, a push
and a new agent version. That is a sane default and a terrible place to put *everything* —
because the things you most want to tune after launch are the ones you least want to
rebuild for.

So each agent has a second tool surface, on a different clock. A
[Foundry Toolbox](https://learn.microsoft.com/azure/foundry/agents/concepts/toolbox-overview)
bundles tools behind one MCP-compatible endpoint: `ac-travel-tools` and
`ac-shopping-tools`, each carrying a web connection the project already had, plus four
[Skills](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/skills) attached by
reference. Three properties earn it the space:

- **A version is immutable, and the default moves only on publish.** The agent connects
  to the *unversioned* consumer endpoint, so promoting a new version reaches a running
  agent. Rewriting how the shopping agent explains a tradeoff is a publish, not a deploy.
- **Skills are pulled, not prompted.** Only each skill's name, one-line description and
  trigger sit in the system prompt; the model fetches a body on demand. Four behavioural
  policies cost four lines of context until the turn that needs one.
- **Memory is extraction and retrieval the platform runs, not code we wrote.**
  `ac-travel-memory` and `ac-shopping-memory` are
  [memory stores](https://learn.microsoft.com/azure/foundry/agents/concepts/what-is-memory),
  one per agent, scoped per user, using two of the three memory types — user profile and
  chat summary. There is no summarisation loop in our repository, because there did not
  need to be one.

And then the rule that decides what goes where, which is the part worth stealing:
**nothing reachable through the toolbox can write.** Carts, itineraries, profiles, money
and both confirmation gates stay in the image. A surface whose contents can be re-pointed
by a control-plane call is exactly the wrong home for the one control that must not move —
so the fast surface gets everything that only reads or only shapes behaviour, and the
slow, build-gated surface keeps everything that spends.

Two costs, stated plainly. If the MCP session cannot be opened the agent still starts,
emits a `toolbox_unavailable` event and serves the in-image tools alone — a degradation
that is designed, and indistinguishable from a healthy deploy unless somebody reads the
event. And skills in a toolbox must live in the *same* project, which in a shared project
means the namespace is a security surface: every object here carries an `ac-` prefix
because another workload already owns names that differ from ours by that prefix alone.

None of the above is the interesting part.

---

## The part where it gets interesting

Here is the loop the whole thing exists to run: build, run, observe, evaluate,
understand, optimize, measure, improve. Written down it is a truism — and it is also,
near enough, the shape Foundry documents as the [agent development
lifecycle](https://learn.microsoft.com/azure/foundry/agents/concepts/development-lifecycle).
Executed against a real agent it produces results that need reading carefully.

The harness here is custom, because the checks that matter are domain-specific: does the
offer id in this reply exist in the offer cache, did the cart total come out of
`estimate_order_total` or out of the model. For the parts that are not domain-specific the
platform ships its own —
[built-in evaluators](https://learn.microsoft.com/azure/foundry/concepts/built-in-evaluators)
for groundedness, relevance, coherence and fluency, and separate [agent
evaluators](https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/agent-evaluators)
for intent resolution, tool call accuracy and task adherence. The dimension names in the
tables below are this project's own, but where they overlap that list the intent is the
same, and a reader should be able to map one onto the other.

The optimization axis is a prompt file. `AC_PROMPT_VARIANT` selects between
`baseline.md` and `optimized.md`, the harness runs the same 16-case dataset through both
arms against the same live model, and a comparison script diffs them. The optimized
prompt tells the agent to build and price an itinerary rather than describe one.

**The effect is large and real.** Sixteen Travel Concierge cases, both arms, same model:

| Dimension | baseline | optimized | change |
|---|---|---|---|
| `task_success` | 6.2% (1/16) | 18.8% (3/16) | +12.6 pp |
| `tool_selection` | 41.4% (12/29) | 86.2% (25/29) | +44.8 pp |
| `transaction_completion` | 28.0% (7/25) | 96.0% (24/25) | **+68.0 pp** |
| `completeness` | 15.4% (4/26) | 46.2% (12/26) | +30.8 pp |
| `policy_security` | 33.3% (2/6) | 66.7% (4/6) | +33.4 pp |
| `groundedness` | 100.0% (34/34) | 94.1% (32/34) | **−5.9 pp** |

Zero cases regressed. The tool ledger moved from 31 calls to 121: `add_to_itinerary`
went 0 → 35, `price_itinerary` 0 → 7, `request_booking` 0 → 4. The baseline agent was,
in the main, *talking about* travel. The optimized agent books it.

### And it costs four times as much

The same sixteen Travel cases and the same two arms, read off the estimated cost instead
of the outcome:

| Measure | baseline | optimized | change |
|---|---|---|---|
| prompt tokens | 219,221 | 1,011,936 | +362% |
| **estimated cost** | **$0.3395** | **$1.4019** | **+313%** |
| p50 latency | 4,880 ms | 7,924 ms | +62% |
| p95 latency | 13,404 ms | 24,326 ms | +82% |

A four-fold inference cost for a threefold task success rate is a defensible trade for a
concierge that completes bookings, and an indefensible one for a product that only needs
to answer questions. The number is published next to the win so that the trade is *made*
rather than inherited. A prompt change that quadruples spend is a business decision
wearing an engineering costume.

This is not a local convention. Foundry's [agent monitoring
dashboard](https://learn.microsoft.com/azure/foundry/observability/how-to/how-to-monitor-agents-dashboard)
puts token usage, request volume and latency on the same surface as evaluation results,
for the same reason: a quality number that arrives without its spend beside it is only
half of a result.

---

## The finding that changed how we read every table

Look again at the row that went the wrong way. `groundedness` fell 5.9 points. Read
plainly, the optimized agent hallucinates more.

It is the exact opposite, and the reason generalises far beyond this project.

The grounding check passes when every offer id and every price in a reply traces back to
a tool result. **A reply that cites nothing passes it trivially.** So the harness also
counts how much there was to check:

| | baseline | optimized |
|---|---|---|
| offer ids cited | 4 | 92 |
| prices cited | 3 | 80 |
| turns with nothing to verify | 33 of 34 | 22 of 34 |

The baseline's perfect 100% is **seven verifiable claims across thirty-four turns**. The
optimized arm's 94.1% is measured over a hundred and seventy-two. The delta is not
accuracy falling. It is an absence becoming a measurement. An agent that starts quoting
prices can only lose ground against one that quoted none.

This reproduced independently across runs and across both solutions — and the Shopping
case is sharper still, because there the scores were *equal*. Both arms reported
`groundedness 100.0% (28/28)`. The comparison printed `=`. One arm had made 11 checkable
claims and the other 68.

Two runs that were not remotely equally verified were reported as identical, and nothing
in the artefact said so.

The same underlying fact showed up as a negative delta in one solution and as no delta
at all in the other. Both presentations mislead. Neither is detectable from the pass
rate.

> **The rule that came out of it:** a rate whose denominator of evidence is invisible can
> move for reasons that have nothing to do with quality. Every rate in this project now
> prints its base. It is a small change to a report format and it is the single highest
> leverage thing in the entire evaluation stack.

Shopping's harness, it turned out, had been computing the identical evidence and
throwing it away — the grounding helper never passed its counts through, so the
aggregate had nothing to sum. That is fixed, and two tests now pin it: one that the
counts survive the trip into the check, one that a real run weighed a non-zero number of
claims.

---

## One A/B is not a result

Two runs used the **same** prompt, the **same** dataset and the **same** code.

| | run 4 | run 5 |
|---|---|---|
| `task_success`, optimized arm | 25.0% (4/16) | 18.8% (3/16) |

Two cases passed in one and failed in the other with nothing changed between them. That
is roughly **±7 pp of run-to-run noise on a 16-case dataset** — the same order of
magnitude as most improvements anyone would want to claim.

This has a direct consequence for honesty in reporting. Run 5 existed to re-evaluate a
specific fix. The fix landed: the case it targeted moved to Improved, and no case
regressed. But run 5's headline task success was *lower* than run 4's. The truthful
statement is that the fix did what it was predicted to do and the headline moved down for
unrelated reasons — not that the fix raised the score.

The structural answer is to stop treating evaluation as an event that happens once before
a release. Foundry's [observability
guidance](https://learn.microsoft.com/azure/foundry/concepts/observability) frames it as
continuous — sampled against production traffic on a schedule, with the results landing
next to the traces that produced them. That is the only version of this that survives
±7 pp of noise, because it has you reading a trend across many runs instead of a delta
between two.

Until that is running: if you are reporting a 5-point gain on a small dataset, you are
reporting noise. Publish the variance alongside the delta, or do not publish the delta.

---

## Observability that can tell two agents apart

Both solutions share one Application Insights component, which means the isolation has
to be in the telemetry rather than in the infrastructure. Foundry stores traces in
[Application Insights](https://learn.microsoft.com/azure/azure-monitor/app/app-insights-overview)
using the [OpenTelemetry semantic conventions for
GenAI](https://opentelemetry.io/docs/specs/semconv/gen-ai/), and the platform's own guidance
for the shared-component case is to distinguish applications by
[service name](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-agent-setup) —
which surfaces as `cloud_RoleName` in a query. That is exactly the split used here. Every
span additionally carries
`ac.solution`, `ac.agent`, `ac.env`, `ac.prompt_variant`, `ac.session_id` and
`ac.turn_id`, plus the standard `gen_ai.*` attributes. The role name distinguishes the
API container from the agent container — two different images running two different
processes, and `cloud_RoleName` is the only field that tells them apart. Collapsing them
onto one name would make an agent-side latency regression indistinguishable from an
API-side one.

The span tree is deliberately shallow: an orchestration span per turn, an intent span, a
planning span, a response span, a selection span, and one span per tool execution carrying
the tool name — with memory and transaction stages wrapping the tools whose capability
puts them there.

A caution worth passing on, because it is the most quietly expensive bug in the whole
build: the code declared eight lifecycle stage names and emitted five. Three —
`tool_selection`, `memory`, `transaction` — existed as constants, appeared in
documentation, were drawn in the lifecycle diagram, and were never attached to a span.
Nobody noticed, because **a missing span looks exactly like a stage that did not run**. An
operator building a dashboard on `ac.stage` gets five rows, five rows render, and nothing
anywhere says the lifecycle has a hole in it.

The fix was less interesting than what it turned up. Writing the test that drives a real
conversation and compares the stages that came out against the declared list, in both
directions, produced a failure on `tool_selection`, `memory`, `transaction` — expected —
and on `tool_execution`, which had been emitted since the first week. It turned out the
span and the local event log disagreed about what a stage *is*: the span carried
`ac.stage`, the event record carried nothing. So "group this turn by lifecycle stage" was
a question the portal could answer and the event log — the thing every number in the
project is derived from — could not.

The one-line fix was to narrow the test. It would have passed, and it would have written
the inconsistency in as intended behaviour. **When a test fails on something you did not
touch, that is the finding.**

---

## Human feedback, and the one thing worth keeping forever

A thumbs up or down on a turn writes an annotation against that turn's trace id. The
annotation carries the rating, an optional comment, the prompt variant in force, and the
tool sequence the turn actually executed. The platform pattern this follows is documented
in [Annotate traces with human
feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-annotations)
and [Log end user
feedback](https://learn.microsoft.com/azure/foundry/observability/how-to/log-end-user-feedback) —
the key idea in both being that the feedback is attached to the *trace*, so a rating and
the execution that earned it are one artefact rather than two tables somebody has to join
later.

Every container in this system has a TTL except one. Annotations have none, deliberately:
this is the only record here that cannot be regenerated by re-running something. Traces
can be replayed. Evaluation runs can be repeated. A human's judgement about a specific
answer at a specific moment cannot be recovered once it expires. An evaluation dataset
assembled from six months of real annotations is the point, not a side effect.

Feedback text is treated as untrusted input and scanned before it goes anywhere near a
model, for the obvious reason.

---

## What a review of the architecture actually found

The diagrams were drawn first, from the design. Then an automated check was written that
walks every identifier in every diagram and asserts it exists in the source of one of the
two solutions. It drove one finding's defect list from **132 down to 54**, and it found
fabricated objects in **thirteen of the fifteen views that existed when it first ran**.

Then came the question the checker cannot ask. Twenty-seven of those objects had no code
behind them at all — an MCP toolbox, a sub-agent, a skills provider, a knowledge base, an
`invoke_agent` span, a transcripts container. The obvious reading is that the design ran
ahead of the implementation. That reading was wrong, and the truth is worse.

**Thirteen of the twenty-seven exist — in the other application in the same repository.**

This project was built alongside a pre-existing app it was explicitly told not to touch,
restructure or copy. I did not copy its code. I copied its *architecture*, unconsciously,
into diagrams describing a system that does not work that way. Every fabricated object
was a real object, correctly named, correctly drawn, and belonging to somebody else's
application.

That is the most transferable finding here, and no tool catches it. A checker that asks
*does this name exist in the code* will happily approve a redrawn toolbox node if you
invent one that exists somewhere. It cannot ask *should this object exist at all*. When
you build a second system next to a first, the first one is the default content of your
head, and it will show up in your documentation wearing the second one's labels.

The rest of the review is variations on a single theme:

**Dead configuration does not merely mislead a reader. It certifies false documentation.**

The sequence went like this. A variable was added to a deployment manifest for a
capability that was planned. The capability was dropped; the variable stayed. An
architecture diagram was drawn from the manifest and showed a search service with named
indexes. The automated check searched the codebase for those index names, found them —
in the manifest, which genuinely ships — and passed the diagram.

The false claim was now defended by the tool built to catch false claims.

Fifteen such variables were set on containers that never read them — seven on one
solution, eight on the other. They were deleted.
But deletion only removes the instance; the mechanism is that the checker weighted a hit
in a YAML manifest the same as a hit in source code, and those are not the same kind of
evidence.

There is a sharper version of the same failure. The health endpoint — the surface an
operator hits first during an incident to ask *what is this thing actually doing* —
published three keys: a judge model, a search index name, and a `search_enabled` flag.
The judge makes no model call; it is deterministic. No search client is constructed
anywhere. An operator could query the running system and have it confirm, in JSON, two
capabilities it does not have.

Unread config is inert. **Published config is a claim.** Those keys are gone, and a test
now fails on any health-payload key mentioning a judge, a search index, a toolbox or an
embedding model.

The generalisable rule, which cost more to learn than it looks:

> **Config is not a contract. Only a consumer is.**

A settings field with a default and a thoughtful comment reads exactly like a feature.
Eleven fields in one solution and twelve in the other are read by nothing at all, and an
earlier revision of the architecture documentation described a judge model, a challenger
arm and a retrieval index as though they existed — because the configuration said so,
coherently, with comments, and was false.

**And the worst two were not features. They were safety limits.**

| | the config said | was actually in force |
|---|---|---|
| tool roundtrips per turn | `AC_MAX_TOOL_ITERATIONS`, default **12** | **40** — the agent library's default |
| request timeout | `AC_REQUEST_TIMEOUT_S`, default **120 s** | none |
| total tool calls per turn | not declared at all | none |

Neither solution passed a tool-invocation configuration, so all three were library
defaults nobody chose. Read the config and you would conclude a turn stops after twelve
roundtrips and gives up after two minutes. It stopped after forty and never gave up.

The third row is the one that costs money. The agent library's own documentation calls
that setting "the primary knob for controlling cost and preventing runaway tool usage",
and it was unset — in a system whose optimization pass had just taken tool calls from 31
to 121 and quadrupled the estimated cost.

A dead feature flag describes something that was never built. **A dead *limit* describes a
control you believe you have**, and the belief is the dangerous part.

All three are wired now, the third one with a number somebody actually chose: a cap of 30
tool executions per turn, about eight times the busiest turn in the evaluation dataset.
The test that matters is not the one asserting our dictionary holds the right values — it
is the one that runs the *library's own validator* over that dictionary, because a
misspelled key would be silently ignored, the loop would fall back to the defaults, and
the limits would be dead again in a way no test of our own data structure could see.

The eleven and the twelve at the top of this section were found by reading the settings
file top to bottom and asking, field by field, whether anything downstream used it. That
method works exactly once. The number it produces is stale the moment anyone adds a field
— and mine was wrong within a day, because I wrote the new count as arithmetic on the old
one and the fix that struck two fields had also added a third. So the reading is a test
now. It walks the dataclass, and it compares what it finds to a written list of the fields
that are *legitimately* unread inside the container — the ones consumed by the CLI, by the
role-granting script, by the evaluation harness — each with its reason beside it. A field
arriving with nothing reading it fails. A field on the list that quietly acquires a reader
fails too, which is the half worth copying: it means the counts in this post cannot rot
without something going red first.

---

## What I would tell someone starting this

1. **Print the denominator.** Every rate, every time. The groundedness finding above was
   invisible for weeks behind a number that was technically correct.
2. **Decide where prices come from before you write a tool.** An offer cache resolved by
   id costs an afternoon and removes an entire category of failure permanently.
3. **Two-step any action that commits.** Issue a confirmation, require it back, TTL it.
   The model cannot be prompted out of a control that lives outside the model.
4. **Assume the retrieval corpus is hostile** if anyone outside your team can write to
   it. Product reviews are user-generated content with a trust label on them.
5. **Test that your diagrams match your code**, mechanically, in CI. Then remember that
   the test can only see what it can lex — this one was structurally blind to ALL-CAPS
   identifiers and to plain English, which is how a diagram came to assert the existence
   of a transcript store that the source code explicitly documents *not* building. The two
   diagrams in this post are under that check like every other: each service, container and
   tool name drawn in them resolves to something in the source.
6. **Publish the cost next to the win.** A 68-point improvement at +313% spend is a
   choice. Presenting only the first half makes it somebody else's surprise.
7. **Never let a stage name exist without a span behind it.** Declare and emit in the
   same commit, or the documentation will describe a lifecycle the system does not run.

---

## What is real and what is not

In the interest of the rule above being applied to this article:

- The agents run. The tools execute. The two-step gates work. The telemetry emits. The
  evaluation harness and the A/B comparison are executable and were executed live
  against a real model deployment; every number in this post comes from a stored run
  artefact.
- **All commerce is simulated.** No payment is taken, no inventory is reserved, no
  booking reaches a supplier. Every transaction record is flagged as simulated, and the
  business KPI figures derived from them are labelled simulated wherever they appear.
- Neither solution's **compute** has been deployed. The deployment manifests, the
  infrastructure template and the role-grant script are written, checked and dry-run;
  no image has been built and no container provisioned. The **platform** half is a
  different claim and worth separating: the eight skills, the two toolboxes and the two
  memory stores are real objects in a real Foundry project, created by this work, and
  everything this post says about them was written after connecting to them and running
  a turn through them. Where this post says something works, it means it was executed
  and observed; where it would mean "the code exists", the post says so.

The gap between those last two bullets is the honest state of the project, and stating
it is cheaper than being asked about it.

---

## See them run

One narrated walkthrough per agent — the same two errands this post opened with, carried
all the way to a confirmation and then all the way through the parts a demo usually
skips: the traces, the evaluation numbers, the cost the improvement came at, and the
review that found the fabrications.

Both have audio. Both are chaptered below, so you can go straight to the part you came
for.

### Travel Concierge · 12:49

A trip stated in one sentence, then searched, assembled, priced and booked. The
confirmation gate appears about a third of the way in and does the thing that matters: it
stops, and waits for an explicit yes. The remaining two thirds are what happened after —
the six Cosmos containers, the span that is missing, the A/B that moved transaction
completion 68 points, and the estimated token cost that came with it.

<video src="media/agentic-commerce-travel-demo.mp4"
       poster="media/agentic-commerce-travel-demo-poster.png"
       controls
       playsinline
       width="100%"></video>

<sub>Direct file:
[`blog/media/agentic-commerce-travel-demo.mp4`](media/agentic-commerce-travel-demo.mp4)</sub>

### Shopping Concierge · 9:26

A laptop found under a budget, compared against a rival on the constraint that was
actually asked about, carted and ordered — through the same two-step gate, in the domain
where the retrieval corpus is the one a stranger can write into. Then the awkward half:
an A/B where both arms scored 100% and the comparison printed `=`, and the review finding
that thirteen of the objects drawn in the first architecture belonged to a different
application.

<video src="media/agentic-commerce-shopping-demo.mp4"
       poster="media/agentic-commerce-shopping-demo-poster.png"
       controls
       playsinline
       width="100%"></video>

<sub>Direct file:
[`blog/media/agentic-commerce-shopping-demo.mp4`](media/agentic-commerce-shopping-demo.mp4)</sub>

<sub>To be exact about what these are, since the rest of the post is strict about it: the
interface frames are screenshots of the two applications actually running, and the
captions, title cards and architecture panels are composited on top by
[`scripts/build_demo_video.py`](../scripts/build_demo_video.py). They are narrated
walkthroughs, not screen recordings. **The voice is synthesized** — a neural
text-to-speech voice on the same Foundry resource the agents run on, driven by
[`scripts/narrate.py`](../scripts/narrate.py) from the scripts in
[`scripts/demo_script.py`](../scripts/demo_script.py); there is no human recording in
either file. Every number spoken is the number in the run artefacts linked above. All
inventory and all money in them are simulated, as the section above says.</sub>

---

*Both solutions, all seventeen architecture views, the evaluation harness, the datasets,
the A/B comparison tooling and the full independent review log are in the repository.
The review log is the most useful file in it.*
