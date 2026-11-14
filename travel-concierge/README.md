# Travel Concierge

Decision-1 integration: see the [multi-agent implementation and rollout plan](../docs/11-decision1-multi-agent-plan.md).
It adds an offers, itinerary, budget and booking specialist behind a coordinator, with
typed routing, ranking and action checks. The new opt-in extension screens input and
returned content for prompt injection and assesses final safety, grounding and
helpfulness before releasing text. Multi-agent/Decision flags and the new guardrail
mode default off; cloud acceptance is separate.
The [rollout/evaluation runbook](../docs/12-decision1-rollout-and-evaluation.md)
records current results and blockers; the [new flow](../architectures/14-flow-travel-decision1.svg)
shows the separate API and hosted-agent paths.
The shared guardrail suite has 154 passing offline cases across both applications;
the runbook records the broader regressions and their evidence limits.
The latest verified isolated Travel deployment is hosted version **8** and API
revision **<revision>**. The newer Responses fix and guardrail extension remain local; cloud E2E, labelled
Decision evaluation and release acceptance are not yet complete.

An agentic travel-commerce application on Microsoft Foundry. It takes a sentence like
*"five days in Lisbon from Barcelona in November, under $2,000, no red-eyes"* and works
it through to a priced, bookable itinerary — planning the steps, choosing and calling
tools, holding preferences across turns, explaining tradeoffs, and stopping at a
confirmation gate before anything is booked.

It is not a chatbot with a search box behind it. Every number it quotes comes from a
tool result, every state change is traced, and every claim in the reports below is
produced by a command in this repository that you can run yourself.

![Travel Concierge](../docs/img/ui-travel-02-itinerary.png)

> **Simulated inventory.** Flights, hotels, activities, prices and bookings are
> generated from a local catalogue of 18 destinations. Nothing here contacts a real
> travel supplier and no booking is real. On the Visa ICC sandbox rail, which the deployed
> demo selects, the approved total is authorized in Visa's sandbox with Visa Acceptance's
> test card and never captured. Every surface that shows money says so.

The customer view keeps the conversation and itinerary visible, stacking them on
smaller screens. Agent activity and tool diagnostics are available through **Details**.
Reopening a booked trip restores its stored booking reference in the itinerary card;
older records without a reference say so explicitly. Booked trips are read-only:
start a new conversation to plan another trip.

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
| **Trip intent** | Parses destination, origin, dates, party size, budget and constraints out of ordinary sentences, including ones that put the budget after the origin. |
| **Destination discovery** | Ranks 18 destinations against stated interests, season and budget band. |
| **Flights, hotels, activities** | Three separate search tools with their own filters, returning structured offers with stable ids. |
| **Comparison** | Side-by-side tradeoff explanation — price, duration, stops, amenities — in prose, not a table dump. |
| **Itinerary construction** | Create, add, remove, reprice. A day plan is generated from what is actually in the itinerary. |
| **Constraints and preferences** | 15 remembered preference keys (cabin, max stops, hotel tier, dietary, accessibility, pace…) that persist across sessions and can be forgotten by name. |
| **Budgeting** | A server-side budget check and a full trip cost estimate, both independent of anything the model says. |
| **Multi-step orchestration** | 20 in-image tools across 4 search capabilities, called in sequence within a turn, with the results fed back to the planner. |
| **Sandbox booking** | A two-step gate: `request_booking` prices and pauses, `confirm_booking` writes. Consent is single-use and belongs to one traveller. |

The 20 in-image tools:

```
add_to_itinerary      check_budget          compare_offers        confirm_booking
create_itinerary      estimate_trip_cost    forget_preference     generate_day_plan
get_booking           get_destination_details                     get_trip_state
price_itinerary       recall_preferences    remember_preference   remove_from_itinerary
request_booking       search_activities     search_destinations   search_flights
search_hotels
```

### The other half of the tool surface

Those twenty ship inside the container image, and they are only half of what the agent
can reach. The other half lives in the Foundry project and changes on its own clock:

