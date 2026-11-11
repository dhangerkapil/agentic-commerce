// Shopping Concierge — infrastructure for the API surface only.
//
// ## What this deliberately does not create
//
// No Foundry account or project, no model deployments, no Cosmos account, no AI Search
// service, no Application Insights component. All of those exist and are shared with
// other workloads; this solution reuses them by endpoint and creates its own database,
// index and telemetry identity *inside* them. A Bicep file that declared them would
// either fail on the first `azd provision` or, worse, succeed and reconfigure a
// resource another team depends on.
//
// The agent is not here either. `azure.yaml`'s `shopping-agent` service is applied by the
// Foundry agent extension during `azd deploy`, not by this template.
//
// ## What it does create, and why each one is justified
//
// * A container registry — the API image needs somewhere to live that the Container
//   App can pull from with a managed identity.
// * A Log Analytics workspace — a Container Apps environment sends container console
//   output to Log Analytics, which is a different destination from the shared
//   Application Insights component that receives application telemetry. The shared
//   component cannot serve this purpose, which is the test this file applies before
//   provisioning anything.
// * A Container Apps environment and one Container App.
// * A user-assigned identity, and exactly one role assignment: AcrPull, scoped to the
//   registry created above.
//
// Access to Cosmos, AI Search and Foundry is NOT granted here. Those are data-plane
// roles on resources in a shared group, and granting them from a template that anyone
// can run would be a privilege escalation with a deployment's name on it. The identity's
// principal id is an output; `scripts/grant_roles.sh` assigns them explicitly, one
// scope at a time, so that what was granted is visible in a shell history.

targetScope = 'resourceGroup'

@description('Azure region for resources this template creates. Defaults to the resource group\'s region so the API lands beside the estate it calls.')
param location string = resourceGroup().location

@minLength(3)
@maxLength(20)
@description('Short name that disambiguates one deployment of this solution from another in the same group. Becomes part of every resource name.')
param environmentName string

@description('Image for the API container. The placeholder is reachable only on a genuine first provision: the real image does not exist until `azd deploy` builds it, and a Container App cannot be created without a reference to something pullable. Once the app exists, the running image is read back from it instead — see apiExists.')
param apiImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

@description('Whether the API Container App already exists. Set from the SERVICE_<name>_RESOURCE_EXISTS value azd maintains; when true the running image is preserved rather than reset to the placeholder above.')
param apiExists bool = false

@description('Connection string of the EXISTING, shared Application Insights component. Secure because it embeds an ingestion key; it is the only secret this template handles.')
@secure()
param appInsightsConnectionString string

@description('Account-level Azure OpenAI endpoint. The SDK appends /openai/...; the project path is a different route and 404s for chat completions.')
param openAiEndpoint string

@description('Foundry project endpoint. The project path, not the account path.')
param foundryProjectEndpoint string

@description('Object id of the Foundry account managed identity. One of the two identities that read the hosted agent image; see foundryProjectPrincipalId and docs/09-deployment.md.')
param foundryPrincipalId string = ''

@description('Object id of the Foundry *project* managed identity — a separate principal from the account, and the one the hosted agent runtime actually pulls with. Leave both empty only if no hosted agent is deployed from the registry this template creates.')
param foundryProjectPrincipalId string = ''

@description('Cosmos DB account endpoint. Shared account; this solution uses its own database inside it.')
param cosmosEndpoint string

@description('Azure AI Search endpoint, passed through for configuration parity only. No code path queries Search (the catalogue is in-process), so an estate without a Search service leaves this empty.')
param searchEndpoint string = ''

@description('Chat model deployment name.')
param modelDeployment string

@description('Embedding model deployment name.')
param embeddingDeployment string

@description('Build stamp recorded in application_Version, so a telemetry series can be traced back to an image.')
param buildStamp string = 'dev'

@description('Replicas kept running when there is no traffic. Zero is the default and the demo posture; a deployment being driven through a scripted journey asks for warm replicas instead.')
@minValue(0)
@maxValue(3)
param minReplicas int = 0

