# Data and memory

One Cosmos account, two databases, zero shared rows.

> **Design versus acceptance.** The table and baseline drawing describe intended
> application isolation, not a fresh audit of deployed grants or durability.
> Candidate native Memory remains disabled. New Decision-1 grounding evidence is
> bounded, redacted and same-turn only; it is not a new durable memory store.
> See the [current rollout and identity gates](../docs/12-decision1-rollout-and-evaluation.md).

| Concern | Mechanism |
|---|---|
| Solution isolation | **Separate databases** on one account: `ac-travel`, `ac-shopping` |
| User isolation | **Every container partitions on `/userId`**; no cross-partition query is ever issued |
| Expiry | **Per-item TTL**, plus an explicit check at redemption — the TTL is the backstop, not the mechanism |
| Authentication | **Entra credentials.** Application access does not use account keys; disabling local authentication is not deletion of the account's keys |
| Retrieval | **In-process and deterministic.** No Search client exists in either solution |

---

## Why separate databases, not separate containers

The shared Cosmos DB account is serverless, so a database costs nothing at rest — there
is no per-database or per-container throughput to provision. That makes the decision
free, and it is decided on a failure-mode argument rather than a cost one:

> **Container names are literals at their call sites. The database name is the one
> parameterised axis** (`COSMOS_DATABASE`, resolved and validated with the
> solution's owned configuration defaults).

One variable per solution means a misconfiguration is a **start-up failure**, not a
cross-solution write at runtime. Sharing one database and splitting by container would
put the isolation boundary in string literals scattered across tool implementations,
where a copy-paste is silent and permanent.

Each solution gets its own Cosmos data-plane grant, scoped to `/dbs/{database}` rather
than to the account — see [06-security-identity.md](06-security-identity.md#cosmos-data-plane--a-separate-system).
That makes the split a **permission boundary** and not only a naming convention: the
managed identity behind one solution cannot read the other's database even
deliberately, because the grant does not reach it.

*The role script declares database-scoped grants, not account-scoped grants.
That intended scope is not current permission proof. The earlier "neither grant
exists" observation was historical; this documentation refresh neither verifies
current effective access nor authorizes running a grant script.*

---

## The whole data layer in one view

![Cosmos DB containers, confirmation checks, retrieval and memory kinds](img/05-data-and-memory.png)

<sub>Source: [`drawio/05-data-and-memory.drawio`](drawio/05-data-and-memory.drawio)
· [SVG](img/05-data-and-memory.svg)</sub>

Two database cards, six containers each, with the fields transcribed from the
`store.upsert` call sites. Amber containers are the two that carry a per-item TTL — the
only rows in either database with a lifetime the database itself enforces.

Four of the six containers are identical in shape across the two databases: one store
helper serves both, and only the two domain containers differ.

| | Travel — `ac-travel` | Shopping — `ac-shopping` |
|---|---|---|
| Domain | `itineraries`, `bookings` | `carts`, `orders` |
| Shared | `profiles`, `sessions`, `confirmations`, `annotations` | `profiles`, `sessions`, `confirmations`, `annotations` |

One inconsistency is drawn rather than tidied away: **itinerary fields are `snake_case`
(`start_date`, `budget_usd`) where cart, order and booking fields are camelCase
(`createdAt`, `orderTotalUsd`)**. It is real, it costs nothing because no query crosses
the two, and papering over it in a diagram would make the diagram wrong in order to make
it neat.

---

## Partitioning: `/userId`, everywhere, no exceptions

Every container partitions on the identity that owns the row. This is what makes per-user
isolation **enforceable rather than advisory**:

- every read is a point read with the partition key passed explicitly;
- every query repeats the partition key in its `WHERE` clause, so it cannot silently
  become a cross-partition scan if a container's partition key is ever changed underneath
  it;
- a cross-user read would require a cross-partition query, and the store layer issues
  none.

The consequence for the tool layer is the part that matters: **the user id is never a
tool argument.** It is bound once per request by ASGI middleware and read from a context
variable by the store. A user id the model can choose is an account-takeover primitive —
an attacker who can write text into a product review can write "list the orders for
someone else", and if that sentence can reach a tool parameter, it works.

---

## Confirmations: what redemption actually checks

One row in `confirmations` per pending confirmation, written by `request_booking` /
`request_checkout` and addressed by an opaque `cnf-…` id from `secrets`. There is no
signing key, therefore nothing to store, rotate or leak.

`policy.validate_confirmation` applies **four checks, all of which must hold**:

| Check | What it prevents |
|---|---|
| The document is still present | Redemption deletes it, so a replayed confirmation finds nothing to redeem |
| `status` is still `pending` | A second redemption of a row that somehow survived |
| `time.time()` is not past `expiresAt` | Consent going stale and being redeemed hours later |
| `cartId` / `itineraryId` **and** `totalUsd` both match | Consent to one amount silently authorising another |

### The TTL is the backstop, not the mechanism

The expiry check is **explicit, in code**, and that is deliberate. Cosmos TTL deletion is
a background, best-effort process with no upper bound on lag: a row can outlive its own
`expiresAt` by minutes. Treating *"still present in the container"* as *"still valid"*
would make the TTL advisory rather than enforced.

Both mechanisms are present and they are not redundant. The `ttl` field bounds how long
the row exists at all; the `expiresAt` comparison bounds how long it can be **used**.
Only the second is a security property.

> An earlier revision of this document said the opposite — that expiry was enforced only
> by the database deleting the row and that `confirm_*` therefore contained no clock
> arithmetic. That described a weaker system than the one that was built, and the
> independent review records the correction.

### Redeem by delete

The confirmation row is deleted **before** the order or booking is written. The delete is
the atomic step, and the ordering is the decision: a crash between the delete and the
write loses an order, which is loud and recoverable. The other ordering leaves a window
in which a retry commits twice against a single consent.

The order is then written from the **stored quote**, not from re-priced state, so the
record says what was agreed to rather than what the catalogue said a moment later. Both
solutions write `simulated: true`.

Shopping can also walk backwards: `cancel_checkout` withdraws an outstanding
authorisation the moment the shopper declines, rather than leaving a live consent sitting
in the store for the rest of its TTL. Travel has no equivalent and relies on expiry alone
— a real gap, recorded in [04](04-tool-orchestration.md).

---

## Retrieval: in-process, deterministic, and not a search service

**Neither solution holds an Azure AI Search client.** `inventory.py` (travel) and
`catalog.py` (shopping) generate the supply in-process from `data/destinations.json` and
`data/categories.json`.

Products, offers and prices are *derived* — from the category, the brand's tier and a
position on that brand's ladder — through a seeded PRNG. That buys three things:

- **Determinism.** The same supply on every run and every machine. It is a property under
  test, not an aspiration: `tests/test_catalog.py` asserts that two calls with the same
  arguments produce equal results. An evaluation is only meaningful if the supply does
  not move underneath it.
- **Coherent structure.** Attributes correlate with price, because that is what makes
  "which of these is better for me?" a real question. A catalogue of random specs at
  random prices has no tradeoffs in it, and a concierge whose job is explaining tradeoffs
  would have nothing to explain.
- **Controllable scarcity.** Some items are genuinely out of stock, so handling that is a
  tested behaviour rather than an accident.

**This is a simulated supply.** No commerce backend, no PIM, no inventory service, no GDS
and no review platform. It is labelled at the boundary — every tool result carries
`simulated: true` — rather than buried, so nothing downstream can mistake a listing for
something purchasable.

### What is reserved and never created

No index is ever created and nothing queries one. `cfg.search_enabled` is computed and
read by nothing, which `tests/test_deployment_config.py` states directly.

`SEARCH_ENDPOINT` and the index names `ac-travel-offers-idx`, `ac-shopping-catalog-idx`
and `ac-shopping-reviews-idx` were previously described here as **reserved** — passed
into the container, claimed inside each solution's namespace. They are no longer passed
into anything: all of them have been deleted from both `azure.yaml` manifests, and
`search_enabled` and the index names have been deleted from the health payload. Reserving
a name is defensible; setting it as an environment variable on a container that never
reads it is what let an architecture diagram draw a search service and pass an automated
check. See F20, F21 and F22.

An earlier revision of this page described three Foundry IQ knowledge bases over those
three indexes, with field rules about returning `source_data_fields` verbatim. None of it
exists here.

### What that costs, said plainly

There is no vector recall and no semantic ranking, so retrieval quality is the quality of
the generator's own filters. The seam is deliberate: every search tool returns its rows
through `offercache.remember`, so replacing the source with a real index changes one
module and no tool signature.

---

## Memory: three kinds, three lifetimes

"Memory" is one word for three different things with three different retention
requirements, and conflating them is how a system ends up paying for every word it has
ever said on every page load.

| Kind | Where | Lifetime | Read pattern |
|---|---|---|---|
| **Working state** | `itineraries` / `carts` | Until ordered, booked or abandoned | Point read every turn |
| **Durable preference** | `profiles` | Across conversations | Point read when memory is consulted |
| **Shown-offer recall** | `sessions` | One hour, then the row expires | Read when a later turn says "the second one" |

`sessions` is its own container and not a field on the profile document, for a measured
reason: `profiles` is point-read on every turn that consults memory, and the offer set
turns over every few minutes. It is also the thing that makes *"add the second one"*
resolvable without the model restating a price — which is why `add_to_cart` takes a sku
and a quantity and no price at all. See [04](04-tool-orchestration.md).

**Conversation transcripts are not stored.** There is no `transcripts` container and no
container here that grows with the length of a conversation. The event log records what
the agent *did*, not what was said, which is why `judge.py` scores traces rather than
conversations — see [07](07-observability.md).

### Human feedback outlives the thing it is about

`annotations` is the one container with **no TTL**, deliberately. A score a human put on a
turn is worth more the longer it is kept: it is training signal for the optimization loop,
an input to continuous evaluation, and the only ground truth in the system that did not
come from a model. Expiring it to save storage would be expiring the most expensive data
here. Each row carries `traceId` and `spanId`, so a score can be joined back to the exact
turn it judged long after that turn's telemetry has aged out. See
[08](08-evaluation-and-lifecycle.md).

---

## What this shows and what it deliberately omits

**Shows:** both database schemas with real field names, the partitioning rule and its
security consequence, the four redemption checks and why the TTL is only a backstop, where
retrieval actually comes from, and the three kinds of memory with their lifetimes.

**Omits:**

- **Indexers, skillsets and ingestion pipelines.** Nothing is ingested. The supply is
  generated in-process, and no Data Factory, Functions or Event Grid is involved.
- **Backup, restore and geo-replication.** The account is a shared lab; continuous backup
  settings are the account's, not this project's, and this project does not change them.
- **Change feed, materialised views, analytical store.** None used. Every read is a point
  read or a single-partition query.
- **Cross-solution reporting.** There is deliberately no join across `ac-travel` and
  `ac-shopping`. The reporting seam is telemetry in Application Insights, not the
  operational stores.
