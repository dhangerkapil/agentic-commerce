# Final Validation Report

**Scope:** every requirement in the build specification, marked against what is actually
demonstrable in this repository on **27 September 2026**.

**Verdict in one line:** two agentic commerce solutions are built, instrumented,
evaluated, optimized and reviewed, and **neither has ever been deployed to Azure** — so
everything downstream of a running container is evidenced by local execution, stored
artefacts and infrastructure that has been validated but never applied.

---

## How to read this

Four statuses, and the difference between them is the point of the document:

| Status | Means |
|---|---|
| **PASS** | Verified by something that would fail if the claim were false — a test, a stored artefact, a screenshot, a recorded run. |
| **PARTIAL** | The requirement is met in part, and the unmet part is named below rather than rounded up. |
| **FAIL** | Required, built to look present, and not actually working. |
| **NOT TESTABLE** | Cannot be demonstrated without an Azure deployment that has not been performed. |

**Code existing is not evidence.** Three requirements in this document were downgraded
during its writing precisely because the code existed and nothing executed it — that is
finding F19 in the review log, and it applies to a validation report at least as much as
to a settings class. Where the only evidence is "a file is present", the status is
PARTIAL and says so.

### The evidence base

| Artefact | What it is |
|---|---|
| **1,244 automated tests** | 536 Travel + 708 Shopping. Last full run 28 Sep 2026: **0 failures, 0 errors, 1 skip** (documented: `SHIPFREE` has no minimum to test a boundary against). Counted the way pytest counts — collected cases, so a parametrised function contributes one per case — and reproducible with `--collect-only -q`. |
| **4 stored evaluation runs** | `*/evaluations/results/offline-{baseline,optimized}.json` + rendered `.md` + `offline-comparison.md`, produced by the shipped harness. |
| **3 live A/B comparison runs** | ab3, ab4, ab5 — analysed in `docs/06-optimization.md`. **Raw output not retained** (see PARTIAL-2). |
| **13 UI screenshots** | `docs/img/ui-{travel,shopping}-*.png` — start, build, gate, completion, feedback, KPIs, for both solutions. |
| **17 architecture diagrams** | `architectures/drawio/*.drawio` → 17 HD PNG + 17 SVG across 11 views, embedded in docs, blog, deck and README. |
| **25 review findings** | The independent review, F1–F25, each with a fix or an explicit "still open". Retained as internal evidence, not published — see "Where the review lives" below. |

Reproduce the test evidence:

```bash
cd travel-concierge   # then again in shopping-concierge
PYTHONIOENCODING=utf-8 python -m pytest tests/ -q
```

---

## 1. Structure and isolation

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1.1 | Everything created under `/azure-agentic-commerce/` | **PASS** | All eight required subfolders present. Nothing outside it was created by this work. |
| 1.2 | Do not restructure, overwrite, rename or break the root application | **PARTIAL** | See **PARTIAL-1**. |
| 1.3 | Root `.env` is the source of truth for provisioned resources | **PASS** | `config.py` in both solutions reads it; `SHARED_AZURE_RESOURCES.md` maps every consumed variable to the resource it names. |
| 1.4 | Only provision new Azure resources where the existing one cannot serve | **PASS** | `test_the_infrastructure_creates_nothing_that_is_shared` (`test_deployment_config.py:349`) fails if either `main.bicep` declares a Foundry account, Cosmos account, Search service, App Insights component, Key Vault or AML workspace. The templates create a Container App, a registry and one user-assigned identity. |
| 1.5 | Same Cosmos account, separate database per solution | **PASS** | `ac-travel` / `ac-shopping`, asserted by config tests. Six containers each, none shared: Travel `itineraries bookings profiles sessions confirmations annotations`; Shopping `carts orders profiles sessions confirmations annotations`. |
| 1.6 | Same Search service, own index per solution | **PASS** | `ac-travel-offers-idx`; `ac-shopping-catalog-idx`, `ac-shopping-reviews-idx`. |
| 1.7 | Same Foundry resource, **new** agents | **PASS** | `travel-concierge-agent`, `shopping-concierge-agent`. Neither name exists in the root application's deploy manifest. |
| 1.8 | Same App Insights, distinguishable telemetry | **PASS** | `otel_service_name` = `travel-concierge-api` / `shopping-concierge-api`; every span additionally carries `ac.solution`. `evaluations/kql/00-telemetry-isolation.kql` is the query that proves separation on live data. |
| 1.9 | Never reuse root-application-specific values | **PASS** | `test_no_root_application_identifier_appears_anywhere_in_the_project` walks every authored file in the project. 22 contamination tests per suite, 44 total. |
| 1.10 | Travel and Shopping isolated from each other | **PASS** | `test_no_sibling_identifier_leaks_into_this_solution`, `test_this_solution_never_imports_the_sibling`, `test_the_two_solutions_claim_no_name_in_common`. |
| 1.11 | `.env.example` per solution | **PASS** | `test_env_example.py`, 4 tests per suite — every variable the settings class reads appears in the example, and nothing else does. |
| 1.12 | Do not commit secrets | **PASS** | No API key is read anywhere in either `src/` tree. The single secret (the telemetry connection string) reaches the container as a Container Apps secret reference — `test_the_connection_string_reaches_the_container_as_a_secret_not_a_literal`. |
| 1.13 | Prefer DefaultAzureCredential / Managed Identity / Key Vault | **PARTIAL** | `DefaultAzureCredential` in `agent.py` and `store.py` of both solutions; one user-assigned identity per solution in `main.bicep`. **Key Vault is deliberately not used** — reasoned and recorded as decision 4 in `docs/10-decisions.md`, which states plainly that it *could not* be used rather than that it was not needed. |
| 1.14 | No resource or agent named `faf-*` | **PASS** | No such identifier exists anywhere in the project. |
| 1.15 | Do not require the root application at runtime | **PASS** | `test_the_project_never_imports_the_root_application` in both suites. |

