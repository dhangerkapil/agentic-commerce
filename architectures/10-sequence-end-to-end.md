# End-to-end sequences

## Decision-enabled multi-agent path

The current feature-enabled implementation adds a coordinator and four scoped
specialists to **each** runtime. Decision-1 chooses the actual first handoff,
ranks retrieved candidates in a batched score call, and checks proposed actions.
Optional default-off guards also screen the original input/session facts and
results, then assess final-answer safety, grounding and helpfulness before
releasing buffered text. The domain code still owns authorization and confirmation. The
[reference/source map](../docs/11-decision1-multi-agent-plan.md) and
[current acceptance evidence](../docs/12-decision1-rollout-and-evaluation.md)
distinguish implemented behavior from completed cloud conversations.

```mermaid
sequenceDiagram
    participant U as Original user
    participant R as API or separate hosted runtime
    participant C as Coordinator
    participant D as Decision-1
    participant S as One of four specialists
    participant G as Domain guards and tools
    U->>R: Request with caller/session binding
    R->>C: Policy-checked original message
    C->>D: Typed route choice; input/session screening when enabled
    D-->>C: Choice, margin and optional safety assessment
    Note over C,D: Enforce blocks unsafe input; invalid assessment halts enabled modes
    alt uncertain route
        C-->>U: Clarify; no specialist action
    else confident route
        C->>S: Enforced first delegation
        opt Compare retrieved candidate IDs
            S->>D: Batched score questions
            D-->>S: Numerical relative-fit ranking
        end
        S->>D: Noul check for proposed action
        D-->>S: Relevance probability; not consent
        S->>G: Scoped domain operation
        G-->>S: Result or explicit refusal
        opt Guards enabled
            S->>D: Screen domain result before reuse
            Note over S,G: Failure after a write requires reconciliation, never replay
        end
        S-->>C: Specialist result
        opt Guards enabled
            C->>D: Screen specialist result; assess buffered final answer
            D-->>C: Safety, groundedness and helpfulness
            Note over C,D: Low scores block in enforce; invalid assessment halts
        end
        C-->>U: Accepted explanation or confirmation request
    end
```

This is a source-grounded sequence, not a successful E2E trace. A purchase or
booking additionally requires the original user's valid, scoped, unexpired,
single-use confirmation. Candidate Memory is disabled. The API runs its own
coordinator and does not forward turns to the hosted-agent endpoint.

## Historical baseline sequences

One complete turn per solution, from utterance to rendered answer, including the
parts that are usually left out: where each span is opened, what is written to
Cosmos, and what is deliberately never written at all.

Both diagrams show the **hardest turn** in their flow — the one that plans,
retrieves, writes state, prices from the written state and reaches the confirmation
gate. Simpler turns are subsets of it.

> **These two baseline views were rebuilt before Decision-1.** Their historical
> absence of sub-agents does not describe the feature-enabled path above.
> The previous revision drew a sub-agent tier, a
> static web host, a Foundry agent gateway between the API and the agent, a toolbox
> reached over MCP, and retrieval through a search service. Four of those five do not
> exist. The fifth was built eight months later and in a different shape: there is a
> toolbox now, and it is reached over MCP — but it carries read-only web context and
> four skills, not the offer retrieval the old view routed through it, and nothing on
> that surface can write. It is drawn in views 01, 02, 03 and 04. The old picture was
> not early; it was right about a noun and wrong about everything the noun did.
> Every removal is recorded in the independent review;
> the one that is worth reading first is **F21**, because a false label in the
> comparison view survived the automated check by being spelled the same way as a
> dead key in a deploy manifest.

---

## Ten lifelines, and why there are not more

The turn crosses fewer boundaries than it looks like it should:

| Lifeline | What it actually is |
|---|---|
| Traveller / Shopper | A person |
| Browser | The SPA — **served by the API container itself**, from `web/dist` at `/` |
| `ac-<solution>-api` | FastAPI on one Container App |
| `planner.Concierge` | **In the same process.** Built once, in the API lifespan |
| `gpt-5.4` | The baseline generative model; Decision-enabled flows also call their per-app Decision deployment |
| In-image tools | 20 (Travel) / 24 (Shopping) Python functions — same process again |
| `inventory.py` / `catalog.py` | A module reading a JSON file from disk |
| Cosmos database | `ac-travel` / `ac-shopping`, six containers each |
| Application Insights | Shared, and made separable by `ac.solution` |
| `ac-<solution>-tools` | The **Foundry toolbox** — the one lifeline that is not in the image |

Four of those ten are inside one process. `api.py` does
`app.state.concierge = await planner.concierge(stack)` in its lifespan and calls it
directly on every turn: there is no gateway hop and no call to a hosted agent in the
path a browser takes. `host.py` — the `ResponsesHostServer` that `Dockerfile.agent`
starts — is a **second, separate surface** over the same `Concierge`, for callers
that speak the Responses protocol. The two deployables share a codebase and nothing
at runtime, which is the opposite of what the previous revision drew.

