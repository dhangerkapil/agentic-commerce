# Agentic Commerce on Microsoft Foundry

> **Continuing on another machine:** start with the
> agent handoff (not published) and
> conversation record (not published). They identify the latest architecture
> changes, validation limits, transfer status and remaining work.
>
> **Transfer limitation (2026-10-21):** this user-approved source snapshot is
> **not deployment-complete**. Both original infrastructure entry templates could
> not be recovered from OneDrive, and the rights-managed PowerPoint is excluded.
> Application source, slide source/text, diagrams, backups and the curated test
> datasets are included. See the exact omissions and recovery notes (not published)
> before attempting deployment.

Two sandbox agentic commerce applications — a **Travel Concierge** and a **Shopping
Concierge** — built on Microsoft Foundry hosted agents, sharing one Azure platform with
separate application data and telemetry namespaces.

Each one takes an ordinary sentence and works it through to a priced, confirmable
transaction: planning the steps, selecting and calling tools, holding preferences
across sessions, explaining tradeoffs, and stopping at a confirmation gate before it
spends anyone's money. Neither is a chatbot with a search box behind it.

![Executive overview](architectures/img/00-executive-overview.png)

> **Simulated inventory and simulated money.** Flights, hotels, activities, products,
> prices, bookings and orders are generated from local catalogues. Nothing here
> contacts a real supplier or a real payment processor, and every surface that shows a
> price says so. Business KPIs derived from these runs are labelled *simulated*
> wherever they appear.

---

## The two solutions

| | [Travel Concierge](travel-concierge/) | [Shopping Concierge](shopping-concierge/) |
|---|---|---|
| The sentence it starts from | *"Five days in Lisbon from Barcelona in November, under $2,000, no red-eyes"* | *"I need a laptop for video editing under $2,000"* |
| The artefact it ends with | A priced itinerary, booked behind a confirmation gate | A priced cart, checked out behind a confirmation gate |
| Inventory | 18 destinations; flights, hotels and activities generated against them | 144 products across 8 categories, with reviews |
| Tools | 20, across 4 search capabilities | 24, across discovery, comparison, cart and checkout |
| Durable memory | 15 preference keys | 8 preference keys |
| Evaluation dataset | 16 cases / 34 turns | 14 cases / 28 turns |
| Historical collected tests (28 September) | 536 | 708 |

Both share a structural decision worth knowing before reading either: **the deterministic
domain tools, pricing and policy remain framework-neutral.** `tools/` is plain async
functions, pricing is arithmetic, and policy owns deterministic comparisons.
Framework integration includes the agent factory, planner, host and multi-agent
orchestration layer. That is what lets the offline tests, evaluation harness and UI run
with no credentials, no network and no framework — and it is why the confirmation gate
is a property of the product rather than a property of the prompt. A safety control
that only holds when a particular library is in the process is not a safety control.

---

## Quick start — no Azure account needed

Offline mode runs the real tools against the real local inventory, with a
deterministic rule-based planner in place of the model. The UI, the traces, the KPIs
and the evaluation all work.

```bash
cd travel-concierge
python -m venv .venv && . .venv/Scripts/activate   # or .venv/bin/activate
pip install -e ".[dev]"
cd web && npm install && npm run build && cd ..

AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 AC_API_HOST=127.0.0.1 AC_API_PORT=8099 \
  python -m travel_concierge.api
```

Open <http://127.0.0.1:8099>. Shopping is the same four steps with
`shopping_concierge` and port `8098`; its README gives the exact line. Every response
carries `mode: "offline"`, and so does `/api/health`. Where a number in this
repository came from an offline run, the document quoting it says so.

Each solution's README carries the full path: the same application against Foundry,
the evaluation commands, the KQL, and the environment contract.

---

## Repository layout

```
azure-agentic-commerce/
├── README.md                      # this file
├── SHARED_AZURE_RESOURCES.md      # the binding contract: what is shared, what is ours
├── .env.example                   # the ten shared infrastructure addresses, and only those
├── travel-concierge/              # solution 1 — src, web, tests, evaluations, scripts
├── shopping-concierge/            # solution 2 — src, web, tests, evaluations, scripts
├── architectures/                 # 11 views, 17 draw.io diagrams, PNG + SVG exports
├── docs/                          # cross-cutting documentation and UI captures
├── evaluations/                   # cross-solution evaluation material
├── blog/                          # the long-form write-up
├── presentations/                 # the deck
└── scripts/                       # shared tooling
```

This directory is the whole project. Nothing above it is read, imported or required —
not a configuration file, not a module, not a script — so a clone stands on its own.
That is enforced rather than asserted, from two directions: each solution's
`tests/test_config.py` places a live `.env` one level above this directory and proves
the loader never opens it, and `tests/test_no_contamination.py` walks the whole tree and
fails on any identifier belonging to another application, any sibling-solution
identifier inside the wrong solution, and any import that crosses either boundary.