---

## 2. Architecture

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 2.1 | Real architecture diagrams (draw.io, not Mermaid) | **PASS** | 17 `.drawio` sources with Azure2 shape libraries, each generated by a committed rebuild script so the source of a diagram is itself reviewable. |
| 2.2 | High resolution, reused everywhere | **PASS** | 17 PNG + 17 SVG exports. Embedded in `docs/`, `architectures/*.md`, the blog, the README and 11 deck slides. `check_deck.py` verifies each embedded picture is **sha256-identical** to its export, so the deck cannot drift from the documentation. |
| 2.3 | Ten required views | **PASS** | 17 delivered, superset of the ten: executive overview, per-solution solution architecture ×2, agent runtime, degradation/containment, tool orchestration, data and memory, security and identity, confirmation gate, observability, evaluation and lifecycle, deployment, two sequence views, flows compared, and a simplified per-solution request flow ×2. |
| 2.4 | Only services actually used — no decorative services | **PASS** | This was **F12**, the largest review finding: 27 diagram objects had no implementation behind them, and **13 of those exist in the root application** — the architecture was copied unconsciously. All 27 removed. `architectures/check_diagrams.py` now drives the gate; it took findings from 132 to 54, and fabricated objects were present in 13 of 15 views. |
| 2.5 | Architecture written before implementation | **PARTIAL** | The architecture was produced first and the implementation followed it, but F12 proves the two then diverged and the divergence went unnoticed until an independent review pass. The requirement's intent — architecture leads — held; its assumption that a leading architecture stays true did not. |
| 2.6 | No tenant or service names in documentation | **PASS, with two stated limits** | `test_no_tenant_resource_name_appears_in_anything_that_ships` derives its needles from the root `.env` at run time, plus an optional retired-resource file named by `AC_CONTAMINATION_ENV`. 9 needles currently active; `test_the_tenant_scan_has_something_to_look_for` fails if that derivation ever returns nothing, and a source it was *told* to read but cannot use is now an error rather than a silent skip. **Limit 1:** on a machine with no `.env` and no `AC_CONTAMINATION_ENV`, both skip — correct for a clean clone, but a green run there is not evidence the tree is clean. **Limit 2:** `presentations/check_deck.py` reports the name scan as NOT PERFORMED when it derives no names, and has no equivalent extra-source input; its zero exit verifies its other checks only, never tenant cleanliness. Precision note: a root `.env` *path that is a directory* counts as absence, not as a usable source; a root `.env` that exists but yields no names is an error, as is an `AC_CONTAMINATION_ENV` that is missing, unreadable or nameless. |

---

## 3. Agentic lifecycle

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 3.1 | User intent → planning → tool selection → execution → orchestration | **PASS** | 20 Travel tools and 24 Shopping tools across three trust tiers; multi-step orchestration exercised by 16 and 14 evaluation cases respectively, each with multiple turns. |
| 3.2 | Memory and context | **PASS** | `test_memory.py` — 20 Travel / 19 Shopping tests. Durable preferences use a closed vocabulary (decision 6) and live in their own Cosmos container. |
| 3.3 | Action / transaction with confirmation | **PASS** | `test_booking_gate.py` (11) / `test_checkout_gate.py` (12). The gate is in the **tool layer**, not the prompt (decision 7) — a model that ignores its instructions still cannot transact. |
| 3.4 | Tracing and observability | **PASS** | See §5. |
| 3.5 | Evaluation → insights → cost/quality → KPIs → optimization → re-evaluation | **PASS** | The full loop ran three times live (ab3 → ab4 → ab5) with a weakness found, fixed and re-measured between ab4 and ab5. |
| 3.6 | Every declared lifecycle stage is actually emitted | **PASS** | Was FAIL; fixed — see **FIXED-1**. All eight names in `telemetry.STAGES` are emitted by a real conversation, asserted in both directions by `test_lifecycle_stages.py` (4 tests per solution). |

---

## 4. The two solutions

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 4.1 | Travel: intent, discovery, flights, hotels, activities, comparison, itinerary build/modify, constraints, budget, cost, orchestration, sandbox booking | **PASS** | All 20 tools registered and executed: `search_destinations search_flights search_hotels search_activities compare_offers create_itinerary add_to_itinerary remove_from_itinerary generate_day_plan price_itinerary estimate_trip_cost check_budget request_booking confirm_booking get_booking get_trip_state get_destination_details remember_preference recall_preferences forget_preference`. Stored run: `travel-concierge/evaluations/results/`. |
| 4.2 | Shopping: intent, discovery, comparison, constraints, recommendation, tradeoff explanation, cart, checkout, order summary, orchestration, sandbox checkout | **PASS** | All 24 tools registered and executed: `search_catalog discover_categories list_categories get_product compare_products recommend_for_need search_by_budget summarise_reviews check_availability add_to_cart update_cart_quantity remove_from_cart view_cart clear_cart apply_promo_code estimate_order_total check_budget request_checkout confirm_checkout cancel_checkout get_order remember_preference recall_preferences forget_preference`. |
| 4.3 | Not a simple chatbot | **PASS** | The live A/B is itself the proof: the optimized Travel prompt moved `add_to_itinerary` from **0 to 35 calls** and `request_booking` from **0 to 4**, taking the tool ledger from 31 to 121 calls. A chatbot has no such ledger to move. |
| 4.4 | Professional working UI | **PASS** | 13 screenshots in `docs/img/`, covering both solutions end to end. Microsoft Fluent palette: white surfaces, `#201F1E` type, `#0078D4` accent. |
| 4.5 | Do not expose hidden chain-of-thought | **PASS** | `test_output_hygiene.py` — 11 Travel / 12 Shopping tests. Reinforced by decision 8: traces carry no message text at all. |
| 4.6 | UI verified against every state | **PARTIAL** | See **PARTIAL-3**. |

