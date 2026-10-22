# Deployment: two images, two hosts, and no pipeline

![Deployment](img/09-deployment.png)

Everything here runs from a laptop with `az`, `azd` and an Entra identity holding the
operator roles from [view 06](06-security-identity.md). There is no build agent, no
service connection and no pipeline definition. That is a property of a reference
implementation rather than a gap: the deploy path is readable end to end, and every step
is a command a reader can run.

> **Current deployment versus original recipe.** This page's diagram and provisioning
> recipe describe the original baseline, not a command to rerun on the shared estate.
> D136 deployed four verified D135 images as isolated hosted/API candidates in the
> existing resources. Hosted candidates are Shopping 9 / Travel 8; normal versions
> 7/6 and API revisions 23/24 were preserved. The Responses correction and new
> security/quality extension are now in four verified D139 images, not yet deployed.
> The D138 failures are retained; both D139 allocations succeeded and are consumed.
> Labelled evaluation has no usable new model result and SDK authentication remains
> unverified. Documented Foundry REST through the existing CLI is approved only for
> the already-scoped isolated candidates after labelled gates, current-state checks
> and validation pass. No implicit azd rebuild or additional sign-in is approved. See the
> [current rollout evidence](../docs/12-decision1-rollout-and-evaluation.md).
> No new infrastructure, role grants, normal-traffic promotion or candidate deletion
> is authorized by this historical recipe.

---

## What is shared, and what is created

Two solutions sit inside an estate that already exists and is load-bearing for other
workloads. Nothing in this deployment creates, resizes, reconfigures or deletes any part
of it.

| Reused — never created | Travel creates inside it | Shopping creates inside it |
|---|---|---|
| Microsoft Foundry project | `travel-concierge-agent` — one hosted agent, a new version per deploy | `shopping-concierge-agent` — one hosted agent, a new version per deploy |
| Existing model deployments | `gpt-5.4` for generation; a Decision-1 deployment for typed Decision calls when enabled | `gpt-5.4` for generation; a Decision-1 deployment for typed Decision calls when enabled |
| Azure Cosmos DB account (shared), serverless, Entra-only | database `ac-travel` | database `ac-shopping` |
| Application Insights (shared) | nothing — 0 created | nothing — 0 created |

The last row is the opposite of the four above it, and is the one an earlier revision of
this page got backwards. `infra/main.bicep` contains **no `existing` reference anywhere**.
It creates six resources, per solution, in the resource group:

- a **container registry** — the images need somewhere the Container App can pull from
  with a managed identity;
- a **Log Analytics workspace** — a Container Apps environment sends container console
  output to Log Analytics, which is a different destination from the shared Application
  Insights component that receives application telemetry. The shared component cannot
  serve this purpose, and that test is the one the template applies before provisioning
  anything;
- a **Container Apps environment** and **one Container App**;
- a **user-assigned managed identity**, and exactly one role assignment: `AcrPull`,
  scoped to the registry created above.

The registry is created, not shared. Both this page and `architectures/README.md`
previously listed it in the reused column; both are corrected.

---

## Two images, two hosts

The solution deploys as two processes that share a codebase and almost nothing else.

| | Agent | API |
|---|---|---|
| Built from | `Dockerfile.agent` | `Dockerfile` |
| Contains | `host.py`, the agent, the instruction files | the same package **plus** `web/dist` |
| Deployed to | the Foundry project, as a new agent version | a Container App |
| Serves | the Responses protocol, version `2.0.0` | the HTTP API **and the SPA**, port 8080 |
| When the model is unreachable | **refuses to start** | degrades to the offline planner |

They are two images rather than one image with a switch because of the last row. An image
that could be either would have to choose one of those two behaviours at runtime, which is
exactly the ambiguity the two are written to avoid. They are two Dockerfiles rather than
two targets in one file because `azure.yaml` selects a Dockerfile by path and a build
*target* is not among the documented fields of that block — twelve duplicated lines of
base setup is the cheaper of the two mistakes to be wrong about.

Both chains are identical in shape and neither has a CI step:

```
Dockerfile[.agent] -> azd deploy -> remote build in the registry -> new version / new revision -> running
```

The remote build matters twice. It means no local container engine is needed — the Docker
daemon on the machine this was written on is not running — and it means the image is built
next to the registry it is pushed to.

### The SPA is served by the API container

There is no separate static web host. `Dockerfile` builds the SPA with `npm ci` and a Vite
build, then does an **editable** install of the Python package so that the SPA path still
resolves: `api.py` locates `web/dist` relative to its own `__file__`, and a plain
(non-editable) install puts a second copy of the package in `site-packages` whose
`__file__` points somewhere with no `web/` beside it. Every API route works and the UI
404s — a failure that looks like a frontend bug and is not.

One image, one origin, public ingress on port 8080. That is also why the SPA needs no
cross-origin configuration and holds no credential and no Foundry endpoint.

---