The two solutions are isolated from each other as firmly as they are from anything else.
They share an Azure subscription and five resources; they share no database, no agent, no
index, no memory store and no telemetry identity. [`SHARED_AZURE_RESOURCES.md`](SHARED_AZURE_RESOURCES.md)
is the contract, and `.env.example` at this level carries the shared addresses and
nothing either solution owns.

---

## Architecture

Seventeen diagrams across eleven views, in [`architectures/`](architectures/). Every
one is a real `.drawio` source with Azure shapes, exported to high-resolution PNG and
SVG and reused unchanged in the solution READMEs, the documentation, the blog and the
deck. The eleven views below are the reading order. Ten of the seventeen are named
after a view; the other seven are companions that live inside one rather than having a
view of their own — degradation and containment, the confirmation gate, the two
per-solution sequences, the two of them compared, and the two blog flow diagrams.

| # | View | What it answers |
|---|---|---|
| 00 | [Executive overview](architectures/00-executive-overview.md) | Both solutions, the shared platform, the value loop |
| 01 | [Solution architecture — Travel](architectures/01-solution-architecture-travel.md) | End-to-end topology, SPA to Cosmos |
| 02 | [Solution architecture — Shopping](architectures/02-solution-architecture-shopping.md) | The same, and why it has two retrieval corpora |
| 03 | [Agent runtime](architectures/03-agent-runtime-architecture.md) | Inside the hosted agent, including model failover |
| 04 | [Tool orchestration](architectures/04-tool-orchestration.md) | Why money and state live in code while reads live in the toolbox |
| 05 | [Data and memory](architectures/05-data-and-memory.md) | Partitioning, database-per-solution, three kinds of memory |
| 06 | [Security and identity](architectures/06-security-identity.md) | Managed identity, least-privilege RBAC, injection defence, the gate |
| 07 | [Observability](architectures/07-observability.md) | The span tree, and telemetry isolation on a shared workspace |
| 08 | [Evaluation and lifecycle](architectures/08-evaluation-and-lifecycle.md) | Build → Run → Observe → Evaluate → Understand → Optimize → Measure → Improve |
| 09 | [Deployment](architectures/09-deployment.md) | What is shared, what is created, the CI-less path |
| 10 | [End-to-end sequences](architectures/10-sequence-end-to-end.md) | One full turn per solution, utterance to response |

Three rules govern the set, and they are checked: only services the implementation
actually uses appear; names are exact; **no tenant-specific identifier appears in any
published document**. Account names, project names, resource groups, registry names
and subscription identifiers live only in
[`SHARED_AZURE_RESOURCES.md`](SHARED_AZURE_RESOURCES.md), which is the contract the
rest of the project is measured against.

---

## One estate, two applications

Both solutions run on Azure resources that already exist. No new resource *type* is
introduced by either, and no model deployment is created.

| Shared and reused | Separate per solution |
|---|---|
| Microsoft Foundry project | One hosted agent each: `travel-concierge-agent`, `shopping-concierge-agent` |
| Azure Cosmos DB account | One database each: `ac-travel`, `ac-shopping` |
| Azure AI Search service | Own indexes: `ac-travel-offers-idx` / `ac-shopping-catalog-idx`, `ac-shopping-reviews-idx` |
| Application Insights | Own `service.name`, own `ac.solution` dimension |
| Azure Container Registry | Own images, own Container App and Static Web App |
| Four existing model deployments | Own prompts, own datasets, own rubrics |

Telemetry isolation is deliberately three-dimensional — role name, an `ac.solution`
custom dimension, and application version. The `ac.solution` dimension is the one to
filter on: another live application in the same workspace has a role name that is a
strict prefix of one of ours, so a `startswith` filter would silently mix them.

---

## The lifecycle, end to end

Both solutions implement the same loop, and every stage of it is observable:

**User intent → planning → tool selection → tool execution → multi-step orchestration
→ memory and context → action → tracing → observability → evaluation → insight →
cost and quality analysis → business KPIs → optimization → re-evaluation.**

That is the subject of [`docs/`](docs/), and the reason the evaluation harness, the
prompt variants and the KQL all ship inside the repository rather than as screenshots
of someone else's dashboard.

---

## Status

### Current Decision-1 integration