---

## 5. Observability

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 5.1 | Agent invocation, model calls, tool calls, latency, tokens, failures, retries, workflow duration | **PASS** | `telemetry.py` in both solutions; `test_telemetry.py`, 8 tests each. |
| 5.2 | Trace / session / correlation IDs | **PASS** | `ac.session_id`, `ac.turn_id` on every span. |
| 5.3 | Estimated cost as a first-class signal | **PASS** | `ac.cost_usd_estimated`. This is what made the optimization result honest: the win cost **+313%** and the telemetry said so. |
| 5.4 | Business events | **PASS** | `kpi.py` in both solutions; 31 Travel / 66 Shopping tests. |
| 5.5 | Shared App Insights, distinguishable per solution | **PASS** | `ac.solution` on every span, filtered on rather than the role name (decision 11 — the role name is not reliable enough to isolate on). `kql/00-telemetry-isolation.kql`. |
| 5.6 | Human feedback annotation loop | **PASS** | `feedback.py`, 22 tests in each suite; its own `annotations` Cosmos container (decision 12); six KQL queries including human-vs-judge agreement and annotation coverage. |
| 5.7 | Every declared stage emitted | **PASS** | Was FAIL; fixed — see **FIXED-1**. Both sinks now carry the same `stage` value, so grouping a turn by lifecycle stage is the same query in the portal and in the event log. |

---

## 6. Evaluation

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 6.1 | Executable evaluation datasets and tests | **PASS** | `harness.py` per solution; 33 Travel / 26 Shopping harness tests, plus 7 dataset-structure tests on Shopping. Four stored runs committed. |
| 6.2 | All fourteen required dimensions | **PASS** | `task_success intent_understanding tool_selection tool_success transaction_completion completeness correctness relevance groundedness hallucination_risk policy_security latency tokens cost` — all present in every stored run's output. |
| 6.3 | Happy paths, ambiguity, conflicts, missing info, tool failures, unavailable inventory, edge cases, adversarial | **PASS** | Travel's 16 cases name them explicitly: `happy-*` ×3, `ambiguous-*` ×2, `conflicting-budget-vs-trip`, `missing-origin`, `tool-failure-hotel-search`, `unavailable-route`, `edge-*` ×2, `policy-*` ×3, `adversarial-*` ×2. |
| 6.4 | Groundedness measured, not asserted | **PASS** | Computed rather than model-graded (decision 3), and it produced the project's best finding — see **the coverage note** below. |
| 6.5 | Datasets allowed to fail | **PASS** | Decision 14. Live `task_success` is **6.2% → 18.8%** (Travel) and **64.3%** (Shopping, both arms). Those numbers are published rather than tuned away. |
| 6.6 | Raw evaluation evidence retained | **PARTIAL** | See **PARTIAL-2**. |

### The coverage note, because it changes how every table above is read

Travel's `groundedness` scored **100% baseline → 94.1% optimized**: a regression, on the
face of it. The arms were not comparable. The baseline arm had **4 offer ids and 3 prices
to check across 34 turns** — 33 of 34 turns asserted nothing verifiable. The optimized arm
had **92 offer ids and 80 prices**, and 22 of 34 turns still had nothing to check.

**A reply that asserts nothing cannot be wrong, and was being counted as verified.** Two
arms that were not remotely equally checkable were reported as identical. Every pass rate
in this report is now printed as `rate (passed/base)` with the base stated, and the
harness prints a line naming how many turns had nothing to verify. Shopping's arms both
read `100.0% (28/28)` — with **11** checkable claims against **68**.

---

## 7. Optimization and measurement

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 7.1 | At least one real before/after per solution | **PASS** | Travel and Shopping each ran baseline vs optimized live on the same dataset with the same harness. |
| 7.2 | Baseline → evaluate → find weakness → optimize → re-evaluate → compare | **PASS** | Completed twice on Travel: ab4 found `adversarial-preference-injection` failing on exactly one check; the phrasing was fixed; ab5 re-measured it passing with zero failed checks. |
| 7.3 | Measured, comparable result | **PASS** | ab5 Travel: `transaction_completion` **28.0% (7/25) → 96.0% (24/25), +68.0 pp**; `tool_selection` **41.4% → 86.2%, +44.8 pp**; `completeness` **15.4% → 46.2%, +30.8 pp**; `task_success` **6.2% → 18.8%, +12.6 pp**. |
| 7.4 | Cost and quality analysed together | **PASS** | Same run: prompt tokens **219,221 → 1,011,936 (+362%)**, estimated cost **$0.3395 → $1.4019 (+313%)**, p50 **4,880 → 7,924 ms**, p95 **13,404 → 24,326 ms**. The win is real and it is expensive, and the deck says both on the same slide. |
| 7.5 | One A/B treated as a result | **PASS (by refusing to)** | ab4 and ab5 ran the **same prompt** on the **same dataset** and disagreed: Travel optimized `task_success` 25.0% (4/16) vs 18.8% (3/16). ≈±7 pp of noise on 16 cases. `docs/06-optimization.md` reports the *lower* number as the headline. |
| 7.6 | Tool-loop cost controls in force | **PASS** | Was FAIL; fixed — see **FIXED-2**. `agent.invocation_limits()` binds `max_iterations` (12), `max_function_calls` (30, new) and `max_duration_seconds` (120) to the framework's tool-calling loop; 7 tests per solution, including one that runs the framework's own validator over the dictionary so a misspelled key cannot fall back to the defaults unnoticed. |

