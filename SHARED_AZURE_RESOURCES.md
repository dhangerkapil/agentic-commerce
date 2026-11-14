# Shared Azure resources, and the names this project is allowed to use

This is the contract every other file here depends on. It has two halves: which Azure
resources are **reused** rather than created, and which names each solution **creates**
for itself.

The portability rules below remain the distribution contract. Private,
customer-specific Decision-1 rollout records and diagrams identify authorized
existing targets; they are not public-publication approval or permission to
embed tenant configuration in runtime defaults. The new security/quality
extension does not provision a model, Content Safety resource, policy binding,
monitor or grant. See the [current scoped rollout gates](docs/12-decision1-rollout-and-evaluation.md).

> **No tenant identifiers in this repository.** Every concrete resource name, endpoint
> and subscription id lives in `.env` files that are gitignored. This document and every
> diagram refer to shared infrastructure by role — *the Foundry project*, *the Cosmos
> account* — never by the name a particular subscription happens to give it. The names
> that **do** appear here are the ones this project creates, because those are
> deliverables of this repository rather than facts about somebody's tenant.
> `test_no_tenant_resource_name_appears_in_anything_that_ships` (in each solution's
> `tests/test_no_contamination.py`) fails the build if a tenant identifier reappears.

Read this before adding any Azure resource.

---

## 1. Why this file is the first thing in the repo

These two solutions are designed to deploy into a Foundry project that **already has
other workloads in it** — the reference deployment shares one with roughly twenty
unrelated agents, five toolboxes, eight skills and eleven Search indexes belonging to
several teams.

That is not an unusual situation, and it is dangerous for one specific reason: nearly
every Foundry provisioning call is an **upsert keyed on a name**.

| Call | What a name collision does |
|---|---|
| `agents.create_version` | publishes a new version of *someone else's* agent |
| `toolboxes.publish` | sets a new default version on a toolbox another agent resolves at cold start |
| `skills.create(..., default=True)` | changes the instruction text a live agent loads |
| `datasets.create` / evaluator upsert | new version of another workload's evaluation object |
| `az cosmosdb sql container create` | PUT into an existing database |
| Search `indexes` PUT | replaces a schema |

None of these return an error. They return `200 OK` and a version number. That is the
failure mode this file exists to prevent: **a successful deployment that silently
repointed something you do not own.**

---

## 2. Reused — do not create, do not modify

Addresses come from environment variables, never from literals in code. The table is
the complete set of shared infrastructure both solutions touch.

| Role | Environment variable | Used by | Notes |
|---|---|---|---|
| Subscription | `AZURE_SUBSCRIPTION_ID` | both | |
| Resource group | `AZURE_RESOURCE_GROUP` | both | shared with other workloads, see §1 |
| Region | `AZURE_LOCATION` | both | |
| Foundry project | `FOUNDRY_PROJECT_ENDPOINT` | both | hosts the agents, toolboxes, evaluations |
| Azure OpenAI surface | `AZURE_OPENAI_ENDPOINT` | both | **account** path, not the project path — the SDK appends `/openai/deployments/…` and the project route 404s for chat completions |
| Existing Decision-1 target | `AC_DECISION_ENDPOINT`, `AC_DECISION_DEPLOYMENT` | both | Separate per-application deployment selection; the numerical client uses the account origin and Cognitive Services token scope, not the payments example's audience. Callers need **Cognitive Services User** on the Foundry resource; `scripts/grant_roles.sh` assigns it only when `AC_DECISION_ENABLED` is on |
| Application Insights | `APPLICATIONINSIGHTS_CONNECTION_STRING` | both | **shared** → see §4 telemetry isolation |
| Cosmos DB account | `COSMOS_ENDPOINT` | both | serverless, local auth disabled, Entra-only. Set `COSMOS_RESOURCE_GROUP` when the account lives outside `AZURE_RESOURCE_GROUP`; only the Cosmos scopes move |
| Azure AI Search | `SEARCH_ENDPOINT` | both | already carries other workloads' indexes. **Index names are reserved, not queried** — see §4 |
| Container Registry | `AZURE_CONTAINER_REGISTRY_LOGIN_SERVER` | both | remote build target for the agent images |

Verify what actually exists before deploying:

```bash
az account show --query "{sub:name,id:id}" -o json
az cosmosdb sql database list -g "$AZURE_RESOURCE_GROUP" -a "$COSMOS_ACCOUNT" --query "[].name" -o tsv
az cognitiveservices account deployment list -g "$AZURE_RESOURCE_GROUP" -n "$AZURE_AI_ACCOUNT_NAME" -o table
```

### Model deployments reused as-is

Both solutions **create no model deployment**. They bind to deployments that already
exist, by environment variable:

| Role | Variable | Reference value | Why |
|---|---|---|---|
| Agent (both) | `AC_MODEL_DEPLOYMENT` | `gpt-5.4` | high TPM headroom and nearly idle in the reference project |
| Judge / evaluators | `AC_JUDGE_DEPLOYMENT` | `gpt-4.1-mini` | Foundry's built-in evaluators are prompty templates calling `chat/completions` with `max_tokens`; newer reasoning deployments reject that parameter (400, wants `max_completion_tokens`) and Anthropic deployments return 404 `api_not_supported`. A 4.1-class deployment serves both. |
| A/B challenger | `AC_CHALLENGER_DEPLOYMENT` | `gpt-5.4-mini` | the "is cheaper good enough?" arm of the optimization loop |
| Embeddings | `AC_EMBEDDING_DEPLOYMENT` | `text-embedding-3-large` | matches the vector dimensions of the indexes already on the shared Search service |

> **Anthropic deployments are deliberately avoided.** Capacity *N* on an Anthropic
> deployment means *N* requests **and** *N*,000 tokens per minute — not the same
> arithmetic as an Azure OpenAI deployment. In the reference project both Claude
> deployments sit at the regional ceiling (40K and 20K TPM), a capacity increase
> returns `InsufficientQuota` with available capacity 0, and an existing workload
> already depends on that headroom. Two more workloads on it would throttle a running
> application. Nothing about the architecture requires a specific model family; set
> `AC_MODEL_DEPLOYMENT` to whatever your project has room for.

---

## 3. Three namespaces, not one

A shared project usually already contains something called "shopping". That is exactly
how a collision happens, so this project takes a namespace nobody else is using:

| Owner | Namespace | Status |
|---|---|---|
| Pre-existing workloads in the shared project | whatever they were named | live — **never write to these** |
| **This project** | `ac-*`, plus the two agent names below | new |

Two checks, and they answer different questions. Both are needed:

```bash
python scripts/check_name_collisions.py      # offline: is every name we resolve ours?
```

`check_name_collisions.py` **never contacts Azure.** It has no credential and no HTTP
client. It resolves the configuration exactly as the application will — environment,
defaults, `azure.yaml` — and fails if any resolved name falls outside this solution's
namespace, or is the sibling's, or is a reserved platform variable. It is the check that
catches the realistic accident, which is a stale or copied value in an `.env`, and it is
safe to put in front of every deploy precisely *because* it is offline and takes a second.

What it cannot tell you is whether a name inside our own namespace is already taken by
somebody else in the target project. Nothing in this repository can, without reading the
live project. That is the second check, and it is manual:

```bash
az cosmosdb sql database list -g "$AZURE_RESOURCE_GROUP" -a "$COSMOS_ACCOUNT" \
  --query "[?name=='ac-travel' || name=='ac-shopping'].name" -o tsv    # expect empty
```

That covers everything this project actually writes outside of `azd`. There is no
equivalent listing for Foundry agents, toolboxes and skills — `az` has no command group
for them — so check those in the portal or through the project SDK before the first
deploy. The `ac-` prefix exists to make that scan short, not to make it unnecessary.

> No Search command appears here because **no Search index is ever created.** The index
> names in §4 are reserved — held inside our namespace so nothing else claims them and
> so the offline checker can see them — and no code path queries the service. There is
> nothing on Search to collide with. See `docs/09-deployment.md`.

---

## 4. Names this project creates

`ac-` = *agentic commerce*. It marks one family and keeps both solutions clear of
whatever else lives in the project.

