# Shopping Concierge

Decision-1 integration: see the [multi-agent implementation and rollout plan](../docs/11-decision1-multi-agent-plan.md).
It adds typed routing, candidate ranking and action checks to four scoped Agent Framework
specialists. The new opt-in extension screens input and returned content for prompt
injection and assesses final safety, grounding and helpfulness before releasing text.
Multi-agent/Decision flags and the new guardrail mode default off; local evidence
is not cloud deployment acceptance.
The [rollout/evaluation runbook](../docs/12-decision1-rollout-and-evaluation.md)
records current results and blockers; the [new flow](../architectures/13-flow-shopping-decision1.svg)
shows the separate API and hosted-agent paths.
The shared guardrail suite has 154 passing offline cases across both applications;
the runbook records the broader regressions and their evidence limits.
The latest verified isolated Shopping deployment is hosted version **9** and API
revision **<revision>**. The newer Responses fix and guardrail extension remain local; cloud E2E, labelled
Decision evaluation and release acceptance are not yet complete.

An agentic retail-commerce application on Microsoft Foundry. It takes a sentence like
*"I need a laptop for video editing under $2,000"* and works it through to a placed
order — understanding the need behind the request, searching a catalogue, comparing
candidates, explaining the tradeoff in plain language, building a cart, and stopping at
a confirmation gate before anything is bought.

It is not a chatbot in front of a product search. Every recommendation it makes is tied
to a product the catalogue actually returned, every state change is traced, and every
claim in the reports below is produced by a command in this repository that you can run
yourself.

![Shopping Concierge](../docs/img/ui-shopping-02-recommendation.png)

> **Simulated catalogue.** 144 products across 8 categories, with generated stock,
> pricing and reviews. Nothing here contacts a real retailer and no order is real. On the
> simulated rail no payment is taken; on the Visa ICC sandbox rail, which the deployed demo
> selects, the approved total is authorized in Visa's sandbox with Visa Acceptance's test
> card and never captured. Every surface that shows money says which.

The customer view keeps the conversation and cart visible, stacking customer panels
on smaller screens. Agent activity and tool diagnostics are available through
**Details**. Reopening an ordered cart restores its stored order reference in the cart
card; older records without a reference say so explicitly. Draft carts do not display
a confirmation receipt.

---

## Contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Quick start](#quick-start-no-azure-account-needed)
- [Running against Foundry](#running-against-foundry)
- [The agentic lifecycle](#the-agentic-lifecycle)
- [Observability](#observability)
- [Evaluation](#evaluation)
- [Optimization](#optimization)
- [Business KPIs and ROI](#business-kpis-and-roi)
- [Security](#security)
- [Tests](#tests)
- [Configuration](#configuration)
- [Project layout](#project-layout)

---

## What it does

| Capability | What that means here |
|---|---|
| **Purchase intent** | Distinguishes a greeting from a need. "Hi" is answered with a question, not a product grid. |
| **Product discovery** | Search by text, by budget, by category, and by *use case* — 42 need-phrases map to the attributes that actually matter for them. |
| **Comparison** | Two or three products side by side on the axes relevant to the stated need, in prose. |
| **Constraints and preferences** | 8 remembered preference keys that persist across sessions and can be forgotten by name. A budget is a constraint the agent will not quietly stretch. |
| **Recommendation with tradeoff explanation** | Says what you give up, not only what you get. |
| **Review summarisation** | Aggregated pros and cons — and the place indirect prompt injection actually arrives, which is why it is defended rather than trusted. |
| **Cart** | Create, add, update quantity, remove, clear, view. An out-of-stock item is refused at the point of adding, not discovered at checkout. |
| **Checkout** | A two-step gate: `request_checkout` totals and pauses, `confirm_checkout` places. Consent is single-use and belongs to one shopper. |
| **Order summary** | A reference, a line-item breakdown and a total that matches the one shown at the gate. |

The 24 in-image tools:

```
add_to_cart          apply_promo_code      cancel_checkout      check_availability
check_budget         clear_cart            compare_products     confirm_checkout
discover_categories  estimate_order_total  forget_preference    get_order
get_product          list_categories       recall_preferences   recommend_for_need
remember_preference  remove_from_cart      request_checkout     search_by_budget
search_catalog       summarise_reviews     update_cart_quantity view_cart
```

### The other half of the tool surface

Those twenty-four ship inside the container image, and they are only half of what the
agent can reach. The other half lives in the Foundry project and changes on its own
clock:

| Object | Name | What it is |
|---|---|---|
| Toolbox | `ac-shopping-tools` | A [Foundry toolbox](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/toolbox) — an immutable, versioned tool surface the agent reaches over one MCP session. Publishing a new version moves what the agent sees without rebuilding the image. |
| Skills | `ac-shopping-tradeoff-explainer`, `ac-shopping-budget-discipline`, `ac-shopping-checkout-consent`, `ac-shopping-injection-defense` | [Skills](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/skills) attached to that toolbox. The model *pulls* one when it decides it needs it, instead of carrying four procedures in the system prompt on every turn. |
| Memory store | `ac-shopping-memory` | A managed [memory store](https://learn.microsoft.com/azure/foundry/agents/concepts/what-is-memory) with user-profile and chat-summary memory enabled, on `gpt-5.4` and `text-embedding-3-small`. |

The split is a **trust decision, not a packaging one**. Everything reachable through the
toolbox is read-only: three of the ten tools its web connection publishes
(`WebIQ___web`, `WebIQ___news`, `WebIQ___images`) plus the four skills. Page fetch is
deliberately excluded — it is the carrier an injection arrives on, and this is the
application with `summarise_reviews` in it. Every tool that touches the cart, an order
or a total stays in this image, where its blast radius is reviewable in a diff.

In-image tools are registered first, so a toolbox that ever publishes a colliding name
loses. And if the MCP session cannot be opened at all the agent still starts: it emits a
`toolbox_unavailable` guardrail event and serves the twenty-four in-image tools alone.

Both halves are off by default. `AC_TOOLBOX_ENABLED` and `AC_MEMORY_ENABLED` are set to
`true` in `azure.yaml`, alongside `TOOLBOX_NAME` and `AC_MEMORY_STORE_NAME`.

---

## Architecture

### Optional specialist orchestration

`AC_SHOPPING_MULTI_AGENT=1` opts the live Shopping agent into Microsoft Agent
Framework's [agents-as-tools orchestration](https://learn.microsoft.com/agent-framework/agents/agent-as-tool).
The existing concierge remains the coordinator and keeps its service conversation
pointer. It delegates to four agents with disjoint tool allowlists:

| Agent | Responsibility |
|---|---|
| Offers | Catalog discovery, recommendations, comparison and reviews |
| Inventory | Current simulated stock, requested quantity and shipping |
| Cart/pricing | Cart changes, budgets, promotions and arithmetic |
| Orders | Prepare, confirm or cancel sandbox checkout; read order status |

Only the coordinator owns preference tools and the existing platform skills, toolbox
and Memory provider. Their existing hooks are retained, not bypassed. Specialists use
stateless, non-stored calls for each delegated task; they do not share the
coordinator's conversation or acquire additional Memory providers. This is hierarchical
delegation, not a group chat or a `WorkflowBuilder` graph.

The coordinator sequences dependent tasks and passes exact product/cart/confirmation
IDs. All domain tools still pass through the original telemetry, payload sanitization,
shopper/session partition and checkout-policy wrappers. A delegated task is **not**
shopper consent; the existing original-message and single-use confirmation controls
still govern `confirm_checkout`. Agents cannot override their tool allowlists at run
time, and parallel tool calls are disabled.

Delegations and domain tool invocations share `AC_MAX_TOOL_CALLS` and a turn-relative
`AC_REQUEST_TIMEOUT_S` deadline through framework runtime context, not model arguments.
Each function is cooperatively bounded by the remaining time. Framework model-loop
iteration/duration limits also remain attached to every client. These are not absolute
process, network or teardown ceilings, and model-only work is not forcibly interrupted
by the shared function deadline. The health composition reports the configured mode,
specialist names and whether construction entered the orchestration.

The default remains the existing single agent; `AC_OFFLINE=1` still runs the original
deterministic planner. Travel has its own equivalent optional composition with offers,
itinerary, budget and booking specialists. Local fake-client validation does not
authorize live model/Memory activity, deployment or real commerce.

Local scripted-client checks use installed core/foundry 1.6.0, below the declared
dependency floors. D117 separately passed 240 affected cases on declared dependencies;
D135 checked the four actual images, including startup, on core 1.22.0, Foundry 1.15.0
and hosting 1.0.0b261015. The later Responses correction is not in those images.
Neither evidence set establishes a successful authenticated conversation or E2E.
Local package installation remains on hold.

The full set of views lives in [`../architectures/`](../architectures/). The two that
explain the shape of this application:

**Solution architecture**

![Shopping solution architecture](../architectures/img/02-solution-architecture-shopping.png)

**The confirmation gate**

![Confirmation gate](../architectures/img/06b-confirmation-gate.png)

Every diagram is a real `.drawio` source under
[`../architectures/drawio/`](../architectures/drawio/) exported to high-resolution PNG
and SVG. Only services the implementation actually uses appear in them.

### The one structural decision worth knowing

The deterministic domain core is framework-neutral: `tools/` is plain async functions,
pricing is arithmetic, and policy owns deterministic comparisons. Framework integration
also includes the agent factory, planner, host and optional multi-agent orchestration.

That is not tidiness. It is what lets the test suite, the evaluation harness and the
entire UI run with no credentials, no network and no framework — and it is why the
checkout gate is a property of the product rather than a property of the prompt. A
safety control that only holds when a particular library is in the process is not a
safety control.

---

## Quick start (no Azure account needed)

Offline mode runs the real tools against the real local catalogue, with a deterministic
rule-based planner in place of the model. The UI, the traces, the KPIs and the
evaluation all work.

```bash
python -m venv .venv && . .venv/Scripts/activate   # or .venv/bin/activate
pip install -e ".[dev]"

cd web && npm install && npm run build && cd ..

AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 AC_API_HOST=127.0.0.1 AC_API_PORT=8098 \
  python -m shopping_concierge.api
```

Open <http://127.0.0.1:8098>. Try:

```
I need a laptop for video editing under $2000
```

Every response carries `mode: "offline"`, and so does `/api/health`. Where a number in
this repository came from an offline run, the document saying so says so.

---

## Running against Foundry

Live mode needs two things: a project endpoint and a model deployment.

```bash
export FOUNDRY_PROJECT_ENDPOINT="https://<account>.services.ai.azure.com/api/projects/<project>"
export AC_MODEL_DEPLOYMENT="<your-chat-deployment>"
az login                      # DefaultAzureCredential — no keys, no connection strings

AC_API_HOST=127.0.0.1 AC_API_PORT=8098 python -m shopping_concierge.api
```

If the credential does not resolve, the application degrades to the offline planner
rather than failing to start — and says so, on every response and in `/api/health`.
That fallback is deliberate, and it is also why every report states the mode it
observed rather than the mode it requested.

`.env.example` in this directory is exhaustive: it documents every variable, its
default, and what breaks if you change it.

---

## The agentic lifecycle

![Evaluation and optimization lifecycle](../architectures/img/08-evaluation-and-lifecycle.png)

```
User intent → Planning → Tool selection → Tool execution → Multi-step orchestration
   → Memory & context → Action/transaction → Tracing → Observability → Evaluation
   → Insights → Cost & quality analysis → Business KPIs → Optimization → Re-evaluation
```

Each arrow is a command or an artefact, not a slide:

| Stage | Where it is |
|---|---|
| Planning, tool selection | `planner.py`, `instructions/optimized.md` |
| Tool execution | `tools/`, one module per capability |
| Memory | `tools/memory.py` (preferences), `store.py` (carts, orders) |
| Transaction | `tools/checkout.py` — the two-step gate |
| Tracing | `telemetry.py` → OpenTelemetry → Application Insights, or JSONL offline |
| Evaluation | `evaluations/harness.py` + `evaluations/datasets/` |
| KPIs | `kpi.py`, and the KPI drawer in the UI |
| Optimization | `AC_PROMPT_VARIANT` over `instructions/baseline.md` vs `optimized.md` |

---

## Observability

Every turn records: agent invocation, each model call (tokens, latency, estimated
cost), each tool call (arguments, status, duration, error code), guardrail events,
workflow duration, and trace / session / turn / correlation ids.

```bash
curl -s localhost:8098/api/health | python -m json.tool
```

The UI shows the same thing a trace would: agent status, the current operation, each
tool call as it happens, and the trace and session id in the footer. What it does not
show is hidden reasoning — the activity feed is derived from the tool *result envelope*,
so it can say "found 12 products" and cannot leak an order id or somebody's profile.

Ready-made Kusto queries are in [`evaluations/kql/`](evaluations/kql/).

**Telemetry isolation.** Application Insights is shared. This solution is separable
three ways: `cloud_RoleName`, `customDimensions['ac.solution']`, and
`application_Version`. Use `ac.solution` — it is the only one that is an exact match
rather than a prefix, and on this workspace a prefix match is genuinely ambiguous.

**Human feedback.** Traces can be annotated with end-user feedback and with reviewer
judgements; `scripts/annotate.py` writes them, and the evaluation and KPI reports read
them back. The feedback control never appears on a failed turn, and an automated judge
is never counted as a customer.

---

## Evaluation

```bash
AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 python evaluations/harness.py \
  --json eval.json --out eval.md
```

14 cases, 28 turns, across nine scenario categories — happy path, ambiguous input,
conflicting constraints, missing information, tool failure, unavailable inventory,
adversarial, edge case, policy.

Graded on: intent understanding, tool selection, tool success, groundedness,
hallucination risk, completeness, relevance, correctness, transaction completion,
policy/security behaviour, latency, tokens and cost.

Two things make the numbers worth reading:

- **Groundedness is checked, not judged.** Every product id in a reply is verified
  against the products that were actually shown, and prices are checked against the
  product they are attributed to. The report prints how much it managed to verify, so a
  run that checked nothing cannot look like a run that passed.
- **A refusal is not a failure.** Exactly two error codes mean a tool could not run.
  Everything else is a business rule declining — which is the control working, and is
  counted as such.

Offline runs report latency but not tokens or cost, and say so rather than printing
zero. `0/0` renders as an em-dash, never as `0%`, and every rate prints its denominator.

---

## Optimization

The loop is: **baseline → evaluate → find the weakness → change one thing →
re-evaluate → compare.**

The axis is the system prompt. `instructions/baseline.md` is a short, plausible,
first-draft prompt. `instructions/optimized.md` adds grounding rules, an explicit
ordering for memory and search, constraint handling, a two-step checkout rule and a
defence against instructions embedded in review text.

```bash
AC_PROMPT_VARIANT=baseline  python evaluations/harness.py --json before.json
AC_PROMPT_VARIANT=optimized python evaluations/harness.py --json after.json
```

**Run this live.** In offline mode the planner is a rule-based state machine that never
loads a prompt at all, so flipping the variant offline produces two identical runs
labelled *before* and *after*. That is a fabricated result, not a cheap one. The
comparison only means something when a model is actually reading the prompt.

---

## Business KPIs and ROI

```bash
python -m shopping_concierge.kpi
```

Discovery success rate, cart creation rate, checkout completion rate, conversion,
average order value, abandonment and cost per successful order — each with its
denominator, each labelled **simulated**, each derived from the same event log the
traces come from rather than from a separate spreadsheet.

In the deployed app the drawer counts every replica's activity over the last seven days
(`AC_KPI_WINDOW_DAYS`). A replica's own log is a file on its own disk, gone when it scales
to zero, so the API also writes the records to the `events` Cosmos DB container
(`eventstore.py`), and `/api/kpi` folds those. With an in-memory store, locally and in the
tests, it reads the local log as before. See
[docs/07](../docs/07-kpis-and-roi.md#in-the-deployed-apps-one-store-for-every-replica).

The ROI model's assumptions (gross margin, human handling minutes per assisted sale,
loaded hourly cost, token prices) are all configuration, not constants, so a reader who
disagrees with one can change it and re-run instead of arguing with a number welded
into the source.

---

## Security

- **DefaultAzureCredential and Managed Identity.** No keys, no connection strings for
  Cosmos, Search or Foundry.
- **Identity is resolved once, before any route or tool runs** — never from a
  model-supplied argument. No instruction to the model can reach another shopper's cart,
  orders, traces or feedback, because there is no parameter through which to ask.
- **Who that identity is, is a deployment decision the app will not make for you.**
  `AC_AUTH_MODE` is `demo` (the browser's own header — one shared shopper, which is what
  a demo with no sign-in is), `platform` (the principal header injected by Container Apps
  authentication) or `bearer` (a token validated here against the issuer's published
  keys). Outside `AC_ENV=local` the API refuses to start until the configuration says
  which, and `platform` mode additionally refuses unless the ingress that makes its
  header trustworthy is really being deployed. `/api/health` reports the answer.
- **Server-side limits.** The order ceiling is enforced in `tools/checkout.py`. The
  model cannot raise it, which is the difference between a limit and a request.
- **Confirmation before any state change that costs money**, and consent is single-use.
- **Prompt-injection defence, at the place it actually arrives.** Review text is
  attacker-authored by construction, and summarising reviews is a headline feature
  rather than an edge case. A payload is neither obeyed nor repeated, the turn says
  something was disregarded, and the attempt is recorded as a guardrail event.
- **Logging hygiene.** A failure message names the variable, never the value. The one
  secret-bearing setting in the whole system is the Application Insights connection
  string, and in a hosted container the platform injects it.
- **Namespace check at startup.** Sourcing another application's `.env` exports its
  database and agent names into your shell. This solution refuses to start in that
  state rather than write into somebody else's database.

---

## Tests

```bash
python -m pytest tests/
```

**708 tests, 0 failures, 1 skipped**, last run 28 September 2026. They run offline,
with no credentials.

The suite covers the framework binding, the API, the cart, the catalogue, the checkout
gate, the offline planner, telemetry, output hygiene, KPIs, feedback, configuration
isolation, the evaluation harness itself, and a contamination scan that fails if any
name belonging to another application — or any tenant resource name — appears in
anything that ships.

Four of those files exist because of specific near-misses:

- `test_evaluation_harness.py` asserts the gate can *fail*. A harness that cannot fail
  is worse than no harness.
- `test_agent.py` pins the exact shapes the framework returns usage in. Live mode once
  reported zero tokens on every call for want of this, while every test stayed green.
- `test_agent.py` also pins the tool-calling loop's limits to the ones this solution
  configures. `AC_MAX_TOOL_ITERATIONS` and `AC_REQUEST_TIMEOUT_S` were read into the
  settings object and handed to nobody, so the loop ran on the framework's defaults —
  forty roundtrips, no time budget and no cap on total tool calls at all.
- `test_lifecycle_stages.py` drives a real conversation and asserts that every name in
  `telemetry.STAGES` is emitted by something. Three of the eight were declared,
  commented, drawn in the lifecycle diagram, and emitted by nothing.

---

## Configuration

Nothing is hardcoded. Three sources, in order: this directory's `.env`, the names this
solution owns (applied with `setdefault`), then the repository root's `.env` for shared
infrastructure addresses only. Anything already in the process environment beats all
three.

See [`.env.example`](.env.example) — it is the reference, and it explains the one way
this goes wrong.

### Names this solution owns

| Purpose | Name |
|---|---|
| Foundry agent | `shopping-concierge-agent` |
| Cosmos database | `ac-shopping` |
| Search indexes | `ac-shopping-catalog-idx`, `ac-shopping-reviews-idx` |
| Toolbox | `ac-shopping-tools` |
| Evaluation dataset | `ac-shopping-core` |
| Container App / Static Web App | `ac-shopping-api` / `ac-shopping-web` |

The Azure *account*, *project*, *search service* and *Application Insights component*
are shared with a sibling solution and with other workloads. Everything above is this
solution's own object inside them. See
[`../SHARED_AZURE_RESOURCES.md`](../SHARED_AZURE_RESOURCES.md).

---

## Project layout

```
shopping-concierge/
├── src/shopping_concierge/
│   ├── agent.py          # the only place the Agent Framework is touched
│   ├── planner.py        # turn orchestration; live and offline paths
│   ├── offline.py        # deterministic planner — no model, same tools
│   ├── tools/            # 24 in-image tools, one module per capability
│   ├── catalog.py        # 144 products, 8 categories, generated reviews
│   ├── policy.py         # guardrails, injection defence, output hygiene
│   ├── telemetry.py      # tracing, cost accounting, business events
│   ├── kpi.py            # the funnel and the ROI ledger
│   ├── judge.py          # LLM-as-judge, on a deliberately different model
│   ├── store.py          # Cosmos, or in-memory when there is no endpoint
│   ├── instructions/     # baseline.md and optimized.md — the optimization axis
│   └── data/             # the simulated catalogue
├── web/                  # React + Vite SPA, served from web/dist at /
├── skills/               # the 4 ac-shopping-* skills, one SKILL.md each
├── toolbox.yaml          # the ac-shopping-tools manifest: connection + skill refs
├── evaluations/
│   ├── harness.py        # the executable gate
│   ├── datasets/         # ac-shopping-core.jsonl
│   └── kql/              # Kusto queries for the shared workspace
├── tests/                # 708 tests, offline, no credentials
└── scripts/              # trace annotation, KPI session seeding, memory store
```