// --- the two platform objects the agent is composed with ---------------------------
// Both default OFF in the image, because they are reached over the project data plane
// with this process's Entra identity and therefore cannot work offline, in CI, or in
// the evaluation harness — three of the four places the code runs. A hosted container
// is the fourth, and the only one where they can work, so the default flips here rather
// than in the image. Neither is load-bearing: both degrade to absence with a logged
// guardrail event.
//
// These two parameters say what the container will *try*. /api/health publishes that
// intent as config.toolbox_active / config.memory_active and, separately, publishes
// what construction observed under `composition` — disabled, failed, empty or entered.
// Setting them true here is not evidence either object attached, and `entered` there is
// not evidence either object answers a request; only telemetry from a served turn is.

@description('Whether the hosted API composes the agent with the Foundry toolbox `ac-shopping-tools`, reached over MCP. Requires the `Foundry User` project grant that scripts/grant_roles.sh makes. Set false to deploy with the in-image tools alone; the API starts either way.')
param toolboxEnabled bool = true

@description('Whether the hosted API composes the agent with the Foundry memory store `ac-shopping-memory` — the platform-maintained conversation summary and observed shopper profile. Separate from toolboxEnabled because the two fail independently: an unreachable memory store costs continuity, an unreachable toolbox costs discovery.')
param memoryEnabled bool = true

// --- multi-agent composition and Microsoft-Decision-1 ------------------------------
// The hosted agent receives these from azure.yaml; these give the Container App's own
// in-process coordinator the same composition. Defaults equal config.py's, so a
// deployment that sets nothing keeps the single-agent, Decision-off behaviour.

@description('`1` composes the coordinator with four specialist agents (agents-as-tools). Required when decisionEnabled is `1`.')
@allowed([
  '0'
  '1'
])
param multiAgent string = '0'

@description('`1` turns on Microsoft-Decision-1 routing, candidate ranking and action checks. Requires multiAgent, decisionEndpoint and decisionDeployment; the API refuses to start without them rather than falling back to the offline planner.')
@allowed([
  '0'
  '1'
])
param decisionEnabled string = '0'

@description('Origin of the Foundry resource that serves the Decision API (https://<resource>.services.ai.azure.com). Not the project endpoint.')
param decisionEndpoint string = ''

@description('Name of this application\'s Microsoft-Decision-1 deployment. The Decision API takes the deployment name, not the catalog model name.')
param decisionDeployment string = ''

@description('Routing rubric sent with every Decision-1 routing question.')
@allowed([
  'baseline'
  'optimized'
])
param decisionRubric string = 'baseline'

@description('Per-turn Decision-1 request ceiling, an integer from 1 through 16 (validated by the app at startup). Every mutating tool call and every ranking spends one.')
param decisionMaxCalls string = '8'

@description('Minimum Decision-1 probability for a confident route and for approving a proposed action, 0.5 through 1 (validated by the app at startup). Calibrate against labelled cases before lowering it.')
param decisionMinProbability string = '0.80'

@description('Minimum gap between the first and second routing choices for a confident route, 0 through 1.')
param decisionMinMargin string = '0.15'

@description('Optional Decision-1 screening of input, tool results and the final answer.')
@allowed([
  'off'
  'observe'
  'enforce'
])
param decisionGuardrailsMode string = 'off'

@description('Wall-clock budget for the tool-calling loop of one turn, in seconds. Container Apps ends HTTP requests at 240 seconds, so keep this below that.')
param requestTimeoutS string = '120'

@description('Which payment rail pays for a consented order. `simulated` moves no money; `visa_sandbox` refuses every purchase until each Visa prerequisite exists; `visa_icc` pays through Visa Intelligent Commerce Connect\'s sandbox with Visa Acceptance\'s test card and Visa\'s sandbox passkey value, authorized and never captured.')
@allowed([
  'simulated'
  'visa_sandbox'
  'visa_icc'
])
param paymentProvider string = 'simulated'

@description('The merchant URL a Visa credential request names. Empty: this app\'s own public address. Visa\'s ICC credential request refuses one without it.')
param paymentMerchantUrl string = ''

@description('The customer organization\'s payment vault (https://<name>.vault.azure.net/). Names only reach the container; values stay in the vault.')
param paymentKeyVaultUrl string = ''

@description('The customer organization whose Visa credentials the vault holds, as visa-<org>-<item>.')
param visaOrgId string = ''

