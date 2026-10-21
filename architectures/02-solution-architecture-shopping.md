# Solution architecture — Shopping Concierge

Agent: **`shopping-concierge-agent`**

The optional Decision-1 path uses a coordinator plus offers, inventory,
cart/pricing and orders specialists in each separate API/hosted runtime. Its new
input/session-fact, result and final-answer guards are local and default off;
the existing D136 candidates do not contain them. See the
[current runtime contract](03-agent-runtime-architecture.md) and
[rollout evidence](../docs/12-decision1-rollout-and-evaluation.md).

The task: purchase intent → product discovery → comparison → constraints and
preferences → recommendation → tradeoff explanation → cart → sandbox checkout →
order summary.

That is a **comparison task that ends in a transaction**. The cart survives across
turns, the total is recomputed from stored lines, and checkout is gated behind an
explicit confirmation. The architecture is shaped by those three facts.

> **This page was rewritten.** An earlier version of it described a system this
> repository does not contain: a separate static web host, an Entra sign-in in the
> BFF, a Foundry IQ knowledge base over catalog and review indexes, retrieval
> mediated by the toolbox, sub-agents and model failover. Those claims were
> unsupported at that baseline review; the later optional specialist composition
> supersedes the former no-sub-agent finding. The baseline `.drawio` was corrected in the drift
> pass; this prose was not, and stayed wrong for a day longer than the picture it
> captions. Every claim below is a statement about a file, and the files are named.

---

## The solution

![Shopping Concierge solution architecture](img/02-solution-architecture-shopping.png)

<sub>Source:
[`drawio/02-solution-architecture-shopping.drawio`](drawio/02-solution-architecture-shopping.drawio)
· [SVG](img/02-solution-architecture-shopping.svg)</sub>

Reading the diagram: **green** is shopping-owned and created by this project;
**blue** is shared platform, reused and never created; **dashed amber** is
simulated. Application Insights, Entra ID, managed identities and the container
registry sit in the global band with no edges drawn to them — every component uses
all four, and drawing those lines would bury the request path. They get their own
views, [06](06-security-identity.md) and [07](07-observability.md).

The two boxes in **Request Surfaces** are peers. Neither calls the other. That is
the single most important thing in the picture, and the reason the agentic core is
drawn as its own column: both surfaces construct the same object in their own
process, and there is no network hop between a surface and the core.

---

## Component responsibilities

| Component | Name | Responsibility | Deliberately NOT responsible for |
|---|---|---|---|
| API + SPA | `ac-shopping-api` | One Container App. Serves the built React bundle as static files from its own origin, then answers `/api/chat`, `/api/chat/stream` and `/api/feedback` by calling the concierge in its own process | Calling the hosted agent. There is no outbound HTTP client in this service — it does not call the agent, because it *is* the agent |
| Hosted agent | `shopping-concierge-agent` | The same package built as a Foundry-hosted container. `host.py` serves the Responses protocol instead of FastAPI and constructs the identical concierge object | Serving the SPA, or degrading to the offline planner — this process refuses to start rather than answer from rules |
| Agentic core | Microsoft Agent Framework agent | Planning, tool orchestration, cart state, total arithmetic, the checkout gate | Holding a user id. That arrives in middleware and is read from a context variable |
| In-image tools | 24 async functions | Everything that writes durable state or computes money | Reaching the network. Not one of them holds an HTTP client |
| Toolbox | `ac-shopping-tools` | Read-only web context and four skills, resolved over MCP, re-versionable without an image build | Anything touching cart, money or order state. See [04](04-tool-orchestration.md) |
| Skills | four `ac-shopping-*` skills | Tradeoff explanation, budget discipline, checkout consent, injection defence — attached by reference, so promoting one reaches a running agent | Being a policy engine. A skill shapes behaviour; the gate in code enforces it |
| Memory store | `ac-shopping-memory` | Recall across sessions, extracted and retrieved by the platform, scoped to one user | The durable preference profile, which is a different thing written by in-image tools |
| Database | Cosmos DB database `ac-shopping` | `carts`, `orders`, `profiles`, `sessions`, `confirmations`, `annotations` | Being shared with `ac-travel`. Separate database, separate containers |

Every name in the middle column above was checked against the running system or the
file that declares it. The toolbox, its version, its allow-list, the skill names and
the memory store's two models were read back from the live project by
`scripts/_probe_platform_surface.py`, not from intent.

---

## The four decisions that shape this

### 1. The cart lives in Cosmos, and prices come from stored lines

A basket is edited over many turns — "make it two", "drop the cheaper one", "what
does that come to with the code". Keeping that in conversation history means every
edit re-reads the whole basket through a language model, and the total drifts: a
price quoted in turn 3 silently changes in turn 9 because the model re-derived it.

So the cart is a **document** with an id, read and written by in-image tools —
`add_to_cart`, `update_cart_quantity`, `remove_from_cart`, `clear_cart` and
`view_cart`. Every figure the shopper sees comes from the document.
`estimate_order_total` and `apply_promo_code` are arithmetic over stored lines, not
a language model adding up numbers it remembers.