The tenth lifeline is the exception, and it is there because leaving it out was the
more misleading choice. `ac-travel-tools` and `ac-shopping-tools` are Foundry
toolboxes, published at version 2, reached over **one MCP session opened when the
concierge is built** — not per turn. They carry three allow-listed WebIQ tools and
four skills each, and they are the half of the tool surface that changes on a
publish rather than on a redeploy. Every tool that writes state stays in the image.
That asymmetry is the design, not an accident of packaging, and it is why the
sequences now draw two tool lifelines instead of one:
[04](04-tool-orchestration.md) works through the tiering,
[01](01-solution-architecture-travel.md) and
[02](02-solution-architecture-shopping.md) show the objects themselves.

---

## Travel Concierge — from trip intent to a gated booking

![Travel Concierge, one complete turn from trip intent to a gated booking](img/10a-sequence-travel.png)

<sub>Source: [`drawio/10a-sequence-travel.drawio`](drawio/10a-sequence-travel.drawio)
· [SVG](img/10a-sequence-travel.svg)</sub>

Ten lifelines, forty-eight numbered messages. The confirmation gate is the dashed frame
near the bottom, the divider inside it separates the refusal branch from the commit
branch, and the amber note under it is the reminder that the commit is simulated.

### Reading notes

- **The profile read happens before the first model call.** Constraints are data,
  point-read from `profiles` on `/userId`. Nothing downstream depends on the model
  recalling a limit stated three turns earlier.
- **`search_destinations` writes nothing.** A destination has no offer id and no
  price. Only `search_flights`, `search_hotels` and `search_activities` call
  `offercache.remember`, and that is the point at which a price acquires an identity.
- **The retrieval hop is a local module over a JSON file.** No search client is
  constructed anywhere in this codebase. [05](05-data-and-memory.md) covers why, and
  what it would cost to change.
- **`add_to_itinerary` returns the segments *as written*.** Every figure the
  traveller subsequently sees traces to that row; `price_itinerary` is arithmetic
  over stored rows, never a total the model produced.
- **The gate computes the total twice** — once to quote, once to confirm — and the
  second computation is the one allowed to refuse. `request_booking` issues a
  single-use id with a TTL; `confirm_booking` spends it. A mismatch re-quotes and
  writes nothing.
- **The retrieval block repeats.** The A/B in [08](08-evaluation-and-lifecycle.md)
  moved it from roughly one pass to roughly ten. That is where the +68.0 pp in
  transaction completion came from, and also the +313% in cost.

---

## Shopping Concierge — from purchase intent to a gated checkout

![Shopping Concierge, one complete turn from purchase intent to a gated checkout](img/10b-sequence-shopping.png)

<sub>Source: [`drawio/10b-sequence-shopping.drawio`](drawio/10b-sequence-shopping.drawio)
· [SVG](img/10b-sequence-shopping.svg)</sub>

The same ten lifelines and one more message, with one genuine structural
difference — and it is not the one the previous revision claimed.

### Reading notes

- **Shopping has a real untrusted corpus; Travel does not.** Review bodies are
  attacker-authored. `tools/reviews.py` runs `policy.scan_untrusted` over every one
  of them before the text can reach the model, and `catalog.py` carries a deliberate
  injection payload in one product's reviews so that the control has something to
  catch. Travel's destination data is project-authored, and its only call to
  `scan_untrusted` is on text the user typed into `remember_preference`.
- **`compare_products` runs while the retrieval payload still exists.** Once a list
  has been summarised, the fields needed to justify a ranking are gone and the
  tradeoff becomes an assertion. The rubric grades exactly that.
- **`add_to_cart` has no price parameter.** An injected price has nowhere to go: it
  resolves the product id against `offercache` and takes the price from there.
  Schema, not instruction — the strongest single control in either solution.
- **The gate has one more refusal reason than Travel's.** An item can go out of stock
  between the quote and the confirmation. Shopping also has `cancel_checkout`, which
  releases the id; Travel has no equivalent.
- **Twenty-four tools to Travel's twenty**, across the same nine capabilities. The
  surplus is comparison, reviews and cart editing. [04](04-tool-orchestration.md)
  lists all 44.

---

## Nothing stores what was said

Both diagrams end the same way, and the ending is a design decision rather than an
omission. `store.CONTAINERS` holds six containers per solution:

| Travel | Shopping | Partition | Note |
|---|---|---|---|
| `itineraries` | `carts` | `/userId` | One document per itinerary / per cart |
| `bookings` | `orders` | `/userId` | Written only by the confirm tool |
| `profiles` | `profiles` | `/userId` | `id == userId`; point-read every turn |
| `sessions` | `sessions` | `/userId` | Offer cache and working state. **TTL'd** |
| `confirmations` | `confirmations` | `/userId` | Single-use consent ids. **TTL'd** |
| `annotations` | `annotations` | `/userId` | Human judgements. **No TTL** |