@description('The vault key that signs Visa MCP tokens; its private half never leaves the vault.')
param visaSignerKeyName string = ''

// --- who the caller is -------------------------------------------------------------
// Every cart, order and stored preference is partitioned on a shopper id. These decide
// where that id comes from, and the choice is made here rather than defaulted in the
// image: the API refuses to start on a deployed environment whose authentication
// posture nobody stated. See docs/09-deployment.md.

@description('How the API decides who a caller is. `demo` serves every caller as the same shopper and is what a public demo with no sign-in actually is — published deliberately and visible on /api/health, not defaulted into. `platform` puts Container Apps built-in authentication in front of the container and trusts the principal header it injects. `bearer` makes the API validate the Authorization token itself.')
@allowed([
  'demo'
  'platform'
  'bearer'
])
param authMode string = 'demo'

@description('Client id of the Entra application that fronts this container. REQUIRED by `platform` mode and ignored otherwise: with it this template creates the authConfig that turns the injected principal header into something the API may believe. Without it no authConfig is created, the container is told its ingress is untrusted, and it refuses to start in `platform` mode — rather than serving a header any client can type as a verified identity.')
param authClientId string = ''

@description('Tenant whose tokens are accepted, used by `platform` and `bearer` mode. Defaults to the tenant being deployed into.')
param authTenantId string = subscription().tenantId

@description('Audience a bearer token must carry. REQUIRED by `bearer` mode: signature validation on its own accepts every token the same tenant issued for anything else.')
param authAudience string = ''

@description('Client secret of the Entra application named by `authClientId`. Supplying it turns `platform` mode into a posture a browser can use: the ingress gains a sign-in it can complete, which an API-only posture cannot offer. Leave empty for token validation only. Never stored in this repository — it is read from the deployment environment and held as a Container App secret.')
@secure()
param authClientSecret string = ''

@description('Comma-separated application (client) ids permitted to call this API in addition to `authClientId` itself. Empty means only the application above, which is the tighter default; an operator probing with their own CLI needs that client added here or their token is refused.')
param authAllowedClientIds string = ''

// The ingress contract, not the mode name, is what makes the principal header worth
// anything — so `AC_AUTH_TRUSTED_INGRESS` below is set from this, which is also the
// condition on the authConfig resource, and never from `authMode` alone. The client id
// is part of it deliberately: asking for `platform` without one produces no authConfig,
// so the flag goes out as '0' and the container refuses to start with a message naming
// what is missing. The alternative — trusting the mode name — is a container that
// advertises verified identity while believing a header any client can type.
var platformAuth = authMode == 'platform' && !empty(authClientId)

// Whether a person can sign in here, as opposed to arriving holding a token already.
//
// Keyed on the secret, not on a separate switch, because the secret is the thing that
// decides it: the authorization-code leg of the login exchanges a code at the token
// endpoint and that exchange is what the secret is for. A flag saying "browser sign-in
// enabled" without one would be a claim the deployment could not keep.
var browserSignIn = platformAuth && !empty(authClientSecret)

// The applications whose tokens this API accepts. The app's own id is always present —
// it is what the sign-in above issues to — and anything else is named deliberately.
//
// Trimmed and filtered rather than split and used. `split` is literal: a parameter given
// as `a, b` yields `' b'`, and `a,` yields an empty string. Both go straight into
// `allowedAudiences` and `allowedApplications`, where an entry with a leading space
// silently never matches the client it names — so the operator who added it believes
// their CLI is allowed and gets a 401 with nothing in the configuration looking wrong.
// `union` rather than `concat` so naming the application's own id again is a no-op
// instead of a duplicate entry.
var extraClients = filter(map(split(authAllowedClientIds, ','), id => trim(id)), id => !empty(id))
var allowedClients = union([authClientId], extraClients)

// Names this solution owns. `ac-shopping-` is the namespace; nothing outside it is
// created, and `scripts/check_name_collisions.py` fails a deploy that leaves it.
var prefix = 'ac-shopping'
var uniqueSuffix = uniqueString(resourceGroup().id, environmentName)
// Registry names are alphanumeric-only and globally unique, so this one cannot follow
// the hyphenated convention the others use.
var registryName = replace('${prefix}${environmentName}${uniqueSuffix}', '-', '')
var apiServiceName = '${prefix}-api'

