# Executive overview

Two agentic commerce solutions, one shared Azure platform.

> **Current Decision-1 extension.** Both applications now have an optional
> coordinator plus four specialist agents. Decision-1 routes the first handoff,
> ranks retrieved choices and checks actions; additional input/session-fact,
> tool-result and final-answer security/quality checks are implemented locally
> and default off. The 760 passing affected tests are offline controls, not
> measured model accuracy or cloud acceptance. See the
> [current evidence and remaining gates](../docs/12-decision1-rollout-and-evaluation.md).
> The baseline drawing and older live-read statements below are historical;
> native Memory, identity, durability and release gates remain separate.

**Travel Concierge** turns "I want five days somewhere warm in March for under £1,500"
into a costed, bookable itinerary. **Shopping Concierge** turns "I need a laptop for
video editing under $2,000" into a justified recommendation and a completed cart.

Neither is a chatbot. Both plan a multi-step task, call tools to do it, hold state
between turns, and stop for explicit confirmation before anything that changes the
world.

> **This page was rewritten.** An earlier version named three Azure AI Search indexes
> and three model deployments that no code in this repository creates, reads or calls,
> and answered "how many new Azure resources" with "zero" while the deployment template
> creates six per solution. The `.drawio` view was corrected in the drift pass; this
> prose was not. The tables describe that baseline's source and recorded project
> reads, not a fresh verification of the current cloud state.

---

## The two solutions, the shared platform, and the value loop

![Executive overview](img/00-executive-overview.png)

<sub>Source: [`drawio/00-executive-overview.drawio`](drawio/00-executive-overview.drawio)
· [SVG](img/00-executive-overview.svg)</sub>

Everything in the shared band — the Foundry project, the model deployment, the Cosmos
DB account, the Application Insights component — already existed and is reused
unmodified. Everything in the two solution columns is created by this project, under
its own name prefix. **No solution modifies a shared resource to make itself work.**

---

## The isolation story, which is the interesting part

The two solutions deliberately **share** a Foundry project, a Cosmos DB account, a
model deployment and an Application Insights component. Sharing is cheaper and it is
also more honest about how most enterprises actually run: one AI platform, many
workloads on it. The engineering question is not how to avoid sharing, it is how to
make sharing safe.

Six axes do that, and each one is a name:

| Axis | Travel | Shopping |
|---|---|---|
| Agent registered in the shared project | `travel-concierge-agent` | `shopping-concierge-agent` |
| Hosting resources, created per solution | `ac-travel-api` container app, with its own environment, registry, workspace and managed identity | `ac-shopping-api` and its own set of the same five |
| Database inside the shared Cosmos account | `ac-travel` | `ac-shopping` |
| Foundry project objects | toolbox `ac-travel-tools`, four `ac-travel-*` skills, memory store `ac-travel-memory` | toolbox `ac-shopping-tools`, four `ac-shopping-*` skills, memory store `ac-shopping-memory` |
| OTEL service name in the shared component | `cloud_RoleName = travel-concierge-agent` | `cloud_RoleName = shopping-concierge-agent` |
| Span attribute on every span | `ac.solution = travel` | `ac.solution = shopping` |

The `ac-` prefix is not decoration. Another workload in the same Foundry project
already owns object names that differ from this project's by that prefix alone —
which is why nothing here filters Foundry objects by a name that merely *starts with*
"shopping", and why `scripts/check_name_collisions.py` fails a deploy that leaves the
namespace.

A misconfiguration on any of these axes is a **startup failure or an empty result**,
never a cross-solution write. That is the property being bought: the blast radius of a
wrong environment variable is the solution that holds it.

### Two things the shared platform provides that are named but not called

- **Model deployments.** The project's existing deployments are reused and none is
  created or modified. Exactly one is called from either container image — `cfg.model`
  is the only model setting in `config.py` with a consumer outside `config.py`. Two
  more are named on each memory store, `gpt-5.4` and `text-embedding-3-small`, where
  the extraction and retrieval calls are made by the platform rather than by this code.