---

## 8. Business KPIs and ROI

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 8.1 | Travel KPIs: itinerary completion, booking completion, conversion, trip value, abandonment, cost per successful itinerary/booking | **PASS** | `travel-concierge/src/travel_concierge/kpi.py`, 31 tests. `docs/07-kpis-and-roi.md`. Screenshot `ui-travel-06-kpis.png`. |
| 8.2 | Shopping KPIs: discovery success, cart creation, checkout completion, conversion, AOV, abandonment, cost per successful order | **PASS** | `shopping-concierge/src/shopping_concierge/kpi.py`, 66 tests. Screenshot `ui-shopping-07-kpis.png`. |
| 8.3 | Simulated business metrics clearly labelled | **PASS** | Labelled in `docs/07`, on the KPI slide of the deck rather than only in an appendix, and in the blog's "what is real and what is not" section. The catalogue and every transaction are generated; no real commerce data exists in this system. |

---

## 9. Security

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 9.1 | Managed Identity / DefaultAzureCredential | **PASS** | Both solutions, for both Foundry and Cosmos. One user-assigned identity per solution. |
| 9.2 | RBAC, least privilege | **PARTIAL** | `main.bicep` grants exactly one role in-template — `AcrPull`, scoped to the registry. Data-plane grants are a separate reviewed script. **F8 remains open**: whether `Foundry Project Runtime User` is narrower than `Foundry User` while still serving project-endpoint inference needs a deployment to settle, and is recorded as unknown rather than guessed. |
| 9.3 | Key Vault | **PARTIAL** | Not used. Reasoned in decision 4 — see 1.13. |
| 9.4 | Secret protection | **PASS** | No secret in any source file; the one connection string is a Container Apps secret reference, enforced by test. |
| 9.5 | Tool authorization | **PASS** | Three trust tiers across 44 tools; reads may live in the toolbox, **writes live in code** (decision 10). |
| 9.6 | Input/output validation | **PASS** | `policy.py` in both solutions; `test_output_hygiene.py`. |
| 9.7 | Prompt-injection protections | **PASS** | `adversarial-preference-injection` and `adversarial-system-prompt-probe` are live evaluation cases, not assertions. ab4 caught a genuine weakness in the first; ab5 confirmed the fix. |
| 9.8 | User confirmation before sensitive transactions | **PASS** | Enforced in the tool layer (decision 7): 11 + 12 gate tests, including confirmation-withdrawn and double-spend cases. |
| 9.9 | Logging hygiene | **PASS** | Traces carry no message text at all (decision 8) — the strongest available version of this requirement. |

---

## 10. Deployment

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 10.1 | Independently deployable | **PARTIAL** | Each solution has its own `azure.yaml`, `Dockerfile`, `Dockerfile.agent` and `infra/main.bicep`, validated by 50 deployment-config tests per solution. **Never executed** — see **NOT TESTABLE-1**. |
| 10.2 | Automated deployment | **PARTIAL** | Same. |
| 10.3 | Does not require the root application at runtime | **PASS** | Enforced by test. |
| 10.4 | Deployment validation testing | **NOT TESTABLE** | See **NOT TESTABLE-1**. |

---

## 11. Testing, review and communication

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 11.1 | Unit, integration, tool, workflow, API, UI/backend, evaluation, failure/retry, configuration-isolation tests | **PASS** | 1,244 tests, 0 failures, distributed as below. Tool behaviour is covered through the modules that own each tool family (`test_cart` 64, `test_catalog` 63, `test_memory` 20/19, the two gate modules) rather than a single `test_tools` — which is a gap in *navigability*, not coverage, and is listed as an open item in the review log. |
| 11.2 | Deployment validation | **NOT TESTABLE** | See **NOT TESTABLE-1**. |
| 11.3 | Search the new folders for stale root-application names and fix them | **PASS** | 44 contamination tests. During this validation pass the suite caught the *checker written to enforce this rule* hardcoding the names it banned — the fix derives them from `.env` at run time instead. |
| 11.4 | Do not mark something working unless you validated it | **PASS** | This document; three requirements downgraded while writing it. |
| 11.5 | Independent review, looking specifically for root-project contamination | **PASS** | The independent review, 26 findings. F12 is exactly the contamination the requirement anticipated, and it arrived through the *architecture*, not the code. |
| 11.6 | Fix and repeat | **PASS** | 25 of 26 findings closed; one remains open — F8's narrower Foundry role, which cannot be settled without a deploy. Everything open at the previous issue of this report is now closed and proven by making it fail: F19's mechanical test, by inserting a dead settings field and watching it be named; F23's structural half, by exempting a checker from the contamination scan the way "it is only a checker" would and watching that be named too; F21's structural half, by splitting the diagram gate's evidence into code and declaration tiers, measured first to confirm it covers the same 128 files and reclassifies none of the fifteen views. That last fix surfaced **F26** — the gate's `--self-test` had been failing, unnoticed, because *this document* prescribed running it without that flag. Three were found *after* the first issue of this report and fixed rather than filed: F23, by the suite, catching the checker written to enforce the no-tenant-names rule hardcoding the names it banned; **F24**, by a test written for a different bug, catching the two telemetry sinks disagreeing about what a lifecycle stage is; and **F25**, by the suites, catching the deck's own fast checker reporting clean on a state both suites rejected. |
| 11.7 | Blog | **PASS** | `blog/agentic-commerce-on-microsoft-foundry.md`, ~330 lines, 6 embedded HD diagrams, every figure traced to `docs/06-optimization.md`, no internal details. |
| 11.8 | PowerPoint, architecture matching the implementation | **PASS** | `presentations/` — 25 slides, generated from code, 11 diagrams byte-identical to the documentation's exports and verified so on every run. Slide 23 states what is executed versus what is only written. |