var commonTags = {
  'ac-solution': 'shopping'
  'azd-env-name': environmentName
}

// ---------------------------------------------------------------------------------
// Container console logs.
// ---------------------------------------------------------------------------------
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs-${uniqueSuffix}'
  location: location
  tags: commonTags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    // Console output is a debugging aid, not a record to keep. Thirty days is the
    // floor the SKU allows and there is nothing here worth paying to retain longer.
    retentionInDays: 30
  }
}

// ---------------------------------------------------------------------------------
// Registry for the API image.
// ---------------------------------------------------------------------------------
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: registryName
  location: location
  tags: commonTags
  sku: {
    name: 'Basic'
  }
  properties: {
    // The Container App pulls with the user-assigned identity below. Admin credentials
    // would be a second, weaker way in that nothing uses and nobody would notice being
    // stolen.
    adminUserEnabled: false
  }
}

// ---------------------------------------------------------------------------------
// Identity. One per solution, so a role grant names a workload rather than a resource.
// ---------------------------------------------------------------------------------
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-identity-${uniqueSuffix}'
  location: location
  tags: commonTags
}

// AcrPull, scoped to the registry this template created — not to the resource group.
// A group-scoped grant would reach every registry in a shared estate.
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, identity.id, acrPullRoleId)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
  }
}

// The same role again, for the other pullers. The identity above is the Container App's,
// and it is the only one this template could infer, because it is the only one this
// template creates. The hosted agent's image lands in the same registry and is read by
// Foundry's own managed identities, which live outside this deployment and have no
// standing reason to be able to read a registry that did not exist until now.
//
// There are two of them, and the distinction is the whole trap. A Foundry account has a
// managed identity; each project under it has a *separate* one. Granting the account
// alone is the obvious reading and does not work — the pull is performed by the project.
// Both are granted here because both hold this role on the registry that hosted agents
// in this estate already pull from successfully, and matching a working configuration is
// better evidence than a guess about which half is load-bearing.
//
// Omitting them fails late and reads as someone else's fault: provision succeeds, the
// remote build succeeds, the push succeeds, and the agent fails at activation with an
// image-pull error naming a registry whose permissions look right — because the identity
// the error invites you to check is not the identity being refused.
var foundryPullPrincipals = filter([foundryPrincipalId, foundryProjectPrincipalId], p => !empty(p))

resource acrPullFoundry 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for pid in foundryPullPrincipals: {
  scope: registry
  name: guid(registry.id, pid, acrPullRoleId)
  properties: {
    principalId: pid
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
  }
}]

// ---------------------------------------------------------------------------------
// Container Apps environment.
// ---------------------------------------------------------------------------------
resource containerEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-env-${uniqueSuffix}'
  location: location
  tags: commonTags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

// ---------------------------------------------------------------------------------
// The API.
// ---------------------------------------------------------------------------------

// Provisioning twice used to hand the running app back its bootstrap placeholder. The
// image is built and deployed by `azd deploy`, not by this template, so this template
// has no idea what is running — and a parameter with a default is not "unset", it is
// `containerapps-helloworld`. A second `azd provision` therefore looked idempotent and
// silently rolled the API back to a sample container: `/api/health` gone, the revision
// that served it superseded, and nothing in the output saying so.
//
// azd already maintains both halves of the fix. It sets `SERVICE_<name>_RESOURCE_EXISTS`
// once the app has been created, which is `apiExists`; and it records the deployed image
// on every deploy. The image is read back from the live resource rather than from that
// recorded value, because the value lives in a local azd environment file that a second
// machine does not have — cloning this repository and provisioning against a deployment
// somebody else made is precisely the case where the placeholder would come back, and
// the deployed resource is the only thing both machines can see.
// The read lives in a module because doing it here is a self-reference — this template
// declares the app, and ARM rejects the whole template with `Circular dependency detected`
// rather than resolving it. `fetch-container-image.bicep` explains that in full.
module runningImage 'fetch-container-image.bicep' = {
  name: 'ac-shopping-api-running-image'
  params: {
    name: apiServiceName
    exists: apiExists
  }
}

