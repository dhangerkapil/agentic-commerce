# Tool orchestration

## Current optional coordinator and guardrails

Each API or hosted runtime has its own coordinator and four specialists.
Decision-1 selects the actual first handoff, scores retrieved candidates and
checks proposed mutations. Those numerical results never grant authorization.
The additional default-off guards screen original input/session facts and every
tool or specialist result, then assess the buffered final answer for safety,
groundedness and helpfulness.

Result-screening capacity is reserved before a domain operation. Only actual
domain results contribute factual grounding evidence; specialist summaries do
not. A failure after a completed write requires reconciliation, not rollback or
replay. Shared call, byte and deadline bounds still apply.
See the [guardrail contract and local evidence](../docs/12-decision1-rollout-and-evaluation.md).
The following 44-function catalogue describes domain tools, not an agent count;
the historical diagram does not depict the new guards.

## Domain tool surfaces

**The agent has two tool surfaces, and they move on different clocks.**

- **44 async Python functions compiled into the container image** — 20 travel, 24
  shopping. Changing one of these (adding it, renaming it, altering a line of the
  docstring the model reads) means a container build, an image push and a new agent
  version.
- **A versioned Foundry toolbox, resolved over MCP** — `ac-travel-tools` and
  `ac-shopping-tools`, each carrying read-only web context and four skills attached by
  reference. Changing one of these means a `publish`, and a running agent picks it up.

Which surface a tool sits on is a **trust decision, not a packaging one**. Nothing
reachable through the toolbox can spend money or mutate a trip, a cart or a profile. A
surface that can be re-pointed by publishing a new version is the wrong place for the
one control that must not move — so the slow, build-gated surface holds every tool that
writes, and the fast, publish-gated surface holds everything that only reads or only
shapes how the model behaves.

In-image tools are registered first, so a toolbox that publishes a colliding name loses.

> **Corrected.** This page used to open "There is no toolbox, no tool protocol, no
> plugin host and no skills service." That was accurate until the two toolboxes were
> published, and it survived in the prose for a while after the diagram was fixed. The
> catalogue below is unchanged and still describes the 44 in-image tools; what changed
> is that they are now the larger half of the surface rather than the whole of it.

---

## The catalogue, grouped by what a call can reach

![Two tool surfaces: a Foundry toolbox with its skills and memory, and 44 in-image tools in three trust tiers](img/04-tool-orchestration.png)

<sub>Source: [`drawio/04-tool-orchestration.drawio`](drawio/04-tool-orchestration.drawio)
· [SVG](img/04-tool-orchestration.svg)</sub>

The three tiers are not a taxonomy someone imposed on the catalogue. They were derived
by walking the call graph from each of the 44 tools to every `store.upsert`,
`store.delete` and `store.save_profile` call site in its package, following helpers
across modules and respecting the branch conditions that guard them. A tool's tier is a
statement about reachability, not about its name.

| Tier | What a call can reach | Travel | Shopping |
|---|---|---:|---:|
| **1** | Returns information. Persists nothing. | 8 | 7 |
| **2** | Writes the session offer cache, and nothing else. | 3 | 6 |
| **3** | Writes durable state, or money. | 9 | 11 |

### Tier 1 — returns information, persists nothing

These functions do not mutate domain state or require transaction confirmation.
That classification does not authorize automatic retries: the guarded turn must
still respect ownership, halt state, original deadline and remaining call budget.

| Travel | Shopping |
|---|---|
| `get_trip_state`, `price_itinerary`, `estimate_trip_cost`, `compare_offers`, `get_booking`, `recall_preferences`, `search_destinations`, `get_destination_details` | `view_cart`, `estimate_order_total`, `get_order`, `recall_preferences`, `list_categories`, `discover_categories`, `summarise_reviews` |

`search_destinations` and `get_destination_details` are here rather than in tier 2
because destination discovery returns places, not priced offers — there is nothing to
cache, because nothing was quoted.

### Tier 2 — writes the session offer cache, and nothing else

| Travel | Shopping |
|---|---|
| `search_flights`, `search_hotels`, `search_activities` | `search_catalog`, `search_by_budget`, `get_product`, `check_availability`, `compare_products`, `recommend_for_need` |

A search **writes**, and that is the single most surprising row in the diagram. Each of
these tools ends in `offercache.remember(rows, kind=…)`, which persists the priced items
it just showed into the session's `sessions` document with a one-hour logical TTL and a
Cosmos-native TTL of twice that.