## Six keys in `azure.yaml` that are silent when wrong

Silent means *the deploy reports success*. Every one of these produces a working
deployment of the wrong thing, and four of the six produce no log line anywhere saying so.

### 1. `name:` decides new-agent versus new-version

The registered agent name, and it is **not** inherited from the service key above it. It
must read `travel-concierge-agent` or `shopping-concierge-agent` in full. The data plane
upserts by name, so a name one word short of the right one silently *replaces* a different
live application and reports success.

This is the only key here whose failure damages something outside the solution, which is
why a name check runs before a deploy starts rather than as part of it.

### 2. The `env:` block in `azure.yaml` is what registers variables

Not a sidecar agent file. A variable added anywhere else deploys, reports success, and is
simply absent in the container. That is how an agent ends up emitting a laptop's build
stamp from a deployed container: the value was set somewhere that looked plausible and was
never read.

### 3. The telemetry connection string must **not** be set

A hard 400 from the versions API — it is reserved for platform use, as is every name
beginning `FOUNDRY_` or `AGENT_`. The runtime injects the project's own at start.

It is also the reason the deployed agent holds no secret material of any kind: there is
nothing in the manifest to leak. It is why this solution's own agent name is `AC_AGENT_NAME`
and not the reserved form — the latter still resolves in code for existing `.env` files,
but it could never be set from here.

### 4. A container deploy, not a code deploy

`language: docker` with a remote build. The image needs a pinned agent framework and a
pinned OpenTelemetry; a code deploy resolves requirements at push time, so the versions
that were evaluated and the versions that run are only equal by luck.

### 5. The protocol version is pinned in two places

The manifest declares `responses` at `2.0.0`; `host.py` declares `PROTOCOL_VERSION`.
`1.0.0` and `2.0.0` are not compatible, and the mismatch **does not surface at deploy
time**: the version registers cleanly and then every invocation fails. A test asserts the
two are equal, because nothing else would.

### 6. The startup command is a second copy of the image CMD

The local run path uses the manifest value while the container uses its `CMD`. Drift
between them shows up only in whichever of the two you did not test, which is normally the
one you are not looking at when it breaks.

> **Two keys that were on this list and are not in either manifest.** Earlier revisions of
> this page and of the diagram warned that a content-policy block must be re-declared on
> every deploy or the agent silently reverts to the platform default, and that a flag stops
> `azd` altering the shared project. Neither key appears in either `azure.yaml`. Both were
> removed; the protocol version and the startup command took their places, and both of
> those are documented as traps in `azure.yaml`'s own comments.

---

## Identity: one grant in the template, three in a script

| Role | Assigned by | Scope and reason |
|---|---|---|
| `AcrPull` | `infra/main.bicep` | The registry the template created — **not** the resource group. The only role assignment in the template, and the only one that can be, because it names a resource the template owns. |
| `Cognitive Services OpenAI User` | `scripts/grant_roles.sh` | The model account. Data-plane access to the deployment the concierge calls. |
| `Foundry User` | `scripts/grant_roles.sh` | The project. **Broader than this solution needs** — tracked as F8, along with its reason string, which still describes publishing objects this solution does not create. |
| `Cosmos DB Built-in Data Contributor` | `scripts/grant_roles.sh` | Not ARM RBAC — a separate assignment system, scoped to this solution's *database* rather than the account, so one solution's identity cannot read the other's containers. |

The split is deliberate. Data-plane roles on shared resources are not granted from a
template anyone can run; that would be a privilege escalation with a deployment's name on
it. The template outputs the principal id and a script assigns the rest, one scope at a
time, so what was granted is visible in a shell history.

The runtime identity is **user-assigned**, one per solution, so a grant names a workload
rather than a resource.

**Two resources are deliberately not granted.** The telemetry component, because ingestion
uses a connection string the platform injects rather than a role; and the search service,
because no such client is ever constructed. Least privilege here is not a claim — it is
the absence of two lines in a script that was easy to write.

---

## Order of operations

| # | Step | Before | If skipped |
|---|---|---|---|
| 0 | RBAC — ARM roles, then the Cosmos data role | everything | ARM propagation lags about a minute; data-plane roles on the model account lag longer. A deploy run inside that window fails in a way that looks like a bad name. |
| 1 | Cosmos database, containers, TTL | step 3 | The first tool call fails at runtime, inside a user's turn. Nothing earlier in the deploy notices. |
| 2 | `azd provision` | step 3 | Creates the registry, workspace, environment, identity and app. Outputs the principal id that step 0 needed — which is why step 0 runs **again**, not instead. |
| 3 | `azd deploy` — the agent | step 4 | Registers a new version. If the manifest name is wrong this is the step that overwrites someone else's agent, and it reports success either way. |
| 4 | `azd deploy` — the API and the SPA | step 5 | One image, one revision, one public origin. If step 3 has not run, the UI loads and every turn fails. |
| 5 | Smoke test, then the isolation test | trusting any of it | The isolation test is the one that matters: prove travel traffic never appears under the shopping filters, and the reverse. A shared telemetry component makes that a property to be **tested**, not assumed. |

