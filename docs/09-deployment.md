# Deployment

Two applications, independently deployable, onto one estate that already exists and
belongs to other people as much as to this project.

![Deployment](../architectures/img/09-deployment.png)

---

## Status: what has and has not been executed

This section is first because everything after it reads differently depending on it.

A second PoC estate was deployed end to end on 2026-10-21; what it changed is in
[A second estate](#a-second-estate-2026-10-21).

| | State | Evidence |
|---|---|---|
| `azure.yaml` × 2 | Written against the published schema | `scripts/check_name_collisions.py` exits 0 for both |
| `infra/main.bicep` × 2 | **Compiles clean** | `az bicep build`, exit 0, no template warnings, Bicep CLI 0.44.1 |
| Deployment config agreement | **51 tests per solution, all passing** | `tests/test_deployment_config.py` |
| Platform-object agreement | **21 tests per solution, all passing** | `tests/test_skills.py` |
| `scripts/grant_roles.sh` × 2 | Written; **dry run only** | 11 tests per solution, driven against a stub `az` |
| `scripts/provision_cosmos.sh` × 2 | Written; **dry run only** | 8 tests per solution, same stub |
| 8 × `azd ai skill create` | **Executed — the skills exist** | four `ac-travel-*` and four `ac-shopping-*`, version 1 |
| 2 × toolbox `create` → `deploy` → `publish` | **Executed — version 2 is default** | `ac-travel-tools`, `ac-shopping-tools` |
| 2 × memory store create | **Executed — the stores exist** | `scripts/provision_memory.py`, ids recorded in the azd env |
| One live turn per agent | **Executed** | `scripts/_probe_platform_surface.py`: toolbox connected, a skill loaded, memory written |
| Container image build | **Executed — remotely** | built in each solution's own registry; no local container engine involved |
| `azd provision` | **Executed** | five resources per solution — registry, workspace, environment, app, identity — each into a new dedicated resource group; `--preview` first, every time |
| `azd deploy` — the API | **Executed — serving** | `/api/health` returns 200 on both, reporting `backend: cosmos`, `reachable: true` |
| `provision_cosmos.sh --apply` | **Executed** | `ac-travel` and `ac-shopping`, six containers each, read back with `az cosmosdb sql container list` |
| `grant_roles.sh --apply` | **Executed — twice per solution** | three grants per identity × two identities = six, each read back with `az role assignment list` |
| `AcrPull` on each new registry | **Executed by the template** | three assignees — the workload identity, the Foundry account, the Foundry project |

**What has been written to Azure, and nothing else:** eight skills, two toolboxes and
two memory stores, all inside the `ac-` namespace, all created by this project and
owned by it. Plus two live agent turns, which spent model tokens on a deployment that
already existed. Nothing that existed before this project was modified, and nothing
outside that namespace was touched.

**What has not:** no image has been built, no compute provisioned, no Cosmos database
created, no role assigned. The two scripts below have only ever run as dry runs.

So the compute half of this document is still unproven. A configuration that compiles
and passes its checks is a configuration that has not yet been wrong in the ways those
checks cover — worth having, not the same as a working deployment. The *platform* half
is a different claim: those objects were connected to over MCP and used in a real turn,
which is the only way several of their failure modes are visible at all — see
[the RAI policy that passed every check the CLI offers](#the-rai-policy-that-created-cleanly-and-served-nothing).

One consequence worth stating plainly, because it is the first thing a first
deployment would hit: **the Cosmos databases do not exist yet.** A read-only
`az cosmosdb sql database list` against the account returns exactly one database, and
it belongs to the unrelated application in the repository root. `ac-travel` and
`ac-shopping` are created by `provision_cosmos.sh --apply`, which has not been run.
That is also why an offline run logs `product_cache_persist_failed` and degrades
rather than failing: the namespace guard is doing its job and there is nothing behind
it yet.

The local Docker daemon is not running (`docker` CLI 29.8.0 present; engine pipe not
answering). That is the direct reason no image exists. It is *not* a blocker for a real
deployment, because both services set `remoteBuild: true` and the image is built in the
container registry — see below.

---

## The shape of it

Each solution deploys two things:

| Service | Host | What it is |
|---|---|---|
| `<solution>-agent` | `azure.ai.agent` | the Responses-protocol agent, registered as a new immutable version in the existing Foundry project |
| `ac-<solution>-api` | `containerapp` | the backend-for-frontend and the SPA it serves |

and connects to a third that it does **not** deploy:

| Service | Host | What it is |
|---|---|---|
| `ai-project` | `azure.ai.project` | the Foundry project, referenced by `endpoint` |

```yaml
ai-project:
  host: azure.ai.project
  endpoint: ${FOUNDRY_PROJECT_ENDPOINT}
```

Setting `endpoint` connects to an existing project instead of provisioning one.
Omitting a `deployments` block leaves the model deployments unmanaged by azd. Both are
deliberate: declaring the models here would hand azd authority to change SKUs and
capacity on deployments that other workloads are using.

The two host kinds apply at different times. `azure.ai.project` and
`azure.ai.connection` are handled during `azd provision`; `azure.ai.agent` during
`azd deploy`. So the agent is not in the Bicep at all, and looking for it there is a
reasonable mistake to make once.

---

## What the infrastructure creates — and the rule it follows

The estate is shared. The template may create **only what nobody else has**.

Both `infra/main.bicep` files declare exactly six resource types:

```
Microsoft.OperationalInsights/workspaces        container console logs
Microsoft.ContainerRegistry/registries          somewhere for the API image
Microsoft.ManagedIdentity/userAssignedIdentities  one identity per solution
Microsoft.Authorization/roleAssignments         one: AcrPull, scoped to that registry
Microsoft.App/managedEnvironments               the Container Apps environment
Microsoft.App/containerApps                     the API
```

Nothing else. No Foundry account, no project, no model deployment, no Cosmos account,
no AI Search service, no Application Insights component, no Key Vault. A template that
declared any of those would either fail on first provision or — much worse — succeed
and reconfigure a resource another team depends on.

This is not left to reviewer discipline. `test_the_infrastructure_creates_nothing_
that_is_shared` parses the `resource` declarations out of the Bicep and intersects them
with a forbidden set. It fails if the intersection is non-empty.

> The Log Analytics workspace is the one creation that needs defending, since the
> estate already has an Application Insights component. They are different
> destinations: a Container Apps environment sends **container console output** to Log
> Analytics, while **application telemetry** goes to the shared component. The shared
> component cannot serve the first purpose, which is the test applied before creating
> anything.

### Data-plane access is deliberately not granted here

The template makes exactly one role assignment: `AcrPull`, scoped to the registry it
just created — not to the resource group, because a group-scoped grant would reach
every registry in a shared estate.

Access to Cosmos and Foundry is **not** granted by the template. Those are data-plane
roles on resources in a shared group, and granting them from a template that anyone can
run would be a privilege escalation with a deployment's name on it. The identity's
principal id is an output; the grants are made explicitly, one scope at a time, by
`scripts/grant_roles.sh`, so that what was granted is visible in a shell history.

The script grants three things and no more:

| Role | Scope | Why |
|---|---|---|
| Cognitive Services OpenAI User | the **account** | chat completions and embeddings |
| Foundry User *(or Azure AI User)* | the **project** | agents, toolboxes, skills |
| Cosmos DB Built-in Data Contributor | this solution's **database** | read and write its own documents |

Three details there are each worth a sentence, because none is visible in an error
message when it is wrong:

- **Inference is granted on the account, not the project.** A project-scoped grant
  leaves every chat completion returning 401 while the portal shows the deployments
  perfectly well — which reads as a broken deployment rather than a scope one segment
  too long.
- **The Cosmos grant is not ARM RBAC.** Control-plane `Contributor` confers exactly zero
  ability to read a document. It is a separate assignment system, reached through
  `az cosmosdb sql role assignment`, and `az role assignment list` can neither see nor
  create one. It is scoped to `/dbs/<database>` rather than the account, because the
  account also holds the sibling solution's data.
- **The Foundry role has two names.** `Foundry User` in some tenants, `Azure AI User` in
  others. Both are tried, and failing to find either is reported rather than swallowed.

### Nothing is granted on AI Search, deliberately

This one is worth stating because the omission looks like an oversight. Both solutions
reserve Search index names and the deployment passes `SEARCH_ENDPOINT` into the
container — so a reader reasonably expects a `Search Index Data Reader` grant, and the
first draft of the script made it.

No code path queries Search. The catalogue and the inventory are in-process;
`search_enabled` is computed and read by nothing. It *used* to be reported in the health
payload alongside an index name and a judge model, which is how a reader could confirm a
capability that does not exist by querying the system itself; all three were removed from
`Settings.redacted()`. See F22.
The index names are *reserved* — claimed inside each solution's namespace so nothing
else takes them and so the collision checker can see them — which is not the same as
used.

Granting the role anyway would be unused access on a service that already carries other
workloads' indexes. That is how least privilege erodes in practice: not by anyone
deciding to widen access, but by matching a configuration value to the role whose name
it resembles. `test_nothing_is_granted_on_search_because_nothing_queries_search` fails
the day a module starts reading the endpoint, which is the right moment to revisit it.

---

## Names: the failure that reports success

`create_version` in the Foundry data plane **upserts by agent name**. Deploying an
agent whose name someone has typed carelessly does not fail, does not prompt, and does
not leave a version history naming the culprit. It replaces another team's deployed
agent and reports success.

So a name check runs *before* a deploy, not as part of one:

```bash
python scripts/check_name_collisions.py        # exit 1 on any problem
python scripts/check_name_collisions.py --list # print what was checked, exit 0
```

It runs offline in about a second and never touches Azure, which is exactly why it is
safe to put in front of every deploy. It checks:

- the agent `name` is inside this solution's namespace (`ac-travel` / `travel-concierge`,
  or `ac-shopping` / `shopping-concierge`)
- `COSMOS_DATABASE`, `TOOLBOX_NAME`, `OTEL_SERVICE_NAME` and every `SEARCH_*_INDEX` are
  in that namespace
- **the sibling solution's name appears in no env value** — the two trees are
  near-identical and one was ported from the other, so this is the contamination this
  repository is most likely to produce
- no reserved variable is declared (below)
- the declared `responses` protocol version equals `PROTOCOL_VERSION` in `host.py`
- `startupCommand` is a real console script in `pyproject.toml`
- `startupCommand` equals the Dockerfile's `CMD`

It deliberately does **not** scan prose. A description mentioning another product is not
a collision, and flagging it would train people to ignore the script.

Each of those checks has a paired negative test that breaks the configuration in
precisely the way the check exists to catch, and asserts the checker **names the right
problem** — not merely that it returned something. A gate that cannot fail is worse
than no gate: it produces a green line in a log, it gets trusted, and it is never
looked at again.

---

## Reserved variables, and a latent break this found

The platform injects `APPLICATIONINSIGHTS_CONNECTION_STRING` and owns the `FOUNDRY_`
and `AGENT_` prefixes wholesale. A hosted agent must not declare any of them in its
`env` block.

This project's own agent name was `FOUNDRY_AGENT_NAME` — inside the reserved namespace.
It worked locally and in every test, and it could **never have been set from
`azure.yaml`**. The one setting that decides whose agent gets overwritten was the one
setting a hosted deployment could not express.

The fix is backwards-compatible. `AC_AGENT_NAME` is the variable to set;
`FOUNDRY_AGENT_NAME` still resolves, so an existing `.env` keeps working. Both remain
claimed as owned names, so the contamination scan still reports a foreign value in
either spelling.

```python
agent_name: str = field(
    default_factory=lambda: os.environ.get("AC_AGENT_NAME")
    or os.environ["FOUNDRY_AGENT_NAME"]
)
```

Worth being plain about how this was found: not by a test failing, but by reading the
platform reference while writing the deployment. It would have surfaced on the first
`azd deploy` as a validation error naming a variable but not a file — which sends
people searching `.env` for a line that is in `azure.yaml`.

---

## Two Dockerfiles, not one with two targets

| File | Builds | Runs |
|---|---|---|
| `Dockerfile` | node stage → `npm ci && npm run build` → SPA into `web/dist`, then Python | `<solution>-api` on 8080 |
| `Dockerfile.agent` | Python only | `<solution>-host` on 8088 |

The agent speaks a protocol to the platform; there is no browser on the far end. A
React bundle in that image would be pull latency and attack surface with no user.

One file with `--target` would have read better. It was not done because `target` is
**not among the documented fields** of `azure.yaml`'s `docker` block — which lists
`path`, `context`, `remoteBuild`, `registry`, `image`, `tag` and `imagePassthrough`.
Twelve duplicated lines of base setup is the cheaper of the two mistakes to be wrong
about, and betting a deploy on an undocumented field is the other one.

Three things are pinned by test because they fail quietly:

- **The API image installs editable** (`pip install -e .`). `api.py` resolves the SPA
  relative to its own `__file__`; a non-editable install puts a second copy of the
  package in `site-packages` with no `web/` beside it, and the UI 404s while every API
  route works — a failure that looks like a frontend bug and is not.
- **The agent image builds no web bundle**, asserted against the Dockerfile's
  *instructions* with comment lines stripped. The first version of that test failed on
  the comment explaining why there is no node stage.
- **`startupCommand` equals the Dockerfile `CMD`.** `azd ai agent run` uses the first
  locally and the container uses the second, so a drift appears only in whichever of
  the two you did not test.

### `remoteBuild: true`

Both services build in the container registry rather than locally:

```yaml
docker:
  path: ./Dockerfile.agent
  remoteBuild: true
```

Here this is not a convenience. It is the difference between this configuration being
deployable from a machine with no running container engine and not — which is the
machine it was written on.

---

## Secrets

`.dockerignore` excludes `.env` and `.env.*` and re-includes `.env.example`. Everything
a layer copies is in the image history even if a later layer deletes it, so keeping the
file out of the build context is the only version of this that works.

The Application Insights connection string embeds an ingestion key and is the only
secret material in the system. It reaches the Container App as a **secret reference**,
never a literal:

```bicep
@secure()
param appInsightsConnectionString string
...
{ name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', secretRef: 'appinsights-connection-string' }
```

so it is absent from the revision's plain configuration. Both the `@secure()` and the
`secretRef` are asserted by test. Everything else is reached with a managed identity
and no keys appear in any deployment file.

Registry admin credentials are disabled (`adminUserEnabled: false`). The Container App
pulls with the user-assigned identity; admin credentials would be a second, weaker way
in that nothing uses and nobody would notice being stolen.

---

## Who the caller is

Every cart, order, itinerary, booking, conversation thread and stored preference is
partitioned on a user id. Where that id comes from is a deployment decision, and it is
the one decision the API refuses to make on your behalf: `infra/main.bicep` sets
`AC_ENV=hosted`, and on anything but `AC_ENV=local` the app **will not start** until the
configuration says what its authentication posture is.

Three postures, selected with the `authMode` parameter:

| `authMode` | Who the id comes from | What it needs |
|---|---|---|
| `demo` | the `x-client-user-id` header the bundled UI sends | nothing |
| `platform` | `x-ms-client-principal-id`, injected by Container Apps authentication | `authClientId` |
| `bearer` | a token this process validates itself | `authAudience` |

`demo` is the default and is what a published demo with no sign-in actually is: one
shopper, or one traveller, shared by everyone who opens the URL. It is published
deliberately rather than defaulted into — the template sets `AC_AUTH_ALLOW_DEMO=1`
alongside it, and `/api/health` reports `identity_verified: false` so the posture is
visible from outside without reading any configuration.

### Why `platform` mode needs more than a mode name

`x-ms-client-principal-id` is a header. Any client can type it. It means something only
when whatever sits in front of the container strips inbound copies and re-injects its own
after validating a sign-in — so setting `AC_AUTH_MODE=platform` is an *assertion about
the network*, and an assertion nobody checked is how a container ends up serving forged
headers as verified identities.

So the flag that carries that assertion into the app, `AC_AUTH_TRUSTED_INGRESS`, is
derived from whether the ingress is really being created, never from the mode name:

```bicep
var platformAuth = authMode == 'platform' && !empty(authClientId)
var browserSignIn = platformAuth && !empty(authClientSecret)

resource apiAuth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = if (platformAuth) {
  ...
  globalValidation: browserSignIn ? {
    unauthenticatedClientAction: 'AllowAnonymous'
    redirectToProvider: 'azureactivedirectory'
  } : {
    unauthenticatedClientAction: 'Return401'
  }
}

{ name: 'AC_AUTH_TRUSTED_INGRESS', value: platformAuth ? '1' : '0' }
```

Ask for `platform` without a client id and no `authConfig` is created, the flag goes out
as `'0'`, and the container refuses to start with a message naming what is missing —
which is a loud failure at deploy time instead of a quiet one at the trust boundary.
`test_the_flag_and_the_ingress_are_gated_on_the_same_thing` reads both out of the
template and fails if they ever stop agreeing.

#### Two postures, and why the one with a sign-in lets strangers reach the door

`Return401` is enforced before anything is served — including the HTML and JavaScript of
the UI itself. A person arriving in a browser with no token would be refused the very
page whose job is to send them to the login, so `Return401` and a browser-served SPA are
mutually exclusive. That posture is the right one for an API with no UI, and it is what
this template produces when no client secret is supplied.

Supply `AC_AUTH_CLIENT_SECRET` and the ingress switches to `AllowAnonymous` with a
provider to redirect to, which is what makes `/.auth/login/aad` answer. **Anonymous reach
is not anonymous access.** The platform decides who may enter the building; the
application still checks the room. Every `/api/*` route except `/api/health` and
`/api/auth` goes through `_IdentityMiddleware`, which in `platform` mode requires a
principal the ingress injected and refuses anything else with a 401 — so an anonymous
request gets the shell and nothing in it.

`/api/auth` is the second exception and the reason the first posture needs no equivalent:
it is the only endpoint an unauthenticated browser can read, so it is the only one that
can tell it where to sign in. It publishes a same-origin relative URL and no tenant,
registration or issuer. See [Security](08-security.md).

Two more settings follow from the browser posture:

* the secret is referenced by name, never carried in the template — `authClientSecret` is
  `@secure()`, it is written to a Container Apps secret called `easyauth-client-secret`,
  and the `authConfig` names that secret rather than its value;
* `allowedApplications` is an explicit allow-list. `authClientId` is always on it;
  `AC_AUTH_ALLOWED_CLIENT_IDS` adds any other application permitted to call this API.
  Leave it empty and the API accepts tokens from its own registration only.

A misspelled mode is also a startup refusal. `AC_AUTH_MODE=beare` would otherwise
degrade to `platform` — a process meant to verify signatures silently becoming one that
believes a header — so `identity.startup_problem()` rejects any unrecognised value by
name rather than substituting one.

### Setting it

```bash
azd env set AC_AUTH_MODE platform
azd env set AC_AUTH_CLIENT_ID <app-registration-client-id>
azd env set AC_AUTH_AUDIENCE api://<app-registration-client-id>   # optional; defaults to this

# Only for the browser posture — without these the deploy produces the API-only one.
azd env set AC_AUTH_CLIENT_SECRET <client-secret>          # never commit this
azd env set AC_AUTH_ALLOWED_CLIENT_IDS <other-client-id>   # optional; comma-separated
```

`AC_AUTH_CLIENT_SECRET` belongs in the azd environment and nowhere else — not in
`.env.example`, not in a parameters file, not in a deployment log. Note the asymmetry it
creates: re-provisioning an environment that has a browser sign-in *without* the secret
set will quietly revert it to `Return401` and take the login away. The reply-URL for
`/.auth/login/aad/callback` is registered on the application, not here.

`authTenantId` defaults to the tenant being deployed into and rarely needs setting.
`AC_AUTH_ALLOW_DEMO` and `AC_AUTH_TRUSTED_INGRESS` are **derived**, not set by hand: the
template computes both, and setting them directly on a hosted revision is asserting
something about a network the template did not build.

Full per-variable documentation is in each solution's `.env.example`, under
`WHO THE CALLER IS`. Local development needs none of it — `AC_ENV=local` is a laptop
where the only client is you.

### What the app registration has to allow

Supplying a client secret makes the platform a confidential client, and for Microsoft
Entra ID that means the **hybrid flow**: it asks `/authorize` for
`response_type=code id_token`. ID tokens are not issued by default, so the registration
has to agree to that in advance:

```bash
az ad app update --id <app-registration-client-id> --enable-id-token-issuance true
```

Leave *access* token issuance off. The hybrid flow wants the ID token and nothing else,
and the implicit access token is the half of that setting that costs something.

This one is worth stating plainly because of how it fails. Nothing is refused up front:
the person is shown a real sign-in page, authenticates, and only then does the provider
decline — posting `error=unsupported_response_type` (`AADSTS700054`) to
`/.auth/login/aad/callback`, which the ingress turns into a bare `401` with no body and
no `WWW-Authenticate`. The container logs say nothing, correctly, because nothing ever
reached the container. So a sign-in that ends on an empty `401` is not evidence about
this template or the application; read the form the provider posted back first.

### What the tests hold

| Test | What it would catch |
|---|---|
| `test_the_hosted_container_starts_under_the_authentication_the_template_ships` | a template whose output the app refuses to start on — a clean provision that then crash-loops |
| `test_a_template_claiming_platform_without_the_ingress_is_refused` | `platform` asserted with nothing in front of the container |
| `test_the_flag_and_the_ingress_are_gated_on_the_same_thing` | the flag and the `authConfig` drifting apart |
| `test_an_unknown_mode_refuses_to_start` | a typo changing the trust method instead of failing |
| `test_platform_mode_will_not_start_without_an_attested_ingress` | the attestation being inferred from the mode name |
| `test_every_api_route_is_authenticated_unless_it_is_named_public` | a route added tomorrow that forgot the check |

See also [Security](08-security.md).

---

## Isolation between the two solutions

They share an estate and must not share an application object.

| | Travel | Shopping |
|---|---|---|
| agent | `travel-concierge-agent` | `shopping-concierge-agent` |
| Cosmos database | `ac-travel` | `ac-shopping` |
| Search index(es) | `ac-travel-offers-idx` | `ac-shopping-catalog-idx`, `ac-shopping-reviews-idx` |
| toolbox | `ac-travel-tools` | `ac-shopping-tools` |
| Container App | `ac-travel-api` | `ac-shopping-api` |
| `service.name` | `travel-concierge-agent` | `shopping-concierge-agent` |
| telemetry filter | `ac.solution = travel` | `ac.solution = shopping` |
| resource tag | `ac-solution: travel` | `ac-solution: shopping` |

Shopping uses two Search indexes because catalogue facts and review text are separate
corpora with different trust levels — a review is attacker-controlled text, which is
what the review-injection guardrail exists for.

`test_no_deployment_file_names_the_sibling_solution` reads every deployment file in
each tree and fails if the other solution's name appears anywhere in it.

Queries filter on `customDimensions['ac.solution']`, not on role name. Role names in
this estate are **not prefix-unique**, so a `startswith` filter over them silently
includes another workload's telemetry. Exact match only. See
[Observability](03-observability.md).

---

## Deploying

```bash
cd travel-concierge                       # or shopping-concierge

python scripts/check_name_collisions.py   # refuses if a name would overwrite anything
bash scripts/provision_cosmos.sh --apply  # the database and containers must pre-exist
azd env new travel-dev
azd env set FOUNDRY_PROJECT_ENDPOINT "<project endpoint>"
# ... the remaining values from .env.example

# Three ids that azd cannot infer and that an endpoint does not imply. None is optional
# and all three fail late. The last one is a different principal from the one above it —
# an account has a managed identity, and each project under it has its own. See below.
ACCOUNT_ID="$(az cognitiveservices account show -n <account> -g <group> --query id -o tsv)"

azd env set AZURE_AI_PROJECT_ID "$ACCOUNT_ID/projects/<project>"
azd env set AZURE_AI_FOUNDRY_PRINCIPAL_ID \
  "$(az cognitiveservices account show -n <account> -g <group> --query identity.principalId -o tsv)"
azd env set AZURE_AI_FOUNDRY_PROJECT_PRINCIPAL_ID \
  "$(az resource show --ids "$ACCOUNT_ID/projects/<project>" --api-version 2025-06-01 \
       --query identity.principalId -o tsv)"

# the Foundry objects: skills, then the toolbox that references them, then memory
for s in skills/*/; do azd ai skill create "$(basename "$s")" --file "$s"; done
azd ai toolbox create ac-travel-tools --from-file toolbox.yaml
python scripts/provision_memory.py

azd up

# then, with the identities that azd just created. There are two, and both need the
# same grants: the Container App's, and the hosted agent's own instance identity.
bash scripts/grant_roles.sh --principal "$(azd env get-value AC_TRAVEL_IDENTITY_PRINCIPAL_ID)" --apply
bash scripts/grant_roles.sh --principal "$(azd env get-value AGENT_TRAVEL_AGENT_INSTANCE_IDENTITY_PRINCIPAL_ID)" --apply
```

Steps 1–4 above are already done for the shared project this repository targets — the
eight skills, both toolboxes and both memory stores exist. They are listed here because
a second environment, or anyone reproducing this, starts without them.

The grants come last because their subject does not exist until `azd provision` has run.
That ordering means the **first** `azd up` produces a deployment that starts, serves
`/api/health`, and fails every request that needs data — which is expected, and is why
the health route reports its dependencies rather than a single boolean.

After a deploy, azd writes back `AGENT_<SERVICE>_NAME`, `AGENT_<SERVICE>_VERSION`,
`AGENT_<SERVICE>_ENDPOINT` and `AGENT_<SERVICE>_<PROTOCOL>_ENDPOINT`.

Required versions are declared in both `azure.yaml` files and enforced by azd:

```yaml
requiredVersions:
  azd: ">=1.27.1"
  extensions:
    azure.ai.agents: ">=1.0.0-beta.8"
    azure.ai.projects: ">=1.0.0-beta.4"
```

Locally available: azd 1.34.0, Bicep CLI 0.44.1.

### The ids the endpoint does not imply

Both of these were found by deploying, not by reading. Each one passes every check this
repository had before the first real `azd deploy`, and each fails minutes in, after work
that looks like progress.

**`AZURE_AI_PROJECT_ID`.** `azure.yaml` gives the agent service an `endpoint:`, and the
reasonable assumption — the one this document made — is that naming the project is naming
the project. It is not. The endpoint routes data-plane calls; publishing an agent version
is a control-plane operation against an ARM resource id, and azd will not derive one from
a URL. Unset, `azd deploy` fails with `Microsoft Foundry project ID is required:
AZURE_AI_PROJECT_ID is not set`, having already packaged the container. The value is the
account's ARM id with `/projects/<project>` appended.

**`AZURE_AI_FOUNDRY_PRINCIPAL_ID` and `AZURE_AI_FOUNDRY_PROJECT_PRINCIPAL_ID`.** The Bicep
creates a registry and grants `AcrPull` on it to the user-assigned identity it also
creates. That identity is the Container App's. The hosted agent's image goes to the same
registry and is pulled by a Foundry managed identity, which this template does not create,
does not know and cannot look up. Unset, everything succeeds up to activation and then:

```
[ImageError] Failed to pull container image. Please check the image URI and ACR
permissions, then retry.
```

which sends you to inspect permissions that are correct, on an identity that is not the
one being refused.

There are **two** Foundry identities, and the distinction is the whole trap. An account has
a managed identity; each project under it has a separate one. Granting the account alone is
the obvious reading, and it does not work: that grant was applied first, read back from the
role assignments, confirmed present — and both solutions then failed to pull with the
identical error. That accident is the cleanest evidence in this document, because it is a
negative control nobody designed: the account identity was held constant and sufficient by
hypothesis, and the hypothesis was refused. Adding the *project* identity deployed both
agents on the next attempt.

So both are passed. `infra/main.bicep` takes them as two parameters and adds an `AcrPull`
for each one that is supplied — a deployment with no hosted agent still needs nothing
extra, and one with a hosted agent says which principals it is for. Both are also what the
registry that hosted agents in this estate already pull from successfully grants, and
matching a configuration known to work is better evidence than an argument about which half
carries the load.

The shared-estate reading matters here. Both grants stay scoped to a registry this
template created. Neither modifies the Foundry account, and neither pushes an image into
a registry belonging to anyone else — which is the other way to make an image pullable,
and the wrong one.

### And a third identity, which is the agent's own

`azd deploy` writes back `AGENT_<SERVICE>_INSTANCE_IDENTITY_PRINCIPAL_ID`. A hosted agent
gets its own managed identity, distinct from the Container App's and from both Foundry
identities above. So the count of principals in a two-service deployment is four, and the
intuition that a solution has *an* identity is wrong in a way that only shows up at
runtime: grant the Container App alone and `/api/health` reports a reachable Cosmos
backend while the agent cannot read a row.

`grant_roles.sh` takes `--principal`, so this is the same script run a second time rather
than a second script. Both runs produce the same three grants at the same scopes, which
is the intended reading — the agent and the API are the same workload seen from two
places, and neither is entitled to more than the other.

After both solutions, four principals hold database-scoped Cosmos assignments: each
solution's API identity and each solution's agent identity, each scoped to that
solution's own database and nothing else. Every pre-existing assignment in that account is
account-scoped, so these four are also the only database-scoped ones there.

What that establishes is the scope of the grants, read back from
`az cosmosdb sql role assignment list`: no principal here has been granted anything on the
other solution's database. It is not the same as a demonstrated refusal. A cross-database
read attempted with one of these identities and denied would be the stronger evidence, and
it has not been performed — these are managed identities, and producing a token for one
means running code as the workload rather than asserting something about it. Worth being
exact about, because "isolated by grant" and "observed to be refused" are different claims
and only the first is made here.

### Provisioning twice used to undo deploying once

The third thing deploying found, and the only one that damaged a running application.

`azd provision` and `azd deploy` own different halves of the container. The template owns
the app; `azd deploy` owns the image. But `apiImage` had a default, and a parameter with a
default is never *unset* — it is `containerapps-helloworld`. So the second `azd provision`
did exactly what it was told, handed the app back its bootstrap placeholder, and reported
success.

On Shopping that produced a revision holding 100% of traffic in `ActivationFailed`: the
sample image does not listen on the port the ingress targets, so it could not start. The
deployed revision was still there and still healthy, with 0% of the traffic. The app was
down, `azd` had said `SUCCESS`, and the failure was one property deep in a resource nobody
had knowingly edited.

The fix is that the template no longer asserts an image it does not own. It reads the one
that is running and re-states it, falling back to the placeholder only when there is
genuinely nothing to preserve:

```bicep
module runningImage 'fetch-container-image.bicep' = {
  name: 'ac-travel-api-running-image'
  params: { name: apiServiceName, exists: apiExists }
}

var runningApiImage = empty(runningImage.outputs.image) ? apiImage : runningImage.outputs.image
```

`apiExists` comes from `SERVICE_<name>_RESOURCE_EXISTS`, which azd maintains itself, so
there is no new value for anyone to set or forget. The read is a module because doing it
inline is a self-reference: the same template declares that app, and ARM rejects the
template outright with `Circular dependency detected` rather than resolving it. An
`existing` alias does not help — it renames the reference, and ARM resolves by resource id.

Two properties worth keeping in mind. The image is read from the *live resource* rather
than from the image name azd also records, because that record lives in a local azd
environment file: clone this repository on a second machine and provision against a
deployment someone else made, and the recorded name is absent while the running app is
still right there. And the fix preserves whatever is deployed, which means it preserves a
wrong image too — Shopping had to be repaired with `azd deploy` first, and only then does
provisioning keep the right answer.

### First deploy also needs the data plane

The Bicep creates the compute and nothing that stores anything. `CosmosBackend` calls
`get_container_client` and creates nothing either, so the database and its containers
must already exist when the first request arrives. Two scripts, in this order, before
the first `azd up`:

```bash
bash scripts/provision_cosmos.sh                      # dry run: prints the plan
bash scripts/provision_cosmos.sh --apply              # creates database + containers
bash scripts/grant_roles.sh --principal <id>          # dry run: prints the scopes
bash scripts/grant_roles.sh --principal <id> --apply  # assigns
```

The principal id is the `AC_<SOLUTION>_IDENTITY_PRINCIPAL_ID` output, so the grants come
after the first provision. Both scripts **default to dry run** and require `--apply`;
both derive every name from the environment and hardcode no resource.

`provision_cosmos.sh` does not restate the container list. It reads `CONTAINERS` from
`src/<package>/store.py`, which is already the single source for the in-memory backend —
a list restated in a shell script drifts the first time a container is added, and the
failure arrives at run time as a not-found naming a container the code was sure existed.

Two things it gets right that are easy to get wrong:

- **`--ttl -1` is not "expire immediately" and not "off".** It enables per-item TTL with
  no default expiry: a document carrying a `ttl` field is swept, one without it lives
  forever. Without it the `ttl` this code writes on confirmations and session state is
  **silently ignored** — consent tokens never expire and a system that appears to enforce
  a ten-minute window does not. `annotations` is deliberately left without it, so a stray
  `ttl` field cannot delete the one record type that re-running something cannot rebuild.
- **Throughput is never guessed.** A serverless account rejects `--throughput`; a
  provisioned account with no database-level throughput requires it. The account mode is
  not knowable from the endpoint, so the flag is optional and the error says which case
  you are in.

No Search index is provisioned, because nothing queries Search — see above.

### The platform objects, and why they are created by hand

The Bicep creates compute. The four skills, the toolbox and the memory store are not
compute: they live in the Foundry project, they outlive any container that reads them,
and they are created with the `azd ai` extensions rather than from a template. They are
also the half of the agent that can change *without* a redeploy, which is the entire
reason they are not in the image.

```bash
cd travel-concierge                          # or shopping-concierge

# 1. The skills. One per directory under skills/.
for s in skills/*/; do azd ai skill create "$(basename "$s")" --file "$s"; done

# 2. The toolbox, which references those skills by name — so they must exist first.
azd ai toolbox create ac-travel-tools --from-file toolbox.yaml

# 3. Changing it later is two steps, not one: a new immutable version, then a move
#    of the default onto it.
azd ai toolbox deploy toolbox.yaml
azd ai toolbox publish ac-travel-tools <version>

# 4. The memory store. Idempotent — an existing store is reported and left alone.
python scripts/provision_memory.py
```

**No `postprovision` hook, on purpose.** Every other shared-estate step in this document
is a script a human runs with `--apply`, for the reason given under *Data-plane access
is deliberately not granted here*: what was changed in a project that belongs to other
people should be visible in a shell history. Wiring these into `azd provision` would
make creating objects in a shared project a side effect of deploying a container, and
would run all four steps again on every deploy.

**Never pass `--force` to `azd ai skill create`.** It deletes the named skill before
recreating it. On one of ours that discards the version history a promote depends on;
on a mistyped name in this project it deletes somebody else's skill, and the project
contains `shopping-injection-defense` and `shopping-consent-gate` owned by an unrelated
workload, three characters from two of ours.

**`deploy` does not publish.** It creates a new version and writes a *version-pinned*
URL — `.../toolboxes/<name>/versions/<n>/mcp` — into `TOOLBOX_<NAME>_MCP_ENDPOINT` in
the active azd environment. That URL is for testing the new version before committing
to it, and the running agent must not be pointed at it: `config.py` derives the consumer
endpoint from the project endpoint instead, so `publish` is what reaches production.
Pin the endpoint in a deployment and publishing a fixed skill would change nothing.

#### The RAI policy that created cleanly and served nothing

Version 1 of both toolboxes carried the policy block from the CLI's own `--help`:

```yaml
policies:
  rai_config:
    rai_policy_name: Microsoft.Default
```

It was accepted. `azd ai toolbox create` reported success, `show` listed one connection
and four skills, `versions` looked normal. The toolbox was broken: every `tools/list`
against its endpoint returned HTTP 400 — the policy name has to be a fully qualified
`Microsoft.CognitiveServices/accounts/raiPolicies` ARM resource id — so an agent that
attached it would have received **no tools at all** and simply answered without them.

Nothing short of connecting over MCP reports this. Version 2 of each toolbox omits the
block, which inherits the account's configured policy — the one we wanted. The
explanation lives at the top of both `toolbox.yaml` files and
`tests/test_skills.py::test_the_toolbox_declares_no_rai_policy` keeps it from coming
back.

**Verifying, and what counts as verified.** `azd ai toolbox show` proves the object
exists; it does not prove an agent can use it. That takes one live turn:

```bash
AC_OFFLINE=0 AC_TOOLBOX_ENABLED=1 AC_MEMORY_ENABLED=1 \
  python scripts/_probe_platform_surface.py travel     # or shopping
```

which connects the toolbox, prints the tools it actually contributed, loads a skill,
runs a turn and reads the memory back. Both agents have been through it.

### `azd down`

**Do not run it here.** The reference notes that it deletes the resource group only
when the current environment created the Foundry project, and leaves an existing
project in place. That is reassuring and it is not the risk. The risk is the resource
group, which holds the Foundry account and project, the Search service, the Cosmos
accounts, a Key Vault, ML workspaces, and a large number of other people's agents.
Teardown is a scoped script that removes only this solution's own objects.

---

## A second estate (2026-10-21)

Both applications were deployed again into a separate PoC tenant: an existing Foundry
resource and project, new per-application resource groups, and a new serverless Cosmos
account in its own resource group. Identifiers stay in the local azd environments. The
procedure in [Deploying](#deploying) held; this run added the following.

| Finding | Change |
|---|---|
| Only sync-conflict copies of `infra/main.bicep` were present | Restored with `git mv`. The template now carries the multi-agent and Decision settings (`multiAgent`, `decisionEnabled`, `decisionEndpoint`, `decisionDeployment`, `decisionRubric`, `decisionMaxCalls`, `decisionMinProbability`, `decisionMinMargin`, `decisionGuardrailsMode`), off or empty by default, and the turn deadline `requestTimeoutS` (default 120). `searchEndpoint` is optional |
| The Cosmos account lives in its own resource group | `COSMOS_RESOURCE_GROUP` moves only the Cosmos scopes in `provision_cosmos.sh` and `grant_roles.sh` |
| Decision-1 returned 401 `PermissionDenied` to identities holding Cognitive Services OpenAI User | `grant_roles.sh` adds **Cognitive Services User** on the Foundry resource when Decision is enabled ([Learn](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/configure-entra-id#troubleshooting)) |
| Memory search returned 401 | The Foundry **project's** managed identity needs **Foundry User** on the resource ([Learn](https://learn.microsoft.com/azure/foundry/agents/how-to/memory-usage#prerequisites)). Granted by hand: it is not an application identity |
| Hosted-agent identities are Entra Agent IDs (`ServiceIdentity`, object id equals app id) | Grant them by that id, like the Container App identity |
| An inherited governance policy (modify effect) set `publicNetworkAccess=Disabled` on the new Cosmos account | With the subscription owner's approval, the policy's own exclusion tag was applied to the Cosmos resource group only. Private networking is the stronger option and was not built |
| `SERVICE_<name>_RESOURCE_EXISTS` stayed `false` after the first deploy | Set it to `true` before provisioning again, or the template restores the placeholder image ([above](#provisioning-twice-used-to-undo-deploying-once)) |
| Each Decision-1 deployment at capacity 30 allows 30 requests per 60 seconds (read back from its `rateLimits`) | One planning turn can spend up to `AC_DECISION_MAX_CALLS` (16 here), so two concurrent planning turns can exhaust it. Raise capacity before a multi-user demo |
| A 15-tool planning turn took 103 s against the 120 s turn deadline | `AC_REQUEST_TIMEOUT_S=180` in this estate, passed to the API through `requestTimeoutS` and to the hosted agent through `azure.yaml`. Container Apps ends HTTP requests at 240 seconds ([Learn](https://learn.microsoft.com/azure/spring-apps/migration/migrate-to-azure-container-apps-network#change-ingress-setting)) |

Calibration and end-to-end results are in
[docs/12](12-decision1-rollout-and-evaluation.md#second-estate-live-calibration-and-end-to-end-2026-10-21).

### Store access through a network security perimeter (2026-11-06)

A presenter's first run failed in both apps: Travel showed "The booking store could not be read" and Shopping "500 — Internal Server Error", and each page paused itself until the outcome was known, as designed. The containers logged `Forbidden ... blocked by your Cosmos DB account firewall settings` on every store call. A tag write on 5 November replaced the shared commerce resource group's tags and dropped the exclusion tag recorded above. On 6 November the same governance policy's next pass set `publicNetworkAccess=Disabled` on the Cosmos account and on the payment vault.

| Decision | Reason |
|---|---|
| Both resources joined a network security perimeter in the shared commerce resource group, in **Enforced** mode. Its one profile has one inbound rule, for this subscription. `publicNetworkAccess` stays `Disabled` | The modify policy leaves `Disabled` and `SecuredByPerimeter` alone, so the next remediation pass cannot undo this. A subscription rule admits the two Container App identities, and Cosmos stays Entra-only, so its RBAC still decides what an identity may read ([Learn: Cosmos DB and network security perimeter](https://learn.microsoft.com/azure/cosmos-db/how-to-configure-nsp); [access modes](https://learn.microsoft.com/azure/private-link/network-security-perimeter-transition)) |
| REJECTED: re-adding the exclusion tag and re-enabling public network access | It reopens the account to the internet, and the tag had already been removed once without notice |
| REJECTED: private endpoints | The Container Apps environments are not VNet-integrated. Rebuilding them is a redeployment, not a fix for a demo the next day |

Known limits:
- Network security perimeter support for Cosmos DB is in public preview on Learn; for Key Vault it is generally available.
- The subscription rule admits any managed identity in this subscription, not only the two apps. RBAC on each resource is what still separates them.
- Whether the Foundry-hosted agents' own identities pass the subscription rule was not checked. The web UIs never call them.

Verified after the change:
- Session reads in both APIs report a durable store.
- Over the API, one complete Shopping journey placed an order and one complete Travel journey made a booking. The Travel planning turn was stopped once by Decision-1 first, which is the documented safe failure.
- Both UIs, in a fresh browser profile, loaded without a pause banner and answered a starter.
- After a revision restart, the payment readiness list reports the vault reachable again.

A browser that already paused keeps that state in the tab's session storage. Use **Check status** once the store is reachable, or open the link in a new tab.

### Payment rail: Visa ICC sandbox (2026-11-11)

Both demos pay through Visa Intelligent Commerce Connect (ICC) in Visa's sandbox. Both APIs now
select `AC_PAYMENT_PROVIDER=visa_icc`, on the Container Apps and in each azd environment. After the shopper or
traveller approves the exact total, the API pays it in Visa's sandbox with Visa Acceptance's published test card
and Visa's sandbox passkey value, authorized and never captured. What the rail does and what the sandbox
answered: [docs/13](13-visa-prerequisites.md#icc-sandbox-build-11-november-2026).

| Setting or secret | Here | Note |
|---|---|---|
| `AC_PAYMENT_PROVIDER` | `visa_icc` | `simulated` switches back; nothing else changes |
| `AC_PAYMENT_MERCHANT_URL` | each app's own address | Visa refuses a credential request without it. Empty in the template means the app's own `https://<app>.<environment domain>` |
| `AC_PAYMENT_KEY_VAULT_URL` | the shared payment vault | Unchanged. Both API identities already hold Key Vault Secrets User on it |
| `icc-sandbox-test-card` (vault secret) | a published Visa Acceptance test card for network-token provisioning | Expires at the end of December 2026 |
| `icc-sandbox-assurance` (vault secret) | Visa's sandbox passkey value | Sandbox only |
| `AC_ICC_HOST`, `AC_ICC_CRYPTOGRAM_TYPE`, `AC_ICC_MANDATE_TTL_S`, `AC_ICC_MAX_PURCHASES_PER_HOUR` | defaults | The credentials' host, `TAVV`, 600 seconds, 30 an hour |

| Decision | Reason |
|---|---|
| A third rail, `visa_icc`, beside `simulated` and `visa_sandbox` | ICC is Cybersource REST with request and response encryption, not Visa's MCP server. Built as a subclass, it keeps the Visa rail's ledger, recovery and outcome reporting |
| The two Container Apps APIs only | They run the agent teams the web demos use. The Foundry-hosted agents have no payment settings and keep the simulated rail |
| Demo identities may pay, behind an hourly cap | The demos have no sign-in. Every payment uses the sandbox test card, never a shopper's card, and the cap keeps a public page from loading Visa's sandbox |
| The approval stays the exact total; nothing smaller is authorized | Authorizing less than the shopper approved would break the consent record's promise. A sandbox decline is shown as a decline |
| REJECTED: Visa's passkey frame in the browser now | A genuine passkey needs a cardholder step in the browser, which this build does not have yet. The sandbox accepts its sandbox passkey value without it |
| REJECTED: capturing | The authorization proves the issued credential works. Nothing settles, and nothing needs refunding |

Known limits:
- On 11 November the Cybersource sandbox declined the totals above USD 1,000 that were tried (processor response 303)
  and authorized the smaller ones tried, with the same card and flow. The exact boundary isn't established
  ([docs/13](13-visa-prerequisites.md#icc-sandbox-build-11-november-2026)). A demo that should end in an
  authorization uses the starters, whose totals were authorized when tested. A declined total shows the decline path:
  nothing is ordered or booked, the decline is reported to Visa and the approval is spent.
- The test card expires at the end of December 2026. After that, every ICC payment is refused until another
  published card is put in `icc-sandbox-test-card`.
- The signed credential payload's signature is not verified: Visa has not given the key.
- Live sandbox calls cannot be made from a laptop: the payment vault is reachable only through the network
  perimeter. `python -m <package>.payments.icc_probe` runs one sandbox purchase from inside a Container App
  (`az containerapp exec`) and prints each call's status, correlation ID and answer shape, never a value. The APIs
  scale to zero, and `exec` needs a running replica, so open `/api/health` just before it.

Verified after the change (11 November, UTC):
- `/api/config` on both APIs reports `visa_icc` with every ICC prerequisite `ok`, as each API's own identity
  observed it at startup: the vault, the processor credentials, the request-encryption certificate, the test
  card, the sandbox passkey value and the merchant URL. The disclaimer describes the sandbox authorization.
- Over each API, a complete journey paid through ICC: a Shopping order (USD 206.10) and a Travel booking
  (USD 776.30), each authorized and held, its confirmation reported to Visa, and a repeated approval paying
  nothing.
- Settings set with `az containerapp update` survived `azd deploy`. The template and the azd environments now
  carry them, so `azd provision` keeps them too.
- In the VS Code integrated browser, with the UI's own buttons, one purchase in each app: Shopping order
  `ORD-9Q5ENC` (USD 428.52, the monitor starter's best match) and Travel booking `AC-VC3YM4` (USD 721.25). The
  approval card and the receipt showed the ICC wording quoted in the
  [demo runbook](DEMO-RUNBOOK.md#on-the-icc-rail-since-11-november-2026).

Redeployed with the review fixes (11 November, 17:45 to 18:02 UTC):
- **What was deployed.** Both APIs, from `0a754c9`, which holds `37e1035` and `427573d`. Each ran `azd deploy` in
  its existing azd environment, with no provisioning and no setting changed.
- **What changed.** Each app's configuration was compared field by field before and after. Only the image and the
  revision changed: Shopping is now `ac-shopping-api--azd-<revision>` and Travel `ac-travel-api--azd-<revision>`.
  `/api/health` and `/api/config` readiness were `ok` on both afterwards.
- **The credential check.** The operator probe ran once in each new revision, without `--authorize`. Both reported
  `use_credential` `ok`, so the deployed checks accept Visa's sandbox credential. The probe made no payment.
- **Details.** Results and correlation IDs:
  [docs/13](13-visa-prerequisites.md#icc-sandbox-build-11-november-2026), "Deployed, with the credential check", and
  [the rollout record](showcase/reviews/evidence/icc-rollout-2026-11-11.txt).

### Business KPIs shared across replicas (2026-11-14)

The KPI drawer showed zeros after an order in both apps. Each API scales to zero after about five idle minutes,
and the drawer read an event log on the answering replica's own disk. The replica that took the order had gone,
and a fresh one answered. The fix, `3a403ff` and `d206b58`, shares the records through a new `events` container
and stops counting `anon-` pseudo-sessions ([docs/07](07-kpis-and-roi.md#in-the-deployed-apps-one-store-for-every-replica)).

| Change | Here |
|---|---|
| `events` container, in `ac-shopping` and `ac-travel` | Created with the command `provision_cosmos.sh` runs for it: `az cosmosdb sql container create … --name events --partition-key-path /userId --ttl -1`. The API identities' existing data role is scoped to their own database, so it already covers the container; no role changed |
| `AC_KPI_STORE` | Not set. `auto`: on, because the store is Cosmos DB |
| `AC_KPI_WINDOW_DAYS` | Not set. 7 days at first; 30 since the next build, so a demo after a quiet week is not empty |

Deployed on 14 November, from `3a403ff` and then `d206b58`, with `azd deploy` in each existing azd environment.
Each app's configuration was compared field by field before and after both deploys, and only the image and the
revision changed. Both APIs report `/api/health` ok and `visa_icc` ready.

Verified live, with a test identity and no checkout, so no payment:
- **The journeys.** A Shopping session reached discovery and a cart, $428.52 left as a draft. A Travel session
  built a draft itinerary for Edinburgh.
- **A replaced replica.** After the second deploy, new replicas with empty local logs reported both sessions:
  Shopping 1 session, discovered 1, cart 1; Travel 1 session, discovered 1, itinerary created and complete. The
  replicas that took them had been replaced. Both read mode `live`, with no mixed-modes warning; before
  `d206b58` the same readings counted 3 and 2 sessions.
- **Scaled to zero, the case that failed.** Both apps then idled and were at zero replicas by 00:48:50 (Shopping)
  and 00:49:29 UTC (Travel). The next `/api/kpi` cold-started a new replica in each, which reported the same
  sessions and stages.
- **The drawer.** In the Shopping UI it read "77 events over 1 session · mode live" and "Counted from the shared
  event store: every server process's activity over the last 7 days".

Activity before the first deploy (14 November, 00:19 UTC for Shopping and 00:23 for Travel) was never shared and
does not appear: it lived only in the logs of replicas that are gone. The orders and bookings themselves are in
their own containers, unaffected.

A third deploy, from `620611a` (configuration again unchanged but for the image and revision), made the window
30 days. Then, so every part of the drawer had something real to show, five more journeys ran through the
deployed APIs (01:31 to 01:40 UTC), with the same test identity and the consent gate as in the demo: approval in a
later message. Each payment was authorized in Visa's sandbox through ICC and never captured, each under $1,000.

| App | Session | Outcome |
|---|---|---|
| Shopping | Headphones starter, then code `WELCOME10` | `ORD-AQTBVR`, $180.60 after $20.07 off |
| Shopping | Cappuccino starter, with a comparison | `ORD-Y3VDZG`, $629.25 |
| Shopping | The monitor session above | Left as a cart: the abandonment |
| Travel | The Edinburgh session above | `AC-GJCTGC`, $801.65 |
| Travel | Barcelona starter | `AC-Q3FR7M`, $429.26 |
| Travel | Lisbon starter | Planned, not booked |

Both drawers then filled every section except human feedback:
- **Shopping:** 3 sessions, 2 orders worth $809.85, $0.23 model cost per order, 1 promotion, and model-only
  economics of 372.9× estimated model cost.
- **Travel:** 3 sessions, 2 bookings worth $1,230.91, $0.17 per booking, and 547.7×.

Human feedback stays empty until a person rates a turn: no rating was submitted on anyone's behalf.

### Web IQ: a rejected key, then passage-only access (2026-12-12)

From 20 November both apps ran without Web IQ, and nothing showed it. The Foundry project's Web IQ connection held a
key that Web IQ answered with 401 `auth_invalid_api_key`, so both toolboxes failed `tools/list`, and each API built
its agent without the toolbox, as `build_toolbox` is designed to: no Web IQ tools and no toolbox skills. Only
`/api/health` said so, in `composition` (`toolbox: failed`, `toolbox_tools: []`, `skills: disabled`), and each
startup's `agent ... built` trace in Application Insights read `toolbox=off (0 tools) | skills=0`. The last startup
with the toolbox was on 19 November.

| Change | Here |
|---|---|
| A new API key on the deployment's Web IQ AppID (Web IQ Developer Portal, **API access**), set on the project's Web IQ connection on 12 December | Only the connection's key changed (ARM `PUT` on the connection, api-version `2025-06-01`). Both toolboxes list six Web IQ tools again |
| The AppID has passage-only access. A Shopping news call asked for `contentFormat: text`, Web IQ answered 403 `AuthContentFormatForbidden`, and the turn stopped (`OrchestrationRefused`, cause `error`) | `a516ded`: `record_tool_selection` in both apps' `agent.py` sends `contentFormat: passage` on every toolbox call whose tool takes a format, and records any other format the model asked for as `content_format_requested` ([Learn: content formats](https://learn.microsoft.com/web-iq/concepts/content-formats)). `1508e2d`, after review: that field is recorded even with content recording off, so it keeps only Web IQ's own format names and records anything else as `other` |
| REJECTED: asking for passages in the instructions | The tool schema already says passage-only callers can't use the document formats, and the model asked for one anyway |
| REJECTED: pinning only while the AppID is passage-only | With full document access an omitted format returns whole documents, up to 10,000 characters per result, and Web IQ recommends passages for grounding ([Learn: Web Search parameters](https://learn.microsoft.com/web-iq/reference/web-search#parameters)) |

Deployed on 12 December from `a516ded`, then from `1508e2d`, with `azd deploy ac-shopping-api` and
`azd deploy ac-travel-api` in their existing azd environments; the Foundry-hosted agents were not redeployed. Each
app's configuration was compared before and after each deploy, and only the image and the revision changed:
Shopping is now `ac-shopping-api--azd-<revision>` and Travel `ac-travel-api--azd-<revision>`.

Verified live (12 December, UTC):
- `/api/health` on both: `toolbox: entered` with three tools each, and `skills: entered`.
- A Travel turn asked for news. The model requested `contentFormat: text`; the event log recorded
  `content_format_requested: text` with `contentFormat: passage` sent, and `WebIQ___news` returned results. Before
  the fix, a Shopping news call that asked for `text` returned 403 and stopped its turn. After the second deploy a
  Travel news turn called `WebIQ___news` successfully again.

Known limits:
- Another failed toolbox call, such as a Web IQ 429 or an outage, still stops a turn under Decision-1 orchestration,
  which halts on a failed tool by design.
- The Foundry-hosted agents don't have this change. The web apps never call them.
- In the three Shopping test turns after the deploy that asked for this week's news, the model never called Web IQ:
  once it listed headlines and sources that no tool had returned, once it said it had no live web access, and once it
  declined to reproduce a full article. Before the deploy the first of those requests did call `WebIQ___news`.
  Shopping's instructions ground catalogue facts (prices, specifications, ratings, stock, delivery, returns) in tool
  results and say nothing about news; Travel's coordinator also says "Explain only facts returned by tools and
  models", and Shopping's doesn't.
- A Web IQ key that stops working still degrades silently. The demo checklist in
  [docs/14](14-customer-demo-runbook.md#checklist-start-30-minutes-before) now checks `composition.toolbox`.
- The AppID allows Web, Videos, Browse, News, Images and Places: no Commerce and no Auto. Both, and full document
  access, were requested from Web IQ support on 12 December.

---

## What would still have to be proved

Honest list of what a first real deployment would test that nothing here has:

1. The image builds in ACR (`remoteBuild`), for both Dockerfiles.
2. The agent registers a version and the `responses` 2.0.0 endpoint answers.
3. The managed identity actually reaches Cosmos and Foundry after the grants — visible
   in `/api/health`, which reports `store.reachable` rather than a single boolean.
4. `/api/health` returns healthy behind Container Apps ingress and the readiness probe
   passes — the route reports `foreign_names`, so it is also where a name collision
   surfaces.
5. Telemetry from the hosted revision lands with `ac.solution` set, distinguishable
   from the other solution's and from local runs (`AC_ENV=hosted` moves it to its own
   `application_Version` series).
6. Scale-to-zero cold start is tolerable on first request.

None of these is asserted anywhere in this repository as passing.

---

| Previous | Next |
|---|---|
| [08 — Security](08-security.md) | [10 — Decisions](10-decisions.md) |