**2026-10-21: a second PoC estate** runs both solutions with multi-agent
orchestration and Decision-1 enabled. After live calibration of the routing and
action-check questions, a server-built context note for specialists, and an honest
reply when Decision-1 stops a turn, the full Travel and Shopping journeys passed
through the API, the hosted agents and the web UI. The deterministic consent controls
are unchanged. Evidence, rejected alternatives and known limits are in the
[second-estate record](docs/12-decision1-rollout-and-evaluation.md#second-estate-live-calibration-and-end-to-end-2026-10-21).

**Customer showcase round (same day).** The controls did not change; what the user can
see did. Both web UIs now show:

- a live agent console with Decision-1's routing, ranking and action-check numbers;
- a consent mandate card stating what an approval is bound to, with its expiry;
- a receipt and a download of the evidence;
- a "Try to trick the agent" scenario.

Replies are shorter, and a question that spans two specialists is answered by both.
Icon-first diagrams are in [architectures/drawio/showcase](architectures/drawio/showcase/)
(with their [provenance](architectures/drawio/showcase/PROVENANCE.md)); details are in the
[showcase record](docs/12-decision1-rollout-and-evaluation.md#customer-showcase-round-2026-10-21).

**Acceptance corrections (2026-10-22).** A review found that the receipt presented a static
policy list as evidence for each order, that a failed turn could deny an order already
written, and that the console counted missing verdicts as passed checks. Fixed:

- Orders and bookings now carry a consent record the server writes in the same insert.
- Failed turns report what the store holds, or "unknown".
- The console counts only explicit server verdicts, and a reload restores a pending approval
  with its server expiry.

The [corrections record](docs/12-decision1-rollout-and-evaluation.md#phase-1-acceptance-corrections-2026-10-22)
lists each finding, change and test. The presenter path is the
demo runbook (not published). Inventory, prices, orders and bookings are simulated, and in this
phase no payment, card, payment-network or processor operation existed. Since 11 November 2026 the deployed
demos pay through Visa Intelligent Commerce Connect's sandbox with Visa Acceptance's published test card,
authorized and never captured; no customer card is collected and no money moves
(docs/13, not published).
The rest of this section describes the first estate.

Both solutions implement the supplied Decision-model reference pattern: a real
Agent Framework coordinator with four specialists, typed `choice` routing,
batched `score` ranking, and `noul` action checks. Independent server-side
identity, consent, amount, expiry and single-use checks retain transaction authority.
The new opt-in extension also screens input, session facts, tool results and
specialist summaries for prompt injection, and grades final safety, grounding and
helpfulness. It buffers assessed output and defaults to `off`; model scores are
defence-in-depth, never a permission grant or a strong-isolation claim.

The latest verified deployment is the **D136 isolated candidate rollout**:
Shopping hosted **9**, Travel hosted **8**, and zero-normal-traffic API revisions
`<revision>` / `<revision>`. Normal hosted versions **7/6** and API revisions
**23/24** were preserved. The later Responses correction and security/quality
extension are now included in **four verified D139 production images**, not yet
deployed. Both approved builds passed after fresh preflight; all 64 protocol
cases and 96 guardrail-control executions passed inside the actual images.
The earlier D138 failures remain preserved, and both D139 build allocations
are consumed. These synthetic checks are not model-accuracy or cloud E2E proof.

Both deployed Decision models were verified as version 1. Labelled datasets,
source-derived request plans and saved-event scorers are prepared, but development
evaluation stopped without a usable model result. The evaluator's conflicting
CLI subscription/tenant selectors were corrected; subsequent SDK authentication
checks did not finish and were stopped. Conservative charges are now **19/100
for Shopping and 18/100 for Travel**. No further case replay, new sign-in, build
or normal-traffic change is authorized by this status update.

Use the [current implementation/reference comparison](docs/11-decision1-multi-agent-plan.md)
and [rollout/evaluation evidence](docs/12-decision1-rollout-and-evaluation.md),
not the historical counts below, for this change. Authenticated conversations,
labelled Decision evaluations, measured optimization and release acceptance
remain open. **A HOLD; B-D/F gated; E excluded.**

### Historical application baseline: September 2026

| Area | State |
|---|---|
| Travel Concierge — application, UI, tools, tests | Complete; 536 tests passing |
| Shopping Concierge — application, UI, tools, tests | Complete; 707 tests passing, 1 skipped |
| Architecture views and diagram exports | Complete; 17 diagrams across 11 views, HD PNG + SVG |
| Evaluation harness and datasets, both solutions | Complete; run live and offline, four runs stored |
| Optimization A/B, both solutions | Complete; analysed in [`docs/06-optimization.md`](docs/06-optimization.md) |
| Human-feedback annotation loop | Implemented in code and notebooks |
| Cross-cutting documentation | Complete; 11 documents |
| Independent review | Complete; 26 findings, 25 closed |
| Blog and presentation deck | Complete |
| **Deployed to Azure at that baseline** | No at the September snapshot; superseded by the current D136 evidence above |

**Read [`FINAL_VALIDATION_REPORT.md`](FINAL_VALIDATION_REPORT.md) before believing any
historical row above.** It is a September report, not today's deployment verdict.
It marks all 76 requirements PASS / PARTIAL / FAIL / NOT TESTABLE with the
evidence for each, and it names the two things that are built, documented, configured —
and not actually connected to anything.

Test counts are collected cases in `travel-concierge/tests/` and
`shopping-concierge/tests/` as of the full run on 28 September 2026 — pytest's own
number, so a parametrised function contributes one per case. Each solution's README
carries the command that produces it, and
[`FINAL_VALIDATION_REPORT.md`](FINAL_VALIDATION_REPORT.md) breaks it down by module.

---

## Reading order

- **Presenter showing the solution to a customer:**
  `docs/14-customer-demo-runbook.md` (not published), the story, each app's Azure architecture
  with Visa Intelligent Commerce Connect, the click-by-click demo with what to say, straight answers, recovery and
  the evidence, with sources.
- **Presenter demonstrating the deployed UIs:** `docs/DEMO-RUNBOOK.md` (not published),
  the click-by-click path for both apps with expected results and safe recovery.
- **Anyone who wants to see the Visa payments work for themselves:**
  `docs/15-see-visa-icc-working.md` (not published), a step-by-step guide that needs no payments
  or coding background, from the readiness page to each call to Visa in Application Insights and Visa's Business
  Center.
- **Engineer or architect who wants to read the payment code:**
  [`docs/16-icc-code-walkthrough.md`](docs/16-icc-code-walkthrough.md), one real purchase traced from the shopper's
  first question to the order, with the actual code at each step and the live trace beside it.
- **Stakeholder, ten minutes:** the executive overview above, then
  [`architectures/00-executive-overview.md`](architectures/00-executive-overview.md).
- **Engineer who wants to run it:** the quick start above, then one solution README
  end to end.
- **Architect:** views 00 → 01 → 02 → 09, then
  [`SHARED_AZURE_RESOURCES.md`](SHARED_AZURE_RESOURCES.md).
- **Reviewer asking "is this really what gets built?":**
  [`FINAL_VALIDATION_REPORT.md`](FINAL_VALIDATION_REPORT.md) first — it is written to be
  read by someone looking for the gap between the claim and the artefact — then views 04
  and 06, then `tests/test_no_contamination.py` in either solution.
- **Sceptic:** the "Read the 100% as a warning" section of either
  `evaluations/results/README.md`, then the PARTIAL and still-open rows of
  [`FINAL_VALIDATION_REPORT.md`](FINAL_VALIDATION_REPORT.md) — what a project records
  against itself is more use to you than what it claims. The F-numbers cited there and in
  the architecture views come from an independent review kept as internal evidence;
  "Where the review lives" in that report says why it is not in this repository.

---

## History note

On 19 December 2026 this repository's history was rewritten to keep private engagement material and
deployment identifiers out of it. Six working documents stay outside the repository; references to them
read "not published".

- Commit IDs cited in the current docs, the decks' text copies (`docs/showcase/deck/*.txt`) and the evidence
  records name the sanitized equivalent of the build that was tested or deployed. The test and deployment
  results were obtained on the original builds.
- The `.pptx` decks and the films were not regenerated. Their speaker notes and some frames still show
  original commit IDs (for example `439de45`), which don't resolve here, and cite three of the unpublished
  documents. Older file versions and a few commit messages also mention original commit IDs.
- In code, the rewrite changed comments and docstrings in the payments package and its tests, one test id,
  the wording of one readiness message (`payments/readiness.py`), and the probe's help text and shape label
  (`payments/icc_probe.py`). In docs and evidence it removed or reworded passages about private engagement
  material, and replaced the tenant name, a Foundry resource name, model deployment names, resource group
  names, and host, revision and replica names with placeholders.
- Kept privately: the original builds and their commit IDs, the mapping to the sanitized commits, and the
  unedited evidence.

## License and trademarks

Licensed under the MIT License — see [`LICENSE`](LICENSE).

This project may contain trademarks or logos for projects, products or services.
Authorized use of Microsoft trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause
confusion or imply Microsoft sponsorship. Any use of third-party trademarks or logos is
subject to those third parties' policies.

The Azure architecture icons in `architectures/` are Microsoft's and are used under the
[Azure architecture icon terms](https://learn.microsoft.com/azure/architecture/icons/).

**The business metrics in [`docs/07-kpis-and-roi.md`](docs/07-kpis-and-roi.md) are
simulated** and are labelled as such wherever they appear. They are there to show that
the measurement path works end to end, not to describe a real funnel.