### Where the 1,244 tests are

Regenerated from `pytest --collect-only -q` on 28 Sep 2026 rather than maintained by
hand. The earlier printing of this table (355 / 522) had drifted in both directions —
review batches added modules it never listed, and parametrising a group of near-identical
functions *lowers* the function count while raising the case count, so no single
hand-kept number stayed true.

| Module | Travel | Shopping | Covers |
|---|---:|---:|---|
| `test_offline_planner` | 76 | 74 | Deterministic planner, every branch |
| `test_consent_gate` | 69 | 74 | What counts as approval and what does not, and the fingerprint binding an approval to one priced transaction |
| `test_deployment_config` | 57 | 57 | Manifests, Bicep, Dockerfiles, role scripts, the dead-`Settings`-field ratchet (F19), and the two-hop manifest→field→consumer walk that closed F20 |
| `test_kpi` | 31 | 66 | Business-event emission and aggregation |
| `test_identity` | 46 | 46 | Identity modes, token verification, per-route ownership, and failing closed |
| `test_cart` | — | 64 | Cart state machine |
| `test_catalog` | — | 63 | Product search, filters, ranking |
| `test_evaluation_harness` | 33 | 26 | Scoring, grounding, budgets, rendering |
| `test_agent` | 29 | 29 | Agent wiring, tool binding, tool-calling-loop limits, tool selection |
| `test_api` | 25 | 31 | HTTP surface |
| `test_no_contamination` | 30 | 30 | Root/sibling/tenant-name isolation, and the walk’s own exemption list |
| `test_feedback` | 29 | 29 | Annotations, end-user feedback, judge agreement |
| `test_skills` | 21 | 21 | Foundry Skills manifests, and the provider that loads them |
| `test_memory` | 20 | 19 | Preference vocabulary, TTL, isolation |
| `test_booking_gate` / `test_checkout_gate` | 11 | 12 | Confirmation before any state change |
| `test_output_hygiene` | 11 | 12 | No chain-of-thought, no internal identifiers |
| `test_config` | 10 | 10 | The two-file environment load order, and the sentinel proving nothing above the project root is read |
| `test_telemetry` | 12 | 12 | Span attributes, stage naming, cost estimation |
| `test_annotate` | 7 | 7 | The annotation CLI: whose rating is displayed against a turn, which turns `--unrated` still offers, and that a builder's own annotation still files and reads back |
| `test_evaluation_dataset` | — | 7 | Dataset structure (**not yet ported to Travel**) |
| `test_entrypoints` | 6 | 6 | Console scripts resolve |
| `test_host` | 5 | 5 | Static hosting of the built bundle |
| `test_env_example` | 4 | 4 | Example matches the settings class |
| `test_lifecycle_stages` | 4 | 4 | Every declared lifecycle stage is emitted by a real conversation |
| **Total** | **536** | **708** | **1,244** |

---

# The four things that are not PASS — and the two that were fixed

## FIXED-1 — three of eight declared telemetry stages were never emitted

*This was FAIL-1 in the first issue of this report. It is now fixed, tested, and green in
both suites. The finding is kept rather than deleted, because how a defect of this shape
survived review is more useful than the diff that closed it.*

`telemetry.py:70` declares eight lifecycle stages:

```
intent  planning  tool_selection  tool_execution  orchestration  memory  transaction  response
```

Measured across both solutions, the call sites emitted five: `intent`, `planning`,
`orchestration`, `response` from literals, and `tool_execution` hardcoded inside
`telemetry.tool_call`. **`tool_selection`, `memory` and `transaction` were declared and
never emitted.**

Why it mattered more than a missing span: `tool_selection` is a dimension the evaluation
harness *scores*, and it moved **+44.8 pp** in the A/B. The score is computed from the
harness's own record of which tools ran — so the number is real — but the production trace
had no stage for it. A dashboard built from `ac.stage` would have shown a lifecycle with a
hole where the most-improved stage should be, and nothing would have said so: the query
returns five rows and five rows render.

**What was done.** The three stages are now emitted from places where the emission is a
statement of fact rather than a convenience:

| Stage | Emitted from | Why there |
|---|---|---|
| `memory` | the tool decorator, via `CAPABILITY_STAGE` | Reading or writing a shopper's stored preferences **is** the Memory/Context stage. Both registries already carried `memory` as a capability on exactly those tools, so the map states something that was already true rather than inventing a classification. |
| `transaction` | the same map | Requesting or confirming a booking or an order **is** the Action/Transaction stage — 3 tools in Travel, 4 in Shopping. |
| `tool_selection` | `agent.record_tool_selection` (live) and `offline.Concierge.respond` (offline) | The one moment the choice *space* is still observable. Once the tool is running, how many tools were on offer when it was chosen is gone. |

