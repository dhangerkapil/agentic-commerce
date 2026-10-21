# Agent runtime architecture

What is inside the box labelled "hosted agent" in
[01](01-solution-architecture-travel.md) and [02](02-solution-architecture-shopping.md).

Both solutions run the **same runtime shape** from the same base image family. Only
the instructions and the tool set differ — twenty functions for travel, twenty-four for
shopping. Everything below applies to `travel-concierge-agent` and
`shopping-concierge-agent` alike.

With the application-specific multi-agent switch enabled, each runtime contains one
Microsoft Agent Framework coordinator and four specialists exposed as agents-as-tools.
Shopping delegates offers, inventory, cart/pricing and orders; Travel delegates offers,
itinerary, budget and booking. Specialists have no retained providers, use `store=False`
and `propagate_session=False`, and do not execute parallel tool calls. Fresh private
child SDK sessions are permitted; no parent conversation/provider state is inherited.

The API constructs its coordinator in-process. The Foundry Responses host constructs
a separate coordinator; the API does not forward requests to the hosted endpoint.
Decision-1 routes the actual first specialist handoff, ranks retrieved candidates and
checks proposed actions. Its numerical output never replaces deterministic consent.
The new local guardrail mode also screens input/session facts, returned tool data
and specialist summaries, then assesses the final answer against redacted turn
evidence. Guard-enabled coordinator streams are held until assessment; immutable
snapshots, ownership and deadline checks prevent releasing a different answer.
This opt-in extension is not yet in the verified D136 images.
The single-agent and MCP-toolbox description is the feature-disabled baseline, not
the complete Decision-enabled composition.

See the [current source and rollout evidence](../docs/11-decision1-multi-agent-plan.md)
before interpreting the historical diagram below. D136 candidates have Memory disabled;
neither specialist structure nor startup checks establish E2E or strong OS isolation.

---

## Inside the container

![Inside the hosted agent container](img/03-agent-runtime-architecture.png)

<sub>Source:
[`drawio/03-agent-runtime-architecture.drawio`](drawio/03-agent-runtime-architecture.drawio)
· [SVG](img/03-agent-runtime-architecture.svg)</sub>

In this historical baseline drawing, the left column is the caller chain and the cold-start order; the large container
is the process itself; the band along the bottom is everything the process reaches
that is *not* in the process. Each outbound dependency has exactly one line leaving
the container, which is the honest count — a running turn reaches the model
deployment, Cosmos, and the telemetry sink, and nothing else.

Framework integration includes the agent factory, planner, host and orchestration
layer. The deterministic domain core remains framework-neutral: `tools/` holds plain async functions,
`pricing` is arithmetic, `policy` is regexes and comparisons. That is not tidiness. It
is what lets the unit tests, the evaluation harness and the offline planner run with no
framework, no credentials and no network — and it is why `AC_OFFLINE=1` can substitute a
rule-based planner over the *same* tools rather than a stub.

---

## The tool surface

Every tool is an ordinary async Python function with a typed signature and a docstring,
registered at import time by a decorator — `travel_tool(capability)` and
`shopping_tool(capability)`. The framework derives each JSON schema from the Python
signature, so there is no second copy of the parameter list to drift from the first.

| Solution | Tools | Capabilities |
|---|---:|---|
| `travel-concierge-agent` | **20** | `discovery` 2, `flights` 1, `hotels` 1, `activities` 1, `comparison` 1, `itinerary` 5, `budget` 3, `transaction` 3, `memory` 3 |
| `shopping-concierge-agent` | **24** | `discovery` 2, `search` 3, `catalog` 1, `research` 1, `recommendation` 2, `cart` 5, `budget` 3, `transaction` 4, `memory` 3 |

The capability label is not decoration. The evaluation suite scores *tool selection*
against it — "did the agent reach for a discovery tool while the traveller was still
deciding where to go?" — and the UI groups its activity feed by it. Scoring against the
label rather than the tool name is what lets a tool be renamed or split without
invalidating a dataset.

The full catalogue is in [04-tool-orchestration.md](04-tool-orchestration.md).

### The decorator is the enforcement point

Registration is not a convenience. Every tool call in either solution passes through one
wrapper, and therefore gets four guarantees structurally rather than by convention:

- **It is traced.** `telemetry.tool_call(name, args)` opens the span and writes the
  event record. No tool can execute untraced, which is what makes the observability and
  evaluation numbers complete rather than complete-for-the-tools-someone-remembered.
