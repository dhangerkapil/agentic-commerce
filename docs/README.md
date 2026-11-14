# Documentation

**Agent continuation:** [engineering handoff](AGENT-HANDOFF.md) and
[conversation record](CHAT-HISTORY.md) preserve the architecture-refresh decisions,
private-repository transfer status, verification limits and next steps.

Cross-cutting documentation for both solutions. Anything that belongs to one of them
alone lives in that solution's own README; what is here is the material that only
makes sense across the pair — the lifecycle they both implement, the shared
Application Insights they both write to, the evaluation method they both use, and the
decisions that were taken once for both.

**Current extension:** both applications implement Decision-1 routing, ranking,
action checks and default-off prompt-injection/final-answer guardrails.
The affected local selection passed 760 tests, including 154 new guardrail
cases. These are scripted controls, not live model accuracy, optimization or
cloud E2E acceptance. The current plan and runbook below distinguish the new
source from the already-deployed D136 candidates.

| # | Document | What it answers |
|---|---|---|
| 01 | [Getting started](01-getting-started.md) | Run either solution in ten minutes, with and without Azure |
| 02 | [The agentic lifecycle](02-agentic-lifecycle.md) | Intent → planning → tools → memory → action → trace → evaluate → optimize, and where each stage lives in the code |
| 03 | [Observability](03-observability.md) | The span tree, the isolation dimensions, and the seven KQL queries |
| 04 | [Evaluation](04-evaluation.md) | The harness, the fourteen dimensions, and what each one actually rests on |
| 05 | [Human feedback](05-human-feedback.md) | Trace annotation and end-user feedback, and how both reach the evaluation |
| 06 | [Optimization](06-optimization.md) | The measured before/after for both solutions, including the parts that got worse |
| 07 | [KPIs and ROI](07-kpis-and-roi.md) | Business measures, cost per successful transaction, and what "simulated" means here |
| 08 | [Security](08-security.md) | Identity, least privilege, injection defence, and the confirmation gate |
| 09 | [Deployment](09-deployment.md) | Independent deployment of two applications onto one shared estate |
| 10 | [Decisions](10-decisions.md) | The architecture decisions, each with the alternative that was rejected and why |
| 11 | [Decision-1 multi-agent integration](11-decision1-multi-agent-plan.md) | Both specialist compositions, typed numerical decisions, configuration, evidence and cloud rollout gates |
| 12 | [Decision-1 rollout and evaluation](12-decision1-rollout-and-evaluation.md) | Current local results, exact cloud blockers, manual datasets, saved-event scoring, request budgets and new editable flows |
| 13 | [Visa prerequisites](13-visa-prerequisites.md) | What is built and verified for Visa — the Intelligent Commerce Connect sandbox rail (live since 11 November 2026) and the Visa Intelligent Commerce MCP rail (offline) — and what is still needed from Visa |
| 14 | [Customer demo runbook](14-customer-demo-runbook.md) | How to show both concierges to a customer who has never seen them: the story, the architecture of each app with Visa Intelligent Commerce Connect, the click-by-click demo and what to say, straight answers, recovery, and the evidence from 11 November 2026, with sources |
| 15 | [See Visa ICC working](15-see-visa-icc-working.md) | A step-by-step guide for anyone, no background needed: check that both apps pay through Visa Intelligent Commerce Connect, make a purchase, watch each call to Visa and its answer in Application Insights, find the authorization in Visa's sandbox Business Center, run a test by hand, and try to break the safety rules |
| 16 | [Read the code: one Visa ICC purchase](16-icc-code-walkthrough.md) | For engineers: one real purchase from the shopper's first question to the order, with the actual code at each step (Decision-1 routing and action check, the consent gate, the payment record, signing and encryption, the six Visa calls) and the live trace beside it |

The presenter's engineering runbook, with every rehearsal and check behind it, is [DEMO-RUNBOOK.md](DEMO-RUNBOOK.md);
the customer-facing deck and films are in [`showcase/`](showcase/README.md).

Architecture diagrams live in [`../architectures/`](../architectures/) and are
referenced from here rather than duplicated.

---

## Screenshots

The user interface captures used throughout these documents are in
[`img/`](img/). They are historical application captures, not proof that the
new Decision-1 guardrail UI or cloud journey has been accepted.

| Travel | Shopping |
|---|---|
| `ui-travel-01-start.png` | `ui-shopping-01-start.png` |
| `ui-travel-02-itinerary.png` | `ui-shopping-02-recommendation.png` |
| `ui-travel-03-booking-gate.png` | `ui-shopping-03-cart.png` |
| `ui-travel-04-booked.png` | `ui-shopping-04-checkout-gate.png` |
| `ui-travel-05-feedback.png` | `ui-shopping-05-ordered.png` |
| `ui-travel-06-kpis.png` | `ui-shopping-06-feedback.png` |
| | `ui-shopping-07-kpis.png` |

---

## A note on the numbers in these documents

Every figure quoted here was produced by a command in this repository. Where a figure
came from an offline run — the deterministic planner, no model — the document says so,
because offline runs structurally cannot measure token cost and reporting them as zero
would be a false pass rather than a missing one.

Business metrics are computed from simulated inventory and simulated transactions.
They are labelled *simulated* at every appearance. They are useful as a demonstration
of what the instrumentation measures and useless as a forecast of what a real
deployment would earn.