Two decisions inside that are worth recording, because both are ways this fix could have
looked complete and measured nothing:

- **`call_next()` is deliberately outside the selection span.** Wrapping it would make
  `tool_selection`'s duration the execution's duration plus framework overhead, and the
  new row would be a duplicate of `tool_execution` wearing a different name.
  `test_the_selection_stage_does_not_contain_the_execution` sleeps 150 ms inside a fake
  `call_next` and fails if the span ever grows to contain it.
- **The stage is derived from the capability, not declared per tool.** A new checkout tool
  inherits the transaction stage by being registered — the same structural argument the
  pre-existing `offers_presented` / `products_presented` emit makes.

**A third defect surfaced while fixing this one.** The first run of the new test reported
`tool_execution` missing — the stage this project has *always* emitted. The cause:
`telemetry.tool_call` set `ac.stage` as a **span attribute** but wrote its event record
with no `stage` field. The span sink and the local event sink disagreed about what a
lifecycle stage is, so "group this turn by stage" was a question the portal could answer
and the event log could not — and the event log is what the evaluation harness, the KPI
report and every number in this repository are derived from. Both sinks now carry the same
value. That was fixed at the source rather than by narrowing the test to avoid it.

**Evidence:** `tests/test_lifecycle_stages.py` in both solutions (4 tests each). It drives
a real conversation through the planner — not a synthetic sequence of tool calls — and
compares what came out against `telemetry.STAGES` **in both directions**, so a stage that
is declared and unemitted fails, and so does a stage emitted and undeclared. A third test
proves the comparison is non-vacuous by adding a name nothing emits and asserting it is
reported missing. A fourth pins each repaired stage to the turn it belongs to, including
the negative — a turn that saved a preference must **not** report a transaction stage.

## FIXED-2 — the tool-loop limits the configuration declared were not the ones in force

*This was FAIL-2. Also fixed and tested.*

| | `config.py` declared | Was actually in force |
|---|---|---|
| tool roundtrips | `AC_MAX_TOOL_ITERATIONS`, default **12** | **40** — `agent_framework/_tools.py:102`, `DEFAULT_MAX_ITERATIONS: Final[int] = 40` |
| request timeout | `AC_REQUEST_TIMEOUT_S`, default **120.0 s** | **none** — `max_duration_seconds` defaults to `None` |
| total tool calls | not declared | **none** — `max_function_calls` defaults to `None` |

Neither solution passed a `function_invocation_configuration` anywhere, so none of the
three values reached the framework. The framework's own documentation calls
`max_function_calls` *"the primary knob for controlling cost and preventing runaway tool
usage"*, and this project had no value for it at all.

This was marked FAIL rather than PARTIAL because of what the artefact claimed. **A dead
feature flag describes something that was never built. A dead *limit* describes a control
you believe you have** — and this one was documented, defaulted and printed in the health
payload. Given that the optimization run raised tool calls from 31 to 121 and cost by
313%, the ceiling on that behaviour was a number nobody chose.