| Thing | Travel | Shopping | Isolated from each other? |
|---|---|---|---|
| Foundry agent | `travel-concierge-agent` | `shopping-concierge-agent` | yes |
| Toolbox | `ac-travel-tools` | `ac-shopping-tools` | yes |
| Cosmos database | `ac-travel` | `ac-shopping` | yes — separate databases, not separate containers |
| Search indexes *(reserved, never created)* | `ac-travel-offers-idx` | `ac-shopping-catalog-idx`, `ac-shopping-reviews-idx` | yes |
| `OTEL_SERVICE_NAME` | `travel-concierge-agent` | `shopping-concierge-agent` | yes |
| Evaluation dataset | `ac-travel-core` | `ac-shopping-core` | yes |
| Evaluation rubric | `ac-travel-quality` | `ac-shopping-quality` | yes |
| Container App | `ac-travel-api` | `ac-shopping-api` | yes |
| Static Web App | `ac-travel-web` | `ac-shopping-web` | yes |

### Containers, and what is created when

Each database holds the same eight containers, all partitioned on `/userId`. They are not
in the table above because they are not a namespace axis — the **database** is. They are
declared once, in `src/<package>/store.py::CONTAINERS`, which is read both by the
in-memory backend and by `scripts/provision_cosmos.sh`, so the list cannot drift.

| Container | Holds | TTL |
|---|---|---|
| `itineraries` / `carts` | the artefact being built | per-item |
| `bookings` / `orders` | the sandbox transaction | per-item |
| `profiles` | remembered preferences, id == userId | per-item |
| `sessions` | per-session offer cache — **not a transcript** | per-item |
| `confirmations` | single-use consent tokens | per-item |
| `annotations` | human judgements on a turn | **disabled, deliberately** |
| `payments` | the payment ledger: every provider step, written before it is sent | **disabled, deliberately** |
| `events` | the KPI drawer's shared copy of the event log (`eventstore.py`). Its partition value is a day, `kpi-events:<solution>:<date>`, never a shopper, and only the aggregate `/api/kpi` reads it | per-item, 30 days |

`annotations` and `payments` are the record types that re-running something cannot
reproduce, so TTL is left off entirely: a stray `ttl` field on a human judgement or a
payment step is then inert rather than destructive. Everything else enables per-item TTL
(`--ttl -1`), without which the `ttl` this code writes is silently ignored and consent
tokens never expire.

Separately, `infra/main.bicep` creates six resource types per solution — a container
registry, a Log Analytics workspace, a user-assigned managed identity, one `AcrPull`
role assignment scoped to that registry, a Container Apps environment, and the Container
App itself. All six are new; none is shared. `docs/09-deployment.md` gives the reasoning,
and a test parses the Bicep and fails if a shared resource type ever appears in it. The
Log Analytics workspace is the one that looks redundant next to the shared Application
Insights component and is not: container **console output** and application **telemetry**
are different destinations.

**Separate Cosmos databases rather than shared-database-separate-containers.** The
database name is the one parameterised axis (`COSMOS_DATABASE`); container names are
fixed by the map above. One variable per solution means a misconfiguration is a
connection failure at startup instead of a cross-tenant write at runtime. A serverless
account bills per request, so a second database costs nothing at rest.

It does cost one more role assignment. The Cosmos data-plane grant is scoped to
`/dbs/<database>`, **not** to the account, so each solution's identity is granted
separately and neither can read the other's documents — nor the root application's,
which lives in the same account. `scripts/grant_roles.sh` makes that grant; it is a
Cosmos-specific assignment system, not ARM RBAC, and `az role assignment` can neither
see nor create it.

**Telemetry isolation on a shared Application Insights.** Both solutions emit to the
same component, alongside every other workload in the project. Three dimensions keep
them separable, all three are set in `telemetry.configure()`, and this is how far the
tests actually go:

```kusto
| where cloud_RoleName == 'travel-concierge-agent'   // 1. OTEL_SERVICE_NAME — per solution
| where customDimensions['ac.solution'] == 'travel'  // 2. explicit span attribute
| where application_Version startswith 'ac-travel@'  // 3. build stamp
```

| # | Asserted by | How far it goes |
|---|---|---|
| 2 | `test_solution_identity_lands_on_spans_this_code_did_not_create` | directly — the attribute is read back off an exported span the instrumentor produced, not one this code built |
| 1 | `test_every_name_this_solution_claims_is_inside_its_own_namespace`, `test_the_two_solutions_claim_no_name_in_common` | the **name** is in-namespace and differs from the sibling's. That the exporter then reports it as `cloud_RoleName` is not separately asserted |
| 3 | — | `application_version` is derived and appears in the config snapshot; no test pins the `ac-travel@` prefix |