There is a second-order consequence that is easy to miss. A **search** persists the
priced items it showed, keyed by session, with a TTL. That is what makes "add the
second one" resolvable a turn later without the model restating a price — and it is
why `add_to_cart` takes a SKU and a quantity and **takes no price at all**. A tool
that accepted a price would let a model that misread a comparison table write that
misreading into a cart. The cache is its own container rather than a field on the
profile, because the profile is point-read every turn and this turns over every few
minutes.

### 2. There are two tool surfaces, and the split is a trust decision

The agent's tools arrive from two places, and they move on different clocks:

- **24 Python functions compiled into the image.** They change with a build, a push
  and a new agent version. Everything that can spend money or mutate a cart is here.
- **A versioned Foundry toolbox, resolved over MCP.** It carries read-only web
  context and the four skills, and changes with a `publish`.

Nothing reachable through the toolbox can write state. A surface that can be
re-pointed by publishing a new version is the wrong place for the one control that
must not move. In-image tools are registered first, so a toolbox that publishes a
colliding name loses.

The web connection publishes ten tools and three are allow-listed here —
`WebIQ___web`, `WebIQ___news`, `WebIQ___images`. Page fetch is deliberately not one
of them: a fetched page is an injection carrier, and the injection-defence skill
cannot police bytes the model has already read. Shopping takes `images` where travel
takes `places`, because the questions differ; that divergence is the point of two
toolboxes rather than one shared one.

If the MCP session cannot be opened, the process still starts, records a
`toolbox_unavailable` guardrail event and serves the in-image tools alone. That
degradation is designed — and it is indistinguishable from a healthy deploy unless
the event is read, which is why it is an event and not a log line.

### 3. The catalogue is deterministic, because a comparison has to be reproducible

There is no Azure AI Search client anywhere in this package and no knowledge base.
The product catalogue ships in the image, and prices, stock and review summaries are
derived deterministically from the SKU. The same comparison returns the same answer
on every run, which is the only reason an A/B between two prompt variants measures
the prompt rather than the inventory.

A live catalogue would be a better product and a worse laboratory. This project
needed the laboratory.

### 4. Checkout is simulated, and says so in the data

`request_checkout` mints a single-use token into `confirmations` with a TTL;
`confirm_checkout` requires that reference back, consumes it and deletes it in the
same turn, so a replayed confirmation finds nothing to redeem. `cancel_checkout`
discards it. There is no payment processor, no card and no fulfilment. Every order
document carries `"simulated": true` and the confirmation text says so.

This is a scope boundary, not an unfinished feature. The architecture that matters
is the **gate** in front of the checkout — see
[06-security-identity.md](06-security-identity.md) — and that gate is identical
whether what sits behind it is a sandbox or a real payment system. Replacing the
sandbox changes one tool implementation; nothing upstream of it moves.

---

## Request path, in one line each

**Through the API surface — the path the demo takes:**

1. The browser loads the SPA from `ac-shopping-api`, same origin, no second host and
   no CORS surface.
2. The page calls `/api/chat` or `/api/chat/stream` with `x-client-user-id`. It
   holds no credential and never learns the Foundry endpoint.
3. `UserScopeMiddleware` binds the user and session id into a context variable. The
   store layer reads the id from there — a user id the model could pass as a tool
   argument would be an account-takeover primitive.
4. The concierge plans **in this process**, calls in-image tools for state and money
   and the toolbox for web context, and streams the answer back.
5. Every span carries `ac.solution = shopping`, `ac.agent` and `ac.env`, stamped at
   `on_start` by `SolutionSpanProcessor`.

**Through the hosted-agent surface:**

1. A Responses-protocol caller — the Foundry playground, or any SDK client — reaches
   the platform gateway.
2. The gateway forwards the headers it knows about plus anything prefixed
   `x-client-`. A custom header without that prefix arrives empty, which reads as a
   default rather than as an error.
3. The gateway invokes `shopping-concierge-agent`, `ResponsesHostServer` hands off to
   the same concierge object, and steps 3–5 above are identical.

The two lanes never cross. The API does not pass through the gateway.

---

## What this shows and what it deliberately omits

**Shows:** the full runtime path from browser to data, which resources are shared
versus created, both tool surfaces and the boundary between them, where the
simulation boundary is, and the six Foundry project objects this solution owns.

**Omits:**

- **Agent internals.** The cold-start order, the middleware, the process-wide clients
  and the tool-call wrapper are one box here on purpose.
  [03-agent-runtime-architecture.md](03-agent-runtime-architecture.md) opens it.
- **The tool catalogue.** Which tools exist and what each one is allowed to reach is
  [04-tool-orchestration.md](04-tool-orchestration.md).
- **Container and partition design.** [05-data-and-memory.md](05-data-and-memory.md).
- **VNet, Key Vault, API Management, Front Door, Service Bus, Event Hubs, Functions,
  AKS, Static Web Apps, knowledge bases and AI Search.** Not used, so not drawn. The
  API is reached directly, the agent is reached through the platform's own gateway,
  and the data plane is Entra-only, so there is no key to store.
- **A message broker or queue.** Every interaction is synchronous request and
  response. Nothing here is asynchronous, so nothing needs a queue.
- **A virtual network.** A Foundry-hosted agent does not run in one, so the container
  is omitted rather than drawn empty. A knowing deviation from the reference
  template, recorded as such.
- **Tenant-specific names.** The Foundry account and project, the Cosmos DB account,
  the Application Insights component and the container registry appear by role, never
  by name.