- **Its output is scanned.** `policy.scan_payload` runs on every result before it
  re-enters the model's context; a hit raises `prompt_injection_in_tool_output` /
  `sanitised` and flags the payload. See [06](06-security-identity.md).
- **Its failures are structured.** A `ToolError` — unsupported route, unknown
  destination, item already ordered — becomes `{"status": "error", "error_code", "message",
  "remedy"}` that the model can act on. An *unexpected* exception is contained as
  `tool_exception` / `contained`, recorded with its type, and reported to the user as
  the tool's name and the fact that it failed. The exception string goes to the trace,
  where the audience is an operator, and never into the reply.
- **It can be made to fail on demand.** `AC_FAULT_TOOLS` names tools that must return
  `tool_unavailable`. That is how the resilience scenarios in the evaluation suite are
  *executed* rather than described.

Two details in the wrapper exist because of specific bugs, and both are the kind that
report a number rather than an error:

- **Status is normalised to `ok` or `error` before it reaches the record.** A tool
  returning a *domain* status — `confirmed`, `draft` — used to land verbatim, and every
  dashboard gating on `status == "ok"` counted it as a failure. That happened to
  `confirm_booking` and reported a 0% success rate for the one tool that had never
  failed. Collapsing anything that is not `error` to `ok` makes the class of bug
  unreachable rather than fixed.
- **`tool_list()` returns a sorted order.** The order appears in the model's tool list.
  An unstable one would make prompt caching miss and make two evaluation runs
  incomparable for a reason unrelated to anything being measured.

The discovery stage of the funnel is emitted from the wrapper too — `offers_presented`,
for any tool whose capability is in `SEARCH_CAPABILITIES` and which returned a non-zero
count. Emitting it here rather than inside each search tool means adding a fifth one
cannot forget it, and a discovery rate that moves because someone refactored is a
discovery rate nobody trusts.

---

## The two middlewares

Neither is incidental, and each was added after the alternative failed silently.

**`UserScopeMiddleware` binds the request to a user before any tool runs.** Three
sources, most specific first: `x-client-user-id` (the UI's authenticated user, which
survives the gateway hop), `x-agent-user-id` (the platform's per-caller identity, which
the Playground sets), then a development default. The order matters — `x-agent-user-id`
identifies whoever called the endpoint, which for an app backend is the *backend's*
managed identity, the same value for every user it serves. It is the right key in the
Playground and the wrong key in the app, so the app's header has to win.

This is middleware and not a tool argument on purpose: **a user id the model can choose
is an account-takeover primitive.**

**`TelemetryMiddleware` prices every model call, including the ones inside the
tool-calling loop.** A single turn is routinely four or five model calls; instrumenting
only the outer one under-reports cost by most of it. Two implementation facts are worth
recording because both produced plausible zeros rather than errors:

- It must **subclass `ChatMiddleware`**. The framework classifies middleware by the
  annotation on its first parameter or by an explicit base class, and treats anything it
  cannot place as *agent*-level middleware — which the chat client then declines, with a
  warning rather than an error. A duck-typed class installs cleanly, logs one line at
  INFO, and never executes. Every model call would report zero tokens while the agent
  answered normally and the traces still appeared.
- Usage is read with **both** mapping and attribute access. `ChatResponse.usage_details`
  is a `dict`, and `getattr` on a dict returns the method or nothing, never the entry —
  a lookup that cannot succeed, failing the same silent way a missing provider field
  does: `0`. The provider payload underneath carries a typed object with different field
  names again, so both shapes are pinned by `test_agent.py`.

One imprecision is deliberately not folded away: the input count includes cached prompt
tokens, which bill at a discount, so on a tool-calling turn the estimate is an upper
bound rather than a midpoint. It is labelled *estimated* everywhere it surfaces.

---

## Instructions are a variable, not a constant

`instructions.load(cfg.prompt_variant)` selects the system prompt by name from
`AC_PROMPT_VARIANT`. That indirection is the axis the optimization loop moves: a variant
is a file, an A/B run is two variants over one dataset, and the variant in force is
stamped onto every span as `ac.prompt_variant` so a result can never be attributed to
the wrong prompt after the fact. See [08](08-evaluation-and-lifecycle.md).

---

## Models: one deployment, and four settings that are not one