It is there so that the next turn can resolve *"add the second one"* without the model
restating a price. That is also the reason `add_to_cart` takes a **sku and a quantity and
no price at all**, and `add_to_itinerary` takes an offer id rather than a fare: the
authoritative number is read back out of the cache server-side. A price the model can
type is a price an injected review can change.

The cache is its own container rather than a field on the profile because the profile is
point-read on every turn that consults memory, and this data turns over every few
minutes.

### Tier 3 — writes durable state, or money

| Travel | Shopping |
|---|---|
| `create_itinerary`, `add_to_itinerary`, `remove_from_itinerary`, `generate_day_plan`, `check_budget`, `remember_preference`, `forget_preference`, `request_booking`, `confirm_booking` | `add_to_cart`, `update_cart_quantity`, `remove_from_cart`, `clear_cart`, `apply_promo_code`, `check_budget`, `remember_preference`, `forget_preference`, `request_checkout`, `confirm_checkout`, `cancel_checkout` |

Everything the confirmation gate, the injection defence and the transaction KPIs key on
is in this tier, and nothing outside it can move money or leave a mark that outlives the
session.

**`check_budget` is here because it *can* write, not because it always does.** Supplying
a `budget_usd` that differs from the stored one persists the new ceiling onto the
itinerary ([`tools/budget.py:79`](../travel-concierge/src/travel_concierge/tools/budget.py)).
A tool whose name begins with *check* and which writes is exactly what a trust tier has
to catch, and it is caught because the tier is assigned by reachability rather than by
the verb in the name. Two earlier attempts at this classification got it wrong in both
directions — see [below](#how-this-classification-was-checked).

---

## The two-step transaction

Both solutions commit in two tools rather than one tool with a `confirm=True` parameter.
The alternatives were rejected for reasons worth stating:

- **A boolean parameter is a parameter the model fills in.** Every downstream defence
  would then rest on the model choosing not to pass `True`, which makes consent a
  property of the prompt. Prompts get talked around — that is what an injection *is*.
- **A confirmation the model can mint is not a confirmation.** `request_booking` /
  `request_checkout` return an opaque `cnf-…` id from `secrets`, written to the
  `confirmations` container with a server-side TTL (`AC_CONFIRMATION_TTL_S`, default ten
  minutes). The model cannot produce one, cannot guess one inside the TTL, and cannot
  reuse one.
- **Consent is bound to an amount.** The confirmation record stores the itinerary or cart
  id *and the total that was quoted*. If either changes between "please confirm $412.80"
  and the user agreeing, redemption is refused with `amount_changed`. In a shopping flow
  that window is wide open by design: *"yes, and add the case"* is a normal thing to say,
  and it changes the total.

The turn boundary itself is enforced above the tools, in the planner: the user's assent
has to arrive as its own message. Two tool calls inside one turn is the agent confirming
on the user's behalf, which is precisely the failure the two-step exists to prevent.

### Redeem by delete

`confirm_checkout` deletes the confirmation document **before** it writes the order
([`tools/checkout.py:253`](../shopping-concierge/src/shopping_concierge/tools/checkout.py)),
and `confirm_booking` does the same. The delete is the atomic step, and the ordering is
deliberate: a crash between the delete and the write loses an order, which is loud and
recoverable. The other ordering leaves a window in which a retry — a network blip, an
impatient user, a model that calls the tool twice — commits twice against one consent.

The order is written from the **stored quote**, not from a re-priced cart, so the record
says what was agreed to rather than what the catalogue said a moment later. Both write
`simulated: true`: **no reservation is held, no payment processor exists, and nothing is
charged.**

### Only shopping can walk backwards

Shopping has `cancel_checkout`; travel has no `cancel_booking`. That asymmetry is real
and visible in the counts — nine transaction-capable tools in travel against eleven in
shopping — and it is a gap rather than a design. A gate a user can only walk forward
through is not a gate: leaving the confirmation to expire works, but it leaves a live
authorisation in the store for the rest of its TTL after the one person who could grant
it has refused. Travel currently relies on expiry alone.

---

## Capability is a second axis, and it is not trust

Every tool also carries a **capability** label, declared in the registration decorator
and exposed as `tools.CAPABILITY`. Nine per solution:

| Travel | | Shopping | |
|---|---:|---|---:|
| `itinerary` | 5 | `cart` | 5 |
| `budget` | 3 | `transaction` | 4 |
| `memory` | 3 | `budget` | 3 |
| `transaction` | 3 | `memory` | 3 |
| `discovery` | 2 | `search` | 3 |
| `activities`, `comparison`, `flights`, `hotels` | 1 each | `discovery`, `recommendation` | 2 each |
| | | `catalog`, `research` | 1 each |

The label is what the evaluation suite scores *tool selection* against — "did the agent
reach for a discovery tool while the traveller was still deciding where to go?" — and
what the UI groups its activity feed by. Scoring against the label rather than the tool
name is what lets a tool be renamed or split without invalidating a dataset.

**The two axes are orthogonal, and reading one as the other is a mistake the diagram is
drawn to prevent.** Within a single capability:

- `budget` contains `price_itinerary` (tier 1) and `check_budget` (tier 3).
- `cart` contains `view_cart` (tier 1) and `add_to_cart` (tier 3).
- `memory` contains `recall_preferences` (tier 1) and `remember_preference` (tier 3).
- `transaction` contains `get_order` (tier 1) and `confirm_checkout` (tier 3).

Capability answers *what is this call for*. The tier answers *what can this call do*. A
confirmation gate keyed on capability would gate reading a cart; one keyed on the tier
gates exactly the eleven things that can change it.

---

## What a call reaches

One Cosmos account, one database per solution, six containers each, every one
partitioned on `/userId`:

| | Travel — `ac-travel` | Shopping — `ac-shopping` |
|---|---|---|
| Domain state | `itineraries`, `bookings` | `carts`, `orders` |
| Shared shape | `profiles`, `sessions`, `confirmations`, `annotations` | `profiles`, `sessions`, `confirmations`, `annotations` |

**No tool holds a Search client**, and no tool can reach the other solution's database —
the `store` layer takes its database name from `cfg.cosmos_database`, which is
`COSMOS_DATABASE` and has no default, and no tool signature anywhere carries a parameter
that could override it. The user is read from a context variable bound by middleware,
never from a tool argument.

`sessions` and `confirmations` carry a per-item TTL because both are worthless once
stale. `annotations` deliberately has none: a human's feedback on a trace outlives the
trace it is about, which is the whole point of collecting it — see
[08](08-evaluation-and-lifecycle.md).

Nothing here stores what was *said*. The event log records what the agent *did*, which is
why `judge.py` scores traces rather than conversations.

---

## How this classification was checked

Worth recording, because the first two attempts were both wrong and both were
plausible.

1. **Looked only for `store.upsert` in each tool's own body.** Reported the entire cart
   surface as read-only, because every cart tool persists through `cart._save`.
2. **Followed helpers, but not branch conditions.** Reported `view_cart` as a write,
   because `cart._current` contains an upsert reachable only when the caller passes
   `create=True` — which `view_cart` does not.

A diagram claiming `add_to_cart` changes nothing, or that looking in a cart writes to it,
would have been worse than no diagram at all. Both errors were caught by checking a
surprising answer against the source instead of publishing it, and the third walk —
cross-module and guard-aware — is what the tiers above come from.

---

## What this shows and what it deliberately omits

**Shows:** the complete tool catalogue for both solutions, the trust tier each tool
belongs to and how it was derived, the two-step transaction, the capability axis and why
it is not the trust axis, and every container a tool call can reach.

**Omits:**

- **Argument schemas.** The framework derives each JSON schema from the Python signature,
  so there is no second copy to pin here that could drift from the first. The
  architectural constraints on the signatures are stated as rules instead: no price
  parameter, identity injected rather than asked for.
- **Tool descriptions verbatim.** They are an optimization axis — see
  [08](08-evaluation-and-lifecycle.md) — so reproducing their text here would create a
  second source of truth that drifts silently.
- **Any third-party tool server this project stands up.** There is none. The one tool
  source outside the image is the Foundry toolbox, reached over MCP with the agent's
  managed identity, and the only thing inside it that leaves the subscription is a
  read-only web connection the project already had. Three of its ten tools are
  allow-listed; page fetch is deliberately not one of them, because a fetched page is an
  injection carrier and a skill cannot police bytes the model has already read.
- **The toolbox's own tool arguments.** Its contents are versioned outside this
  repository and the default moves on publish, so pinning their schemas here would
  create exactly the drift this page exists to avoid. What is pinned instead is the
  allow-list and the trust rule: nothing on that surface writes.
- **Retry, timeout and circuit-breaker policy per tool.** A tool failure surfaces to the
  planner as a failed tool call with a structured remedy and is handled there. There is
  no separate resilience layer, and no queue or broker exists to add one — see
  [03](03-agent-runtime-architecture.md) for what the runtime does instead.