So two of the three are guarded and one is not, which is worth knowing before trusting a
query built on dimension 3 alone.

Scoping on `cloud_RoleName` alone is **not** sufficient, and that is a measured
statement rather than a cautious one: a Foundry-hosted *prompt* agent runs inside
Foundry's own process and reports `cloud_RoleName == 'responsesapi'` — a value you do
not choose and that every prompt agent in the project shares. Anything scoped only by
role name is structurally blind to those. Dimension 2 is the one that always holds,
because this code sets it on every span it creates — and it is also the only one with a
test behind it, which is not a coincidence.

---

## 5. Rules

1. **Never** reuse a name that already exists in the target project. `check_name_collisions.py` is the offline half of that gate; §3 gives the half it cannot do.
2. New Azure *resources* only when §2 cannot serve the requirement. Record the reason here.
3. No runtime dependency on any other application in the repository. Patterns may be reused; identifiers and imports may not. Asserted by `tests/test_no_contamination.py` — `test_the_project_never_imports_the_root_application` and `test_this_solution_never_imports_the_sibling`.
4. `DefaultAzureCredential` everywhere. No keys in any `.env`, committed or otherwise — the Cosmos account runs with local auth disabled, so no key exists to leak.
5. Adding a name means adding it to `config._OWNED_DEFAULTS` *and* a row to §4. The namespace tests in `tests/test_no_contamination.py` read that map, so a name added only to §4 is a name nothing checks.
6. No tenant identifier in any tracked file. Real values live in gitignored `.env`; `.env.example` carries the shape.

> **Key Vault.** Named in the brief as a resource to prefer, and deliberately not used.
> In the reference subscription every vault is forced to `publicNetworkAccess=Disabled`
> by an organisational policy — ARM accepts a PUT setting it to `Enabled` and returns
> `Disabled` — and a Foundry-hosted agent has no VNet from which to reach a private
> endpoint. The design goal (no secret in a config file) is met more strongly by having
> no secret at all: Entra-only data plane, managed identity, and opaque single-use
> random ids instead of signed tokens. If your subscription permits a reachable vault,
> `docs/08-security.md` records the two lines that would change.
>
> **Key Vault, for the payment rail (2026-10-23, PoC).** The Visa rail needs real
> secrets — the organization's Visa credentials, the Cybersource sandbox credentials — and
> a signing key whose private half must never leave a key store, so "no secret at all" no
> longer holds for it (rule 2's reason). One vault per customer organization, not per
> solution, is our engineering choice, not a Visa rule: both solutions serve the same
> organization with the same signer and the same credentials, so a second vault would copy
> the secrets without isolating anything. Visa has not stated a vault or registration-count
> requirement. Created
> by `scripts/provision_payment_vault.sh` (dry run by default) in the shared commerce
> resource group, RBAC mode, Entra-only. The PoC subscription kept
> `publicNetworkAccess=Enabled` (read back after creation), which the non-VNet Container
> Apps need; the script stops if a policy forces it off. Since 2026-11-06 a governance
> policy holds the vault and the Cosmos account at `Disabled`, and both are reached through
> a network security perimeter that admits this subscription's identities instead
> ([docs/09](docs/09-deployment.md#store-access-through-a-network-security-perimeter-2026-11-06)). Each solution's API identity holds
> Key Vault Secrets User and Crypto User on it and nothing else; the hosted agents hold
> nothing, and they have no payment settings, so they stay on the simulated rail. Names reach the
> containers through azd variables (`AC_PAYMENT_KEY_VAULT_URL`, `AC_VISA_ORG_ID`,
> `AC_VISA_SIGNER_KEY_NAME`). Only the signing key is non-exportable: it signs inside the
> vault and its private half never leaves it. Every other secret value is read by the API's
> own identity into the trusted backend's memory for the call that needs it, and is never
> written to a log, the ledger, the model or the browser. Since 2026-11-11 the vault also
> holds the two sandbox values the Visa ICC rail uses: `icc-sandbox-test-card`, one of Visa
> Acceptance's published test cards for network-token provisioning, and
> `icc-sandbox-assurance`, Visa's sandbox passkey value. Neither is
> a customer's; both were written through the management plane, since the data plane is
> reachable only through the perimeter
> ([docs/09](docs/09-deployment.md#payment-rail-visa-icc-sandbox-2026-11-11)).