- **Azure AI Search.** The service is shared and **not used**. `SEARCH_ENDPOINT` is
  passed into the container by the deployment template and index names are reserved,
  but there is no Search client in either package, no index is created, and no role is
  granted. Both catalogues are deterministic and ship inside the image — see
  [01](01-solution-architecture-travel.md) §3 and [02](02-solution-architecture-shopping.md) §3.

---

## The value loop

The platform is not just a place to run an agent. It is the loop that makes the
agent get better without anyone rewriting it:

**Build → Run → Observe → Evaluate → Understand → Optimize → Measure → Improve → Build**

Every stage is a Foundry surface, not a spreadsheet: the evaluation runs against
real production traces, the optimizer proposes prompt and tool-description changes
against a scored dataset, and the A/B arm asks the commercial question — is the
cheaper model good enough? Details, and the one stage that is deliberately *not*
automatic, in [08-evaluation-and-lifecycle.md](08-evaluation-and-lifecycle.md).

A second loop sits inside it and is worth naming separately, because it is the one
most agent demos skip: **human feedback annotated onto real traces**. A thumbs-down
in the UI and a reviewer's annotation land on the same trace the evaluation reads, so
a complaint about a specific answer becomes a row in the next scored run rather than
a ticket. See [07-observability.md](07-observability.md).

---

## What a stakeholder should take away

| Question | Answer |
|---|---|
| How many shared Azure resources are modified? | **None.** The Foundry project, the model deployments, the Cosmos account, the Search service and the Application Insights component are reused exactly as found. |
| What is created, then? | Per solution: six hosting resources from one Bicep template, one Cosmos database, and six objects inside the shared Foundry project — an agent, a toolbox, four skills and a memory store. All under an `ac-` name prefix. |
| How many secrets are stored? | **One**, and it is not in a file: the Application Insights connection string, held as a Container Apps secret and injected by reference. Key Vault is deliberately not used, and [06-security-identity.md](06-security-identity.md) §Secrets states the residual risk plainly. |
| Can one solution break the other? | Not by a configuration error. It can only fail itself. |
| Can the agent spend money on its own? | No. Every state-changing action is behind a server-side confirmation gate the model cannot forge, and nothing reachable through the Foundry toolbox can write state at all. |
| Is anything really booked or charged? | **No.** Booking, checkout and payment are simulated in-process, marked `"simulated": true` in the stored document, and drawn in dashed amber in every view. |

---

## What this page deliberately omits

- **Every Azure service that is not used.** No Key Vault, API Management, Service
  Bus, Event Hubs, Front Door, Functions, AKS or Static Web App appears anywhere in
  this set, because none is used. A reference architecture that shows components the
  implementation does not build is a drawing, not a design.
- **Networking topology.** Both solutions are public-endpoint, Entra-authenticated at
  the workload boundary. There is no VNet, no private endpoint and no egress control,
  and pretending otherwise would misrepresent the security posture — see
  [06-security-identity.md](06-security-identity.md).
- **End-user authentication.** There is none yet. The browser sends a client-supplied
  user id and the platform authenticates the *workload*, not the person. View 06 says
  so plainly rather than drawing a sign-in that does not exist.
- **Cost modelling.** The Cosmos DB account is serverless and the model deployment is
  pre-existing shared capacity, so marginal cost is per-request and dominated by
  tokens. No capacity planning appears here.
- **Tenant-specific identifiers.** Account, project, resource-group, registry and
  subscription names are deliberately absent from every published view. They live
  in [`../SHARED_AZURE_RESOURCES.md`](../SHARED_AZURE_RESOURCES.md).
- **The pre-existing tenants of the shared resources.** The Foundry project holds
  roughly twenty agents belonging to other workloads. They are why the naming
  discipline exists, and they are otherwise out of scope.