`cfg.model` — `AC_MODEL_DEPLOYMENT` — is the only model setting in `config.py` with a
consumer anywhere outside `config.py`. It has fourteen. `planner_model`, `judge_model`,
`challenger_model` and `embedding_model` are declared and never read by anything.

That is worth saying plainly rather than leaving for a reader to discover, because an
unused setting in a config file reads exactly like a feature. There is no tiering here.
Every model call in both solutions goes to one deployment, on the shared account, created
by nobody in this repository.

> **Not implemented, and therefore not drawn:** model tiering, overflow deployments,
> per-call failover, 429 classification and bounded backoff. `record_model_call` is
> invoked once per turn from `agent.py` and never with a retry count, so
> `ac.model.retries` is always `0`. An earlier revision of this document described that
> policy in detail and an earlier diagram drew it; it belongs to the pre-existing
> application at the repository root, and the independent review records how it arrived
> here as **F12**.

---

## Degradation and containment

What the runtime *does* have is a deliberate, tested answer to "what happens when
something needed is not there" — and the two surfaces answer it in opposite directions.

![Degradation and containment: two surfaces, opposite policies](img/03b-degradation-and-containment.png)

<sub>Source: [`drawio/03b-degradation-and-containment.drawio`](drawio/03b-degradation-and-containment.drawio)
· [SVG](img/03b-degradation-and-containment.svg)</sub>

### The API surface degrades, and says so

| Axis | When | Then | Said how |
|---|---|---|---|
| The model | `planner.concierge` cannot build the agent, or `AC_OFFLINE=1` | `offline`: a deterministic rule-based planner over the *same tools*, with no model and no network | `mode` on every response, on `/api/health`, and in the startup banner — which prints the deployment name only in live mode and `rule-based planner` otherwise. `telemetry.set_execution_mode` stamps it onto every span. |
| The state store | `store.backend` cannot reach Cosmos | `MemoryBackend`, in this process, for this process's lifetime | `durable: false` and `database: "(in-process)"` on `/api/health`. The fallback does not claim to be durable. |
| One turn | any exception inside `Concierge.turn` | contained: the turn still returns a `TurnResult` carrying the failure | `guardrail_event("turn_exception", action="contained")`, landing on the span as `ac.guardrail` and `ac.guardrail.action`. |

None of these is the default and none is quiet. Every artefact produced under a degraded
mode carries `mode: "offline"` or `durable: false`, and where a number in this repository
came from such a run, the document reporting it says so. A contained turn is still
counted as a failure by the evaluation harness: containment keeps the surface up, it does
not launder the result.

### The hosted surface refuses

`host.serve` runs three checks before it serves anything, and each raises `SystemExit`
with a sentence naming what to set or unset:

1. `AC_OFFLINE=1` is set — serving the rule-based planner from a registered version is
   precisely the silent failure this section is about.
2. `cfg.missing(for_live_agent=True)` is non-empty.
3. `cfg.foreign_names()` is non-empty — `create_version` upserts on the agent name across
   the data plane, so starting under another workload's name does not fail, it *replaces
   their deployed agent* and looks like a successful deploy.

### Why the policies are opposite

The difference is who is watching. A developer sees `mode: "offline"` on the screen and
understands it. A hosted agent that quietly answers from a rule-based planner looks
exactly like a working deployment — the version registers, the health probe goes green,
the Playground returns text — while every quality number measured against it is measuring
the wrong system. Failing the container start is loud; serving a shadow implementation is
silent, and silent is worse.

---

## What this shows and what it deliberately omits

**Shows:** the real internal structure of a Foundry hosted agent — the host server and
its three start-up gates, request scoping, the decorator that every tool call passes
through, the two middlewares, and the degradation policy of the API surface.

**Omits:**

- **Which concrete tools exist.** [04-tool-orchestration.md](04-tool-orchestration.md).
- **Streaming semantics.** The host server drives the agent in streaming mode; if a
  deployed model is found to drop tool calls under `stream=True`, the mitigation is
  a non-streaming agent subclass that re-emits a complete turn as an update
  sequence, which must also emit a usage content item or the portal prices every
  turn at zero. Flagged here as a known runtime hazard rather than drawn, because it
  is model-behaviour-dependent and must be **measured per deployment**, not assumed.
- **Autoscaling and replica counts.** The hosted agent's scale is managed by Foundry,
  not declared here.
- **Any queue, broker, orchestrator or workflow service.** Orchestration is the
  planner loop inside this process. There is no Durable Functions, no Service Bus,
  no external state machine.
