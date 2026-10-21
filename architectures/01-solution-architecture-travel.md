# Solution architecture — Travel Concierge

Agent: **`travel-concierge-agent`**

The optional Decision-1 path uses a coordinator plus offers, itinerary, budget
and booking specialists in each separate API/hosted runtime. Its new
input/session-fact, result and final-answer guards are local and default off;
the existing D136 candidates do not contain them. See the
[current runtime contract](03-agent-runtime-architecture.md) and
[rollout evidence](../docs/12-decision1-rollout-and-evaluation.md).

The task: trip intent → destination discovery → flights/hotels/activities search →
comparison → itinerary generation and modification → constraints and preferences →
budgeting and cost estimation → sandbox booking.

That is a **multi-step planning task with durable state**, not a conversation. The
itinerary survives across turns, the budget is recomputed from stored rows as it
changes, and the booking step is gated. The architecture is shaped by those three
facts.

> **This page was rewritten.** An earlier version of it described a system this
> repository does not contain: a separate static web host, an Entra sign-in in the
> BFF, a Foundry IQ knowledge base named `ac-travel-offers-kb` over an index named
> `ac-travel-offers-idx`, retrieval mediated by the toolbox, sub-agents, model
> failover and a tool called `update_itinerary`. Those claims were unsupported at
> that baseline review; the later optional specialist composition supersedes the
> former no-sub-agent finding. The `.drawio` view beside it remains a baseline view;
> this prose was not, and stayed wrong for a day longer than the picture it
> captions. Every claim below is a statement about a file, and the files are named.

---

## The solution

![Travel Concierge solution architecture](img/01-solution-architecture-travel.png)

<sub>Source:
[`drawio/01-solution-architecture-travel.drawio`](drawio/01-solution-architecture-travel.drawio)
· [SVG](img/01-solution-architecture-travel.svg)</sub>

Reading the diagram: **green** is travel-owned and created by this project;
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
| API + SPA | `ac-travel-api` | One Container App. Serves the built React bundle as static files from its own origin, then answers `/api/chat`, `/api/chat/stream` and `/api/feedback` by calling the concierge in its own process | Calling the hosted agent. There is no outbound HTTP client in this service — it does not call the agent, because it *is* the agent |
| Hosted agent | `travel-concierge-agent` | The same package built as a Foundry-hosted container. `host.py` serves the Responses protocol instead of FastAPI and constructs the identical concierge object | Serving the SPA, or degrading to the offline planner — this process refuses to start rather than answer from rules |
| Agentic core | Microsoft Agent Framework agent | Planning, tool orchestration, itinerary state, budget arithmetic, the booking gate | Holding a user id. That arrives in middleware and is read from a context variable |
| In-image tools | 20 async functions | Everything that writes durable state or computes money | Reaching the network. Not one of them holds an HTTP client |
| Toolbox | `ac-travel-tools` | Read-only web context and four skills, resolved over MCP, re-versionable without an image build | Anything that writes state or spends money. See [04](04-tool-orchestration.md) |
| Skills | four `ac-travel-*` skills | Itinerary craft, budget discipline, booking consent, injection defence — attached by reference, so promoting one reaches a running agent | Being a policy engine. A skill shapes behaviour; the gate in code enforces it |
| Memory store | `ac-travel-memory` | Recall across sessions, extracted and retrieved by the platform, scoped to one user | The durable preference profile, which is a different thing written by in-image tools |
| Database | Cosmos DB database `ac-travel` | `itineraries`, `bookings`, `profiles`, `sessions`, `confirmations`, `annotations` | Being shared with `ac-shopping`. Separate database, separate containers |

Every name in the middle column above was checked against the running system or the
file that declares it. The toolbox, its version, its allow-list, the skill names and
the memory store's two models were read back from the live project by
`scripts/_probe_platform_surface.py`, not from intent.

---

## The four decisions that shape this

### 1. The itinerary lives in Cosmos, not in the model's context