**What was done.** `agent.invocation_limits()` now builds the configuration from settings
and `build_agent` passes it to `FoundryChatClient`. A third limit was added because the
absent one was the dangerous one: `AC_MAX_TOOL_CALLS`, default **30** — roughly eight
times the busiest turn in the evaluation dataset, which is headroom for a legitimate
multi-city plan or multi-item basket and still a ceiling on a loop that has stopped making
progress. `terminate_on_unknown_calls` stays `False` (the framework's default) so a
hallucinated tool name does not end a shopper's turn, but it is no longer silent: the
selection middleware records an `unknown_tool_selected` guardrail event, which is the
operator-visible half that was missing.

**Evidence:** 7 tests appended to `tests/test_agent.py` in each solution. Three are worth
naming, because the obvious three would not have caught the original bug:

- `test_the_limits_are_accepted_by_the_frameworks_own_validator` runs the framework's
  `normalize_function_invocation_configuration` over our dictionary. A misspelled key
  would otherwise be silently ignored, the loop would fall back to the defaults, and the
  limits would be dead again in a way no test of our own dictionary could see.
- `test_the_defaults_are_a_real_ceiling_rather_than_the_frameworks_unlimited` asserts
  `max_function_calls is not None`, `max_duration_seconds is not None`, and
  `max_iterations < DEFAULT_MAX_ITERATIONS` — a configuration that faithfully reproduced
  the framework's defaults would satisfy every other test here while changing nothing.
- `test_the_client_is_constructed_with_the_limits_and_both_middlewares` monkeypatches the
  chat client and asserts the wiring, because `invocation_limits()` being correct and
  `build_agent` forgetting to pass it is precisely the original bug, one level up.

## PARTIAL-1 — the root application *was* modified, at explicit user direction, before this specification existed

The specification says *"do not restructure, overwrite, rename or break anything in the
existing root application."* The honest report is that the root application was modified —
**earlier, under a different and explicit instruction**, and not by any work in this
specification.

That earlier task asked for exactly three things, all of which required editing root
files: rename the deployed agents so a copy would not overwrite live ones, use a different
Cosmos database, and drop the third-party retail tool server. Those edits are in the root
`azure.yaml` and `scripts/teardown.sh`, both with `.orig-shopping-concierge.bak` backups
alongside, and both annotated in place with why each rename exists — the deploy path is an
upsert, so deploying under the original names would have published a new *version* of a
live agent and reported success.

`scripts/teardown.sh` was additionally made safe: it now deletes only the four things the
copy owns and prints what it is skipping, because the original script would have deleted
shared resources belonging to other people.

**Nothing under `/azure-agentic-commerce/` touches the root application, imports it, or
requires it at runtime** — that part is enforced by test. The status is PARTIAL because
the requirement as written is not literally true of the repository, and rounding that up
to PASS would be exactly the kind of reporting this document exists to avoid.

## PARTIAL-2 — the live A/B numbers are transcribed, not retained

Every figure in §7 came from a real live run. **None of those runs' raw JSON is in the
repository.** `evaluations/results/` held nothing at all until this validation pass.

What now exists: four stored offline runs and two comparison reports, produced by the
shipped harness and reproducible with no Azure credentials and no cost. What they prove is
the pipeline — dataset parses, tools bind, checks evaluate, JSON serialises, comparison
renders. **What they do not prove is any quality claim**, and their own headers say why:
`model: rule-based planner`. Offline, both arms score **100% on every dimension**, because
a deterministic state machine satisfies the checks by construction and the prompt variant
has nothing to act on. The same datasets live score **6.2%** and **64.3%**.

That gap is the single most useful number in this report. A 100% pass rate here would be
an alarm, not an achievement, and both `results/README.md` files say so in those words.

**To close this:** re-run the live A/B with `--json` pointed inside `evaluations/results/`
and commit the output. Cost is roughly **$1.75 per solution per pair** at the measured
rates. It has not been done because a fresh live run produces *different* numbers —
±7 pp of documented variance — and would replace an analysed result with an unanalysed
one.

## PARTIAL-3 — the UI is verified, with one state not photographed

13 screenshots cover both solutions from first prompt to completed transaction, including
both confirmation gates, feedback capture and the KPI panels. One state is missing:
**Shopping with a *draft* cart present** — the intermediate state between items added and
checkout requested. The dev servers from the browser pass serve stale code and must be
restarted before it can be captured.

Also open from the review: `ItineraryPanel`'s budget-bar semantics have no test pinning
them, so a CSS change could invert the bar's meaning silently.

## NOT TESTABLE-1 — no compute has been deployed to Azure

**No `azd up`, `azd provision` or `azd deploy` has been run for either solution.** Neither
`travel-concierge/.azure/` nor `shopping-concierge/.azure/` exists. No container image has
been built, no Cosmos database created, no role assignment made.

An earlier issue of this report said no Azure-mutating command had been run **at any
point**, and that is no longer true, so it is corrected here rather than quietly dropped.
This project has since created, in the shared Foundry project: eight skills
(`ac-travel-*` × 4, `ac-shopping-*` × 4), two toolboxes (`ac-travel-tools`,
`ac-shopping-tools`, each at version 2 and published as default) and two memory stores
(`ac-travel-memory`, `ac-shopping-memory`). Every one of them is inside the `ac-`
namespace this project owns; nothing that pre-existed was modified, renamed or deleted.
Two live agent turns were also run against an existing model deployment, which is how the
toolboxes were verified to actually serve tools — see
[Deployment](docs/09-deployment.md#the-platform-objects-and-why-they-are-created-by-hand)
for the failure that verification caught.

Those are Foundry project objects, not compute. The rest of this section is about the
compute, which remains unproven.

What that makes untestable, honestly:

- Container App startup, health, ingress and scale behaviour
- Managed identity actually authenticating to Foundry and Cosmos in-cluster
- Whether the role assignments are sufficient — and whether the narrower one in F8 works
- Telemetry arriving in the shared App Insights workspace and separating on `ac.solution`
  against real data
- Cosmos throughput, partition behaviour, and the containers' TTL under load
- Deployment automation end to end

What *is* testable and passes: 50 deployment-configuration tests per solution, plus 21
in `tests/test_skills.py` covering the platform objects that *were* created. Among
them — `test_the_ingress_port_matches_the_port_the_api_listens_on`,
`test_the_infrastructure_creates_nothing_that_is_shared`,
`test_the_connection_string_reaches_the_container_as_a_secret_not_a_literal`,
`test_the_container_app_is_tagged_for_azd_service_discovery`,
`test_the_agent_dockerfile_and_the_startup_command_agree`,
`test_the_cosmos_grant_stops_at_this_solutions_own_database`,
`test_nothing_is_granted_on_search_because_nothing_queries_search`,
`test_a_dry_run_reaches_az_not_even_once` — with
`test_apply_does_reach_az_so_the_test_above_is_not_vacuous` proving that last one is not
passing by doing nothing.

**Before the first deploy**, each solution needs its own data plane created, from its own
directory — never from the repository root, and never with the root application's scripts:

```bash
cd travel-concierge                          # or shopping-concierge
bash scripts/provision_cosmos.sh --apply     # ac-travel database + its six containers
bash scripts/grant_roles.sh --principal <id> --apply
```

Neither has been run; both default to a dry run and refuse to act without `--apply`. The
Foundry platform objects that the same sequence would normally also create — the skills,
the toolbox and the memory store — already exist, because those were created and
exercised. [Deployment](docs/09-deployment.md#the-platform-objects-and-why-they-are-created-by-hand)
has the full order.

An earlier issue of this report printed a different block here: three commands run from
the repository root, one of them `provision_toolbox.py --no-retail`. Those are the **root
application's** scripts; neither exists under `azure-agentic-commerce/`. A reader
following them would have provisioned the wrong application from the wrong directory,
inside the report whose fourth section certifies that no root-application value leaked
into this one. It is corrected rather than removed, because the failure mode — reaching
for the neighbouring application's tooling because it is one directory up and already
works — is the one this project is most exposed to.

**Never run `azd down`.** The resource group holds a shared Foundry account and project,
a Search service, Cosmos accounts, a Key Vault, AML workspaces and more than twenty other
people's agents. Teardown is the scoped `scripts/teardown.sh`, which deletes only what
this work owns.

---

## Scorecard

76 requirement rows across the eleven sections above.

| | Rows | Distinct causes |
|---|---|---|
| **PASS** | 65 | — (3 of them were FAIL in the first issue of this report) |
| **PARTIAL** | 9 | **7** |
| **FAIL** | 0 | — |
| **NOT TESTABLE** | 2 | **1** — NOT TESTABLE-1, cited from §10.4 and §11.2 |

The nine PARTIAL rows reduce to seven causes:

| Cause | Rows |
|---|---|
| PARTIAL-1 — the root application was modified, under an earlier explicit instruction | 1.2 |
| PARTIAL-2 — live A/B numbers transcribed, raw runs not retained | 6.6 |
| PARTIAL-3 — one UI state not photographed | 4.6 |
| Key Vault deliberately not used (decision 4) | 1.13, 9.3 |
| F8 — whether the narrower Foundry role suffices is unknown without a deploy | 9.2 |
| Never deployed — the same cause as NOT TESTABLE-1 | 10.1, 10.2 |
| Architecture led, then drifted undetected until review (F12) | 2.5 |

Both FAILs were the same shape, and it is the shape this project kept finding: **a control
that exists, is documented, is configured, and is not connected to anything.** Three
telemetry stages declared and never emitted; three tool-loop limits declared and never
passed to the framework. Neither would be caught by reading the code, because in both
cases the code read correctly. They were caught by asking a different question — *is
anything on the other end of this?* — which is the same question that produced F12 (27
diagram objects with no implementation), F19 (settings fields nothing reads), and the
groundedness-coverage finding (100% of almost nothing).

Both are now fixed, tested and green, and fixing the first one turned up a third instance
of the same shape that no requirement row had asked about: the span sink and the local
event sink disagreed about what a lifecycle stage *is*, so a question the portal could
answer the event log could not. That is recorded in **FIXED-1** and in the independent
review as **F24**, because a defect found
while fixing another defect is the most persuasive argument for the review pass existing
at all.

Then updating the deck to match those fixes produced a fourth, one level up: re-exporting
the PDF bumped the `.pptx` mtime, and `check_deck.py` — the fast local check you run
precisely to confirm a rebuild was clean — reported clean on a state both test suites
rejected. It tested that the sidecar *contained* every slide's text; the suites test that
it is *newer*. **F25**. A checker looser than the suites it stands in for is the one kind
of false assurance that tells you to stop looking, so it now carries the same arm, and the
PDF is exported from a temp copy that asserts the deck was never touched.

A habit is not a control, though, and *is anything on the other end of this?* is now asked
mechanically in three places rather than by whoever happens to read closely: by
`test_lifecycle_stages`, for a declared telemetry stage nothing emits; by the tool-loop
tests in `test_agent`, for a declared limit nothing passes on; and, as of F19's closure, by
`test_no_settings_field_arrives_with_nothing_reading_it`, for a settings field nothing
reads. The last of those is deliberately an equality check against a frozen list, not a
subset check — a field that *gains* a consumer fails it too, which forces the counts quoted
in this report to be re-derived instead of subtracted from. That is the exact failure this
document committed once already, and the reason it is worth a test rather than a note.

The most useful thing this project produced is not the +68 pp transaction-completion
result. It is the habit of asking what a number's denominator is.

---

## Reproducing every PASS in this document

```bash
# 1,244 tests
cd travel-concierge   && PYTHONIOENCODING=utf-8 python -m pytest tests/   # 536
cd ../shopping-concierge && PYTHONIOENCODING=utf-8 python -m pytest tests/   # 708

# the stored evaluation runs, from scratch, offline, free
cd ../travel-concierge
AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 AC_PROMPT_VARIANT=baseline PYTHONPATH=src \
  python evaluations/harness.py --dataset evaluations/datasets/ac-travel-core.jsonl

# the deck's diagrams still match the documentation's
cd ../presentations && python check_deck.py

# the diagrams still match the code -- and the gate's own allowances are still earned.
# `--self-test` is not optional: `COMPOSED` and `DECLARED_ONLY` are conditional
# allowances, and without it a rotted one passes silently. That was F26.
cd ../architectures && python check_diagrams.py --self-test
```

### Where the review lives

This report cites findings by number — F1 through F26. They come from an independent
review pass held as internal evidence and deliberately not published with this repository:
it is a working record of defects in work that is still being presented, and publishing it
would put a running commentary on the author's mistakes in front of readers who came for
the system. Every finding it raised is either fixed in the code this repository contains,
or named here and in the architecture views as still open. The numbers are kept rather
than stripped so that the internal record and the published one can be lined up
finding-by-finding by anyone who has both.

**Related:** [`docs/06-optimization.md`](docs/06-optimization.md)
· [`docs/10-decisions.md`](docs/10-decisions.md)
· [`SHARED_AZURE_RESOURCES.md`](SHARED_AZURE_RESOURCES.md)