var runningApiImage = empty(runningImage.outputs.image) ? apiImage : runningImage.outputs.image

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: apiServiceName
  location: location
  // `azd-service-name` is how azd matches the `ac-shopping-api` service in azure.yaml to
  // the resource that hosts it. Without this tag azd provisions successfully and then
  // has nowhere to deploy the image to.
  tags: union(commonTags, {
    'azd-service-name': apiServiceName
  })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    managedEnvironmentId: containerEnv.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        // The SPA is served from this container, so the ingress is public by design.
        external: true
        // Matches AC_API_PORT below and the EXPOSE in Dockerfile.
        targetPort: 8080
        transport: 'auto'
        // `traffic` is deliberately not declared here. The mode above is 'Single', and the
        // Container Apps template reference says only one revision can be active at a time
        // in that mode and weights cannot be used. A what-if preview may still list the
        // deployed traffic array as a Delete, because this file leaves it out. The
        // what-if documentation says a property set as a default can be listed as deleted
        // even when it will not change, so that entry is a difference to check, not proof.
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: identity.id
        }
      ]
      // The second entry appears only when there is a browser sign-in to run. Named to
      // match what the authConfig below references by name rather than by value: the
      // secret itself never appears in the revision's plain configuration, and never in
      // this repository.
      secrets: concat(
        [
          {
            name: 'appinsights-connection-string'
            value: appInsightsConnectionString
          }
        ],
        browserSignIn
          ? [
              {
                name: 'easyauth-client-secret'
                value: authClientSecret
              }
            ]
          : []
      )
    }
    template: {
      containers: [
        {
          name: 'api'
          image: runningApiImage
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
          env: [
            // Telemetry. The connection string arrives as a secret reference rather
            // than a literal, so it is absent from the revision's plain configuration.
            {
              name: 'APPLICATIONINSIGHTS_CONNECTION_STRING'
              secretRef: 'appinsights-connection-string'
            }
            // `ac.solution` is the dimension every query filters on. Role names are not
            // prefix-unique across this estate, so filtering on them is wrong.
            {
              name: 'OTEL_SERVICE_NAME'
              value: 'shopping-concierge-api'
            }
            {
              name: 'AC_ENV'
              value: 'hosted'
            }
            {
              name: 'AC_BUILD'
              value: buildStamp
            }
            {
              name: 'AC_AGENT_NAME'
              value: 'shopping-concierge-agent'
            }
            // The toolbox and memory store. Named by the image's own defaults, switched
            // on here — see the parameters above for why the image ships with them off.
            // Without these two the API builds an agent with the in-image tools only,
            // which is a working concierge and an incomplete demonstration: the hosted
            // agent service attaches both, so the two paths would disagree about what
            // the product is.
            {
              name: 'AC_TOOLBOX_ENABLED'
              value: toolboxEnabled ? '1' : '0'
            }
            {
              name: 'AC_MEMORY_ENABLED'
              value: memoryEnabled ? '1' : '0'
            }
            // Authentication. `AC_ENV=hosted` above means the API will not start unless
            // one of these says what the posture is — an unauthenticated deployment is
            // allowed, an unconsidered one is not.
            {
              name: 'AC_AUTH_MODE'
              value: authMode
            }
            {
              name: 'AC_AUTH_ALLOW_DEMO'
              value: authMode == 'demo' ? '1' : '0'
            }
            // '1' only when the authConfig below is really being created. Deriving it
            // from `authMode` instead would let the claim and the network disagree,
            // which is the whole failure this flag exists to stop.
            {
              name: 'AC_AUTH_TRUSTED_INGRESS'
              value: platformAuth ? '1' : '0'
            }
            // Whether the ingress below actually has a login a person can complete, from
            // the same expression that decides whether it gets a secret at all. Without
            // this the container inferred the answer from its own default sign-in URL,
            // which is present in both postures — so a token-validation-only deployment
            // advertised a Sign in button whose first hop is a 401. The application reads
            // an unset value as "nobody said" and keeps inferring, so adding this does not
            // change what any already-running revision does.
            {
              name: 'AC_AUTH_BROWSER_SIGN_IN'
              value: browserSignIn ? '1' : '0'
            }
            {
              name: 'AC_AUTH_TENANT_ID'
              value: authTenantId
            }
            {
              name: 'AC_AUTH_AUDIENCE'
              value: authAudience
            }
            // Shared estate, addressed by endpoint and reached with the identity above.
            {
              name: 'FOUNDRY_PROJECT_ENDPOINT'
              value: foundryProjectEndpoint
            }
            {
              name: 'AZURE_OPENAI_ENDPOINT'
              value: openAiEndpoint
            }
            {
              name: 'COSMOS_ENDPOINT'
              value: cosmosEndpoint
            }
            {
              name: 'SEARCH_ENDPOINT'
              value: searchEndpoint
            }
            // Application objects this solution owns inside it.
            {
              name: 'COSMOS_DATABASE'
              value: 'ac-shopping'
            }
            {
              name: 'SEARCH_CATALOG_INDEX'
              value: 'ac-shopping-catalog-idx'
            }
            // Catalogue facts and review text are separate corpora with different trust
            // levels: a review is attacker-controlled text, which is why the review
            // injection guardrail exists.
            {
              name: 'SEARCH_REVIEWS_INDEX'
              value: 'ac-shopping-reviews-idx'
            }
            {
              name: 'AC_MODEL_DEPLOYMENT'
              value: modelDeployment
            }
            {
              name: 'AC_EMBEDDING_DEPLOYMENT'
              value: embeddingDeployment
            }
            {
              name: 'AC_SHOPPING_MULTI_AGENT'
              value: multiAgent
            }
            {
              name: 'AC_DECISION_ENABLED'
              value: decisionEnabled
            }
            {
              name: 'AC_DECISION_ENDPOINT'
              value: decisionEndpoint
            }
            {
              name: 'AC_DECISION_DEPLOYMENT'
              value: decisionDeployment
            }
            {
              name: 'AC_DECISION_RUBRIC'
              value: decisionRubric
            }
            {
              name: 'AC_DECISION_MAX_CALLS'
              value: decisionMaxCalls
            }
            {
              name: 'AC_DECISION_MIN_PROBABILITY'
              value: decisionMinProbability
            }
            {
              name: 'AC_DECISION_MIN_MARGIN'
              value: decisionMinMargin
            }
            {
              name: 'AC_DECISION_GUARDRAILS_MODE'
              value: decisionGuardrailsMode
            }
            {
              name: 'AC_REQUEST_TIMEOUT_S'
              value: requestTimeoutS
            }
            // The payment rail. `simulated` unless the azd environment says otherwise; the
            // vault, organization and signer are names, never values. See src/*/payments/.
            {
              name: 'AC_PAYMENT_PROVIDER'
              value: paymentProvider
            }
            {
              name: 'AC_PAYMENT_KEY_VAULT_URL'
              value: paymentKeyVaultUrl
            }
            {
              name: 'AC_VISA_ORG_ID'
              value: visaOrgId
            }
            {
              name: 'AC_VISA_SIGNER_KEY_NAME'
              value: visaSignerKeyName
            }
            {
              name: 'AC_PAYMENT_MERCHANT_URL'
              // Empty: this app's own public address, which serves the shop's pages.
              value: empty(paymentMerchantUrl) ? 'https://${apiServiceName}.${containerEnv.properties.defaultDomain}' : paymentMerchantUrl
            }
            {
              name: 'AZURE_CLIENT_ID'
              value: identity.properties.clientId
            }
            {
              name: 'AC_API_HOST'
              value: '0.0.0.0'
            }
            {
              name: 'AC_API_PORT'
              value: '8080'
            }
          ]
          probes: [
            {
              type: 'Readiness'
              // /api/health, not the TCP port: a uvicorn process that is listening but
              // failed to build the agent still accepts connections. This route knows
              // the difference, and it is where a name collision surfaces.
              httpGet: {
                path: '/api/health'
                port: 8080
              }
              initialDelaySeconds: 10
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        // Scales to zero by default. This is a demo surface, and a cold start on the first
        // request is a better trade than paying for an idle replica overnight.
        //
        // It is a parameter rather than a constant because the deployed app is not at zero:
        // it was set warm out of band, and a template that cannot say so turns "apply this
        // reviewed configuration" into "and also scale the app down", which is the kind of
        // change a what-if is run to find.
        minReplicas: minReplicas
        maxReplicas: 3
      }
    }
  }
}

// The ingress contract that `AC_AUTH_MODE=platform` asserts. Without this resource the
// container is reachable directly and `x-ms-client-principal-id` is just a header a
// client typed; with it, the platform strips inbound copies and re-injects its own only
// after validating a token. That re-injection is the contract, and it holds in both of
// the postures below — what differs is whether a caller with no token is turned away at
// the door or merely arrives with no principal attached.
//
// Two postures, and which one is built is decided by whether a client secret was
// supplied — see `browserSignIn`.
//
// Without one this is token validation only: every request arrives holding a token or is
// answered 401 at the ingress. That is the API-only posture, and it is correct for a
// caller that is another program.
//
// With one the ingress also hosts a sign-in a person can complete, and then
// `unauthenticatedClientAction` has to be `AllowAnonymous` — not as a relaxation, but
// because the alternative is incoherent. `Return401` is enforced before anything is
// served, including the HTML and JavaScript of the UI itself, so a browser arriving
// without a token would be refused the very page whose job is to send it to the login.
// Anonymous *reach* is not anonymous *access*: every `/api` route except health and
// `/api/auth` resolves an identity inside the container and refuses without one, which
// is what actually protects a shopper's cart and orders. The platform decides who may
// enter the building; the application still checks the room.
//
// Created only when there is a client id to create it with — see `platformAuth`. Asking
// for `platform` without one therefore fails loudly at container start rather than
// quietly at the trust boundary.
resource apiAuth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = if (platformAuth) {
  parent: api
  name: 'current'
  properties: {
    platform: {
      enabled: true
    }
    globalValidation: browserSignIn
      ? {
          unauthenticatedClientAction: 'AllowAnonymous'
          // Which provider `/.auth/login` hands an unauthenticated caller to. With one
          // provider configured this is not a choice so much as the name of the only
          // door, but it has to be stated or the platform has nowhere to send anybody.
          redirectToProvider: 'azureactivedirectory'
        }
      : {
          unauthenticatedClientAction: 'Return401'
        }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        // `clientSecretSettingName` names the Container App secret above rather than
        // carrying a value, so the secret is not in this template, in the revision's
        // configuration, or in any `what-if` output.
        registration: union(
          {
            clientId: authClientId
            openIdIssuer: '${environment().authentication.loginEndpoint}${authTenantId}/v2.0'
          },
          browserSignIn ? { clientSecretSettingName: 'easyauth-client-secret' } : {}
        )
        validation: {
          // Named explicitly. Left empty, every token this tenant issued for any other
          // application also passes, which is the same defect `AC_AUTH_AUDIENCE` exists
          // to close in `bearer` mode.
          //
          // Both forms, and both are needed once a browser is signing in: a token
          // requested for this API carries `api://<client id>`, while the id token the
          // sign-in itself returns carries the bare client id. Listing only the first
          // is how a login that completes successfully still ends at a 401.
          allowedAudiences: browserSignIn
            ? [
                empty(authAudience) ? 'api://${authClientId}' : authAudience
                authClientId
              ]
            : [
                empty(authAudience) ? 'api://${authClientId}' : authAudience
              ]
          // Audience says which API a token was for; this says which application was
          // given it. Without it any client in the tenant that can obtain a token for
          // this audience is accepted, which is a wider door than anyone intended.
          defaultAuthorizationPolicy: {
            allowedApplications: allowedClients
          }
        }
      }
    }
  }
}

@description('Login server of the registry azd pushes the API image to.')
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = registry.properties.loginServer

@description('Resource id of the Container Apps environment.')
output AZURE_CONTAINER_APPS_ENVIRONMENT_ID string = containerEnv.id

@description('Public URL of the API and UI.')
output AC_SHOPPING_API_URI string = 'https://${api.properties.configuration.ingress.fqdn}'

@description('Principal id of the solution identity. Pass this to scripts/grant_roles.sh; the data-plane grants on Cosmos, AI Search and Foundry are deliberately not made by this template.')
output AC_SHOPPING_IDENTITY_PRINCIPAL_ID string = identity.properties.principalId