A trip plan is edited over many turns — "make it four nights", "swap the Tuesday
activity", "what if I fly Thursday instead". Keeping that in conversation history
means every edit re-reads the whole plan through a language model, and the plan
drifts: a price quoted in turn 3 silently changes in turn 9 because the model
re-derived it.

So the itinerary is a **document** with an id, read and written by in-image tools —
`create_itinerary`, `add_to_itinerary`, `remove_from_itinerary`, `generate_day_plan`
and `get_trip_state`. Every figure the traveller sees comes from the document, not
from the model's recollection of it. That is what makes `estimate_trip_cost` and
`price_itinerary` trustworthy: arithmetic over stored rows, not a language model
adding up numbers it remembers.

### 2. There are two tool surfaces, and the split is a trust decision

The agent's tools arrive from two places, and they move on different clocks:

- **20 Python functions compiled into the image.** They change with a build, a push
  and a new agent version. Everything that can spend money or mutate a trip is here.
- **A versioned Foundry toolbox, resolved over MCP.** It carries read-only web
  context and the four skills, and changes with a `publish`.

Nothing reachable through the toolbox can write state. A surface that can be
re-pointed by publishing a new version is the wrong place for the one control that
must not move. In-image tools are registered first, so a toolbox that publishes a
colliding name loses.

The web connection publishes ten tools and three are allow-listed here —
`WebIQ___web`, `WebIQ___news`, `WebIQ___places`. Page fetch is deliberately not one
of them: a fetched page is an injection carrier, and the injection-defence skill
cannot police bytes the model has already read.

If the MCP session cannot be opened, the process still starts, records a
`toolbox_unavailable` guardrail event and serves the in-image tools alone. That
degradation is designed — and it is indistinguishable from a healthy deploy unless
the event is read, which is why it is an event and not a log line.

### 3. Retrieval is deterministic, because an evaluation score has to mean something

There is no Azure AI Search client anywhere in this package and no knowledge base.
`destinations.json` ships in the image, and a seeded RNG derives flights, hotels and
activities from the route and the dates. The same question returns the same offers
on every run, which is the only reason an A/B comparison between two prompt variants
measures the prompt rather than the weather.

A search over changing inventory would be a better product and a worse laboratory.
This project needed the laboratory.

### 4. Booking is simulated, and says so in the data

`request_booking` mints a single-use token into `confirmations` with a TTL;
`confirm_booking` requires that reference back, consumes it and deletes it in the
same turn, so a replayed confirmation finds nothing to redeem. It contacts no
airline, no hotel and no payment processor, and there is none to contact. Every
booking document carries `"simulated": true` and the confirmation text says so.

This is a scope boundary, not an unfinished feature. The architecture that matters
is the **gate** in front of the booking — see
[06-security-identity.md](06-security-identity.md) — and that gate is identical
whether what sits behind it is a sandbox or a real reservation system. Replacing the
sandbox changes one tool implementation; nothing upstream of it moves.

---

## Request path, in one line each

**Through the API surface — the path the demo takes:**

1. The browser loads the SPA from `ac-travel-api`, same origin, no second host and
   no CORS surface.
2. The page calls `/api/chat` or `/api/chat/stream` with `x-client-user-id`. It
   holds no credential and never learns the Foundry endpoint.
3. `UserScopeMiddleware` binds the user and session id into a context variable. The
   store layer reads the id from there — a user id the model could pass as a tool
   argument would be an account-takeover primitive.
4. The concierge plans **in this process**, calls in-image tools for state and money
   and the toolbox for web context, and streams the answer back.
5. Every span carries `ac.solution = travel`, `ac.agent` and `ac.env`, stamped at
   `on_start` by `SolutionSpanProcessor`.

**Through the hosted-agent surface:**

1. A Responses-protocol caller — the Foundry playground, or any SDK client — reaches
   the platform gateway.
2. The gateway forwards the headers it knows about plus anything prefixed
   `x-client-`. A custom header without that prefix arrives empty, which reads as a
   default rather than as an error.
3. The gateway invokes `travel-concierge-agent`, `ResponsesHostServer` hands off to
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