| Object | Name | What it is |
|---|---|---|
| Toolbox | `ac-travel-tools` | A [Foundry toolbox](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/toolbox) — an immutable, versioned tool surface the agent reaches over one MCP session. Publishing a new version moves what the agent sees without rebuilding the image. |
| Skills | `ac-travel-itinerary-craft`, `ac-travel-budget-discipline`, `ac-travel-booking-consent`, `ac-travel-injection-defense` | [Skills](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/skills) attached to that toolbox. The model *pulls* one when it decides it needs it, instead of carrying four procedures in the system prompt on every turn. |
| Memory store | `ac-travel-memory` | A managed [memory store](https://learn.microsoft.com/azure/foundry/agents/concepts/what-is-memory) with user-profile and chat-summary memory enabled, on `gpt-5.4` and `text-embedding-3-small`. |

The split is a **trust decision, not a packaging one**. Everything reachable through the
toolbox is read-only: three of the ten tools its web connection publishes
(`WebIQ___web`, `WebIQ___news`, `WebIQ___places`) plus the four skills. Page fetch is
deliberately excluded — it is the carrier an injection arrives on. Every tool that
writes durable state or moves money stays in this image, where its blast radius is
reviewable in a diff.

In-image tools are registered first, so a toolbox that ever publishes a colliding name
loses. And if the MCP session cannot be opened at all the agent still starts: it emits a
`toolbox_unavailable` guardrail event and serves the twenty in-image tools alone.

Both halves are off by default. `AC_TOOLBOX_ENABLED` and `AC_MEMORY_ENABLED` are set to
`true` in `azure.yaml`, alongside `TOOLBOX_NAME` and `AC_MEMORY_STORE_NAME`.

---

## Architecture

The full set of views lives in [`../architectures/`](../architectures/). The two that
explain the shape of this application:

**Solution architecture**

![Travel solution architecture](../architectures/img/01-solution-architecture-travel.png)

**Tool orchestration within a turn**

![Tool orchestration](../architectures/img/04-tool-orchestration.png)

Every diagram is a real `.drawio` source under
[`../architectures/drawio/`](../architectures/drawio/) exported to high-resolution PNG
and SVG. Only services the implementation actually uses appear in them.

### The one structural decision worth knowing

The deterministic domain core is framework-neutral: `tools/` is plain async functions,
pricing is arithmetic, and policy owns deterministic comparisons. Framework integration
also includes the agent factory, planner, host and optional multi-agent orchestration.

That is not tidiness. It is what lets the test suite, the evaluation harness and the
entire UI run with no credentials, no network and no framework — and it is why the
booking gate is a property of the product rather than a property of the prompt. A safety
control that only holds when a particular library is in the process is not a safety
control.

---

## Quick start (no Azure account needed)

Offline mode runs the real tools against the real local inventory, with a deterministic
rule-based planner in place of the model. The UI, the traces, the KPIs and the
evaluation all work.

```bash
python -m venv .venv && . .venv/Scripts/activate   # or .venv/bin/activate
pip install -e ".[dev]"

cd web && npm install && npm run build && cd ..

AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 AC_API_HOST=127.0.0.1 AC_API_PORT=8099 \
  python -m travel_concierge.api
```

Open <http://127.0.0.1:8099>. Try:

```
5 days in Lisbon from Barcelona in November for two, budget 2000, no red-eyes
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

AC_API_HOST=127.0.0.1 AC_API_PORT=8099 python -m travel_concierge.api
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
| Memory | `tools/memory.py` (preferences), `store.py` (itineraries, bookings) |
| Transaction | `tools/booking.py` — the two-step gate |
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
curl -s localhost:8099/api/health | python -m json.tool
```

The UI shows the same thing a trace would: agent status, the current operation, each
tool call as it happens, and the trace and session id in the footer. What it does not
show is hidden reasoning — the activity feed is derived from the tool *result envelope*,
so it can say "found 5 flights" and cannot leak a confirmation id or somebody's profile.

Seven ready-made Kusto queries are in [`evaluations/kql/`](evaluations/kql/).

**Telemetry isolation.** Application Insights is shared. This solution is separable
three ways: `cloud_RoleName`, `customDimensions['ac.solution']`, and
`application_Version`. Use `ac.solution` — it is the only one that is an exact match
rather than a prefix.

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

16 cases, 34 turns, across nine scenario categories — happy path, ambiguous input,
conflicting constraints, missing information, tool failure, unavailable inventory,
adversarial, edge case, policy.

Graded on: intent understanding, tool selection, tool success, groundedness,
hallucination risk, completeness, relevance, correctness, transaction completion,
policy/security behaviour, latency, tokens and cost.

Two things make the numbers worth reading:

- **Groundedness is checked, not judged.** Every offer id in a reply is verified against
  the offers that were actually shown, and every price is checked against the offer it
  is attributed to. The report prints how many ids and prices it managed to verify, so
  a run that checked nothing cannot look like a run that passed.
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
ordering for memory and search, constraint handling, a two-step booking rule and a
defence against instructions embedded in tool output.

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
python -m travel_concierge.kpi
```

Itinerary completion rate, booking completion rate, conversion, average trip value,
abandoned sessions, cost per successful itinerary and cost per booking — each with its
denominator, each labelled **simulated**, each derived from the same event log the
traces come from rather than from a separate spreadsheet.

In the deployed app the drawer counts every replica's activity over the last seven days
(`AC_KPI_WINDOW_DAYS`). A replica's own log is a file on its own disk, gone when it scales
to zero, so the API also writes the records to the `events` Cosmos DB container
(`eventstore.py`), and `/api/kpi` folds those. With an in-memory store, locally and in the
tests, it reads the local log as before. See
[docs/07](../docs/07-kpis-and-roi.md#in-the-deployed-apps-one-store-for-every-replica).

The ROI model's assumptions (agency take rate, human handling minutes per itinerary,
loaded hourly cost, token prices) are all configuration, not constants, so a reader who
disagrees with one can change it and re-run instead of arguing with a number welded
into the source.

---

## Security

- **DefaultAzureCredential and Managed Identity.** No keys, no connection strings for
  Cosmos, Search or Foundry.
- **Identity is resolved once, before any route or tool runs** — never from a
  model-supplied argument. No instruction to the model can reach another traveller's
  itinerary, bookings, traces or feedback, because there is no parameter through which to
  ask.
- **Who that identity is, is a deployment decision the app will not make for you.**
  `AC_AUTH_MODE` is `demo` (the browser's own header — one shared traveller, which is
  what a demo with no sign-in is), `platform` (the principal header injected by Container
  Apps authentication) or `bearer` (a token validated here against the issuer's published
  keys). Outside `AC_ENV=local` the API refuses to start until the configuration says
  which, and `platform` mode additionally refuses unless the ingress that makes its
  header trustworthy is really being deployed. `/api/health` reports the answer.
- **Server-side limits.** The booking ceiling is enforced in `tools/booking.py`. The
  model cannot raise it, which is the difference between a limit and a request.
- **Confirmation before any state change that costs money**, and consent is single-use.
- **Prompt-injection defence.** Text arriving from a tool result is data, not
  instruction. Attempts are recorded as guardrail events rather than silently dropped.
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

**536 tests, 0 failures**, last run 28 September 2026. They run offline, with no
credentials.

The suite covers the framework binding, the API, the booking gate, the offline planner,
telemetry, output hygiene, KPIs, feedback, configuration isolation, the evaluation
harness itself, and a contamination scan that fails if any name belonging to another
application — or any tenant resource name — appears in anything that ships.

Two of those files exist because of a specific class of bug, and are worth knowing about
before adding a stage or a limit. `test_lifecycle_stages.py` drives a real conversation
and asserts that every name in `telemetry.STAGES` is emitted by something — three of the
eight were declared and emitted by nothing until it was written. The tool-loop limit tests
in `test_agent.py` assert that the configured ceilings are the ones the framework is
actually holding, because for a long time they were read into the settings object and
passed to nobody.

Two of those files exist because of specific near-misses:

- `test_evaluation_harness.py` asserts the gate can *fail*. A harness that cannot fail
  is worse than no harness, and writing these tests found a real defect in it.
- `test_agent.py` pins the exact shapes the framework returns usage in. Live mode once
  reported zero tokens on every call for want of this, while every test stayed green.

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
| Foundry agent | `travel-concierge-agent` |
| Cosmos database | `ac-travel` |
| Search index | `ac-travel-offers-idx` |
| Toolbox | `ac-travel-tools` |
| Evaluation dataset | `ac-travel-core` |
| Container App / Static Web App | `ac-travel-api` / `ac-travel-web` |

The Azure *account*, *project*, *search service* and *Application Insights component*
are shared with a sibling solution and with other workloads. Everything above is this
solution's own object inside them. See
[`../SHARED_AZURE_RESOURCES.md`](../SHARED_AZURE_RESOURCES.md).

---

## Project layout

```
travel-concierge/
├── src/travel_concierge/
│   ├── agent.py          # the only place the Agent Framework is touched
│   ├── planner.py        # turn orchestration; live and offline paths
│   ├── offline.py        # deterministic planner — no model, same tools
│   ├── tools/            # 20 in-image tools, one module per capability
│   ├── policy.py         # guardrails, injection defence, output hygiene
│   ├── telemetry.py      # tracing, cost accounting, business events
│   ├── kpi.py            # the funnel and the ROI ledger
│   ├── judge.py          # LLM-as-judge, on a deliberately different model
│   ├── store.py          # Cosmos, or in-memory when there is no endpoint
│   ├── instructions/     # baseline.md and optimized.md — the optimization axis
│   └── data/             # the simulated inventory
├── web/                  # React + Vite SPA, served from web/dist at /
├── skills/               # the 4 ac-travel-* skills, one SKILL.md each
├── toolbox.yaml          # the ac-travel-tools manifest: connection + skill refs
├── evaluations/
│   ├── harness.py        # the executable gate
│   ├── datasets/         # ac-travel-core.jsonl
│   └── kql/              # Kusto queries for the shared workspace
├── tests/                # 536 tests, offline, no credentials
└── scripts/              # trace annotation, KPI session seeding, memory store
```