Steps 0 and 2 are circular on purpose: the identity does not exist until the template has
run, and the template's output is the principal that the grants need.

### Two idempotency traps in step 0

**The Cosmos role assignment duplicates instead of failing.** Creating one without an
explicit assignment id mints a fresh identifier on every call, so a re-run does not error
— it *adds* another identical assignment. The tenth run leaves ten. Nothing surfaces this
except reading the list.

**Role names in this tenant differ from the documentation.** The documented name for
project access does not resolve here; the role that does is named differently. A grant
script must try the real name and must **report** an unknown role rather than counting it
as done, or a deploy proceeds with an identity that cannot reach the project.

---

## Rollback is version selection

There is no blue/green and no traffic split anywhere in this deployment.

| What | How |
|---|---|
| Agent | Repoint to the previous version. The image is still in the registry and the previous version was never mutated — a new version is the unit of change, and nothing is modified in place. |
| API and SPA | Reactivate the previous Container Apps revision. One revision is active at a time, so there is no traffic split to unwind. |
| Cosmos | **No rollback.** Schema changes must be additive. The only row here where getting it wrong costs more than a redeploy. |

---

## Declared in the deploy manifest, read by nothing — F20, now closed

The agent `env:` block **used to set** five variables on the deployed container that no
code read: the toolbox name, the search endpoint, the offers index, the judge deployment
and the embedding deployment. It also set the telemetry role name equal to the *agent*
name, which F18 had corrected to the `-api` form in `config.py` and in the bicep
template, leaving the two files disagreeing.

That was **F19** one layer down, and
worse there. A dead setting in `config.py` is inert and sits where a test can walk it.
These were set at the **deploy boundary**, where a wrong value produces no error, no log
line and no change in behaviour — so the failure mode was an operator setting one of them
correctly, deploying, and concluding that something was configured.

It was also a *cause*. Setting a variable is a stronger claim than declaring one, and an
earlier revision of this view drew a search service with three indexes, a toolbox per
solution, a skills-upload step and a toolbox-publish step. Every one of those had a line
in a shipping manifest behind it. The view was not careless; it read the deployment
descriptor and believed it.

**How it was closed, and the one variable that came back.** Four of the five were
deleted outright, and both `azure.yaml` files carry a headed paragraph naming them and
saying why. The fifth, `TOOLBOX_NAME`, is in the manifest again — beside
`AC_TOOLBOX_ENABLED`, `AC_MEMORY_STORE_NAME` and `AC_MEMORY_ENABLED` — because a toolbox
and a memory store now exist and the agent reads all four at start-up. The heading above
that block says so in as many words, so the next reader does not re-derive the original
deletion from the name.

The guard that makes this safe is a **two-hop test** in each suite: every key in the
manifest must reach a field in `config.py`, and that field must reach a consumer in
`src/`. A variable that is set but unread fails it. That is the difference between the
old `TOOLBOX_NAME` and the new one, and it is a difference a diagram cannot show — which
is why the test exists and why this section stays on the page rather than being deleted
along with the finding.

---

## What this shows, and what it deliberately omits

Drawn in the previous revision of this view and removed, because no file supports it.
Named in English on purpose: a reader who copies an identifier out of an architecture
diagram will spend an afternoon looking for it.

- **A static web hosting tier per solution**, its routing config file, its deploy step and
  its rollback row. The API image serves the SPA; there is no such resource in the
  template and no such service in the manifest.
- **A system-assigned identity**, and a project role that is never assigned. The identity
  is user-assigned and there are four grants, listed above.
- **Two manifest keys that are not in either manifest** — a content-policy block, and a
  flag said to stop `azd` altering the shared project.
- **An automated skills-upload step and toolbox-publish step.** The skills and the
  toolboxes are real now — four `SKILL.md` bodies and a `toolbox.yaml` per solution, all
  of them in the repository and all of them published to the shared project. What does
  not exist is the *step*: there is no `hooks:` block in either `azure.yaml`, so nothing
  in a deploy creates them, re-creates them or checks that they are there. They are made
  by hand beforehand, and the view now has a panel saying exactly that rather than a
  pipeline stage implying otherwise.
- **A search service, three indexes, and two named evaluation objects.** Retrieval is a
  JSON file; evaluation is `evaluations/harness.py`, run locally. See
  [view 05](05-data-and-memory.md) and [view 08](08-evaluation-and-lifecycle.md).
- **A claim that five model deployments are consumed.** One is called.

**Sources:** `azure.yaml` and `infra/main.bicep` in both solutions, `Dockerfile`,
`Dockerfile.agent`, `src/{package}/host.py`, `src/{package}/config.py`,
`scripts/grant_roles.sh`, and the console scripts in `pyproject.toml`.