There is no seventh, and the comment on `sessions` says why: *"Deliberately **not** a
transcript. Nothing in this system stores what was said — the event log records what
the agent *did*."* That is the reason `judge.py` scores traces rather than
conversations, and it is why the last write in each sequence is an **annotation** —
a thumb on a turn, posted to `POST /api/feedback` — rather than a log of the
conversation that produced it. Annotations are the one record here that cannot be
regenerated by re-running anything, which is why they are the only container with no
TTL. [08](08-evaluation-and-lifecycle.md) covers how they feed evaluation.

---

## What is the same in both

![What is identical in both flows, and the one thing that is not](img/10c-flows-compared.png)

<sub>Source: [`drawio/10c-flows-compared.drawio`](drawio/10c-flows-compared.drawio)
· [SVG](img/10c-flows-compared.svg)</sub>

| | Travel | Shopping |
|---|---|---|
| Identity | `x-client-user-id`, bound by middleware, never a tool argument | same |
| Constraints | Loaded from `profiles` before planning | same |
| Untrusted text | No third-party corpus; `scan_untrusted` runs only on user-typed preference text | **different** — review bodies are scanned in `tools/reviews.py` before reaching the model |
| Price authority | The `offercache` record, resolved by the tool | same |
| State writes | Point write on `/userId`, returned as written | same |
| Gate | Recompute, quote, confirm, compare, commit, delete the id | same |
| Commit | **Simulated** — no airline, no PNR | **Simulated** — no processor exists |
| Telemetry | Every span carries `ac.solution` | same |
| Transcript | None, deliberately | same |
| Retrieval corpora | One: `destinations.json` via `inventory.py` | Two: `categories.json` and review bodies, via `catalog.py` |

The only structural difference between the two flows is the second retrieval corpus
and the trust level it sits at. Everything else differs in vocabulary alone.

---

## The span names, and the three that used to be declared and never emitted

`telemetry.stage(name)` opens a span called `ac.{name}`. Tool spans are named
`execute_tool {tool}` and carry `ac.stage = "tool_execution"`. All eight names in
`telemetry.STAGES` are emitted, from five places:

| Stage | Opened by |
|---|---|
| `intent`, `planning`, `orchestration`, `response` | `planner.py`, as literals around the turn |
| `tool_execution` | `telemetry.tool_call`, around every tool |
| `tool_selection` | `agent.record_tool_selection` on the live path; the intent-routing decision in `offline.Concierge.respond` on the offline one |
| `memory`, `transaction` | the tool decorator, derived from the tool's registered capability via `tools.CAPABILITY_STAGE` |

**This section used to say something different, and the change is worth recording.**
Until the fix, only the first five were emitted; `tool_selection`, `memory` and
`transaction` were declared, commented, drawn in the lifecycle view and absent from every
trace, and this page said so — *"a KQL query filtering on `ac.stage == "transaction"`
returns nothing today and will keep returning nothing."* That was the F19 pattern in a
third module: a control that exists, is documented, and is connected to nothing.

Two things about the repair matter for anyone reading a trace:

- **`tool_selection` does not contain the execution.** It is an instant, not a duration —
  it records which tool was chosen, out of how many were on offer, and by whom
  (`selector = "model"` live, `"rule-based"` offline). If it ever shows durations
  comparable to `tool_execution`, something has moved the tool call inside the span, and
  the stage has become a duplicate measurement rather than its own.
- **`memory` and `transaction` count tool calls, not turns.** The span wraps exactly one
  tool, so a turn that reads preferences twice reports two `memory` stages. That is
  deliberate and is the number a lifecycle dashboard should show.

Both directions are now pinned by `tests/test_lifecycle_stages.py` in each solution: a
stage that is declared and unemitted fails, and so does one emitted and undeclared.

---

## What these show and what they deliberately omit

**Show:** the complete happy path plus the refusal branch, both Cosmos write points,
every span the turn opens, the annotation write that closes the feedback loop, and
the sandbox commit ringed rather than described.

**Omit:**

- **Model failover.** A 429 on any chat call inserts a retry-or-move step
  ([03b](03-agent-runtime-architecture.md)). Drawing it would add a branch to every
  model call and obscure the flow. It is per-call and invisible to everything except
  `ac.model_actual`.
- **Streaming token mechanics.** `POST /api/chat/stream` exists alongside
  `POST /api/chat`; the diagrams draw the non-streaming route because the two reach
  the same `Concierge` and the event sequence is a protocol detail.
- **Error paths other than the gate refusal.** Tool failures surface to the planner
  and are handled there. There is no separate error-handling subsystem to draw.
- **Cold start.** The `Concierge` is built once in the API lifespan, not per turn.
  The diagrams note this and then proceed as if it had already happened, because for
  every turn but the first it had.
- **Authentication round trips.** Entra sign-in and token acquisition are collapsed
  into the bearer on message 2. [06](06-security-identity.md) has the identity chain.
- **Tenant-specific identifiers.** Lifelines are named by role — *Application
  Insights (shared)*, *the Foundry project* — except where the name is one this
  project creates, which is every `ac-*` name.
