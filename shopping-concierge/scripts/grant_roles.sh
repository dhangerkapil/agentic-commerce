#!/usr/bin/env bash
# Grant this solution's identity the data-plane access its code actually uses.
#
#   bash scripts/grant_roles.sh --principal <guid>            # DRY RUN — prints, changes nothing
#   bash scripts/grant_roles.sh --principal <guid> --apply    # actually assigns
#
# The principal id is the `AC_SHOPPING_IDENTITY_PRINCIPAL_ID` output of `infra/main.bicep`:
#
#   azd env get-values | grep AC_SHOPPING_IDENTITY_PRINCIPAL_ID
#
# ## Why these grants are not in the Bicep
#
# `infra/main.bicep` creates the compute and makes exactly one role assignment: AcrPull,
# scoped to the registry it created itself. Everything below is a data-plane grant on a
# resource in a SHARED resource group that this project did not create and does not own.
#
# Making those from a template that anyone can run is a privilege escalation with a
# deployment's name on it: `azd up` would silently widen access to other teams' data
# every time someone ran it, and the only record would be a deployment history nobody
# reads. Done here instead, they appear in a shell history, one scope at a time, and the
# default is to print rather than to act.
#
# ## Dry run is the default on purpose
#
# This is the one script in the solution that changes a shared estate. It requires
# `--apply` to do anything, so that a mistyped principal id costs a re-read rather than
# a grant to the wrong identity. A wrong grant is not self-correcting: nothing fails,
# nobody is notified, and the access simply exists.
#
# ## Four things here are load-bearing and none is obvious from an error message
#
#   1. MSYS_NO_PATHCONV=1. Git Bash rewrites any argument that looks like a Unix path,
#      so --scope "/subscriptions/..." arrives as "C:/Program Files/Git/subscriptions/..."
#      and az fails with (MissingSubscription) — which says nothing about paths.
#
#   2. Model inference is granted on the ACCOUNT, not the project. A project-scoped
#      grant leaves every chat completion returning 401 while the portal shows the
#      deployments perfectly well.
#
#      This one grant is in tension with published guidance, which says not to assign
#      roles beginning with `Cognitive Services` for Foundry scenarios. The tension is
#      real and is resolved in favour of the 401: the model deployments here live on a
#      shared account that predates this project, and inference against them is
#      authorised at account scope. Revisit if the deployments ever move under the
#      project.
#
#   3. Cosmos data-plane access is NOT ARM RBAC. Control-plane "Contributor" grants
#      exactly zero ability to read a document. It is a separate assignment system
#      reached through `az cosmosdb sql role assignment`, and `az role assignment list`
#      can neither see nor create one.
#
#   4. The Foundry data-plane role is named differently in different tenants — `Foundry
#      User` in some, `Azure AI User` in others. Both are tried, and a failure to find
#      either is reported as a missing role rather than swallowed.
#
# ## What is deliberately NOT granted
#
# **Application Insights.** Telemetry is ingested with the connection string, so no role
# is needed.
#
# **Azure AI Search.** This is the one worth explaining, because the solution carries
# index names in its namespace. No code path queries Search; the catalogue is in-process,
# and `search_enabled` is computed and read by nothing.
#
# This paragraph used to add "and the deployment does pass `SEARCH_ENDPOINT` into the
# container", which was true and was the strongest argument for granting the role. It is
# no longer true: the search endpoint and the index names have been deleted from the
# agent `env:` block in `azure.yaml`, and the index names and `search_enabled` have been
# deleted from the health payload. They were set, and published, and read by nothing.
# See F20, F21 and F22.
#
# Granting `Search Index Data Reader` today would be access that nothing uses, on a
# service that already carries other workloads' indexes. The first version of this script
# granted it anyway, on the reasoning that the names were there so the role must be
# needed — which is how least privilege erodes: not by a decision, but by pattern-matching
# a config value to a role. Add it here on the day a tool actually issues a query.
#
# **Foundry Agent Consumer.** The smallest Foundry role is not `Foundry User`, it is
# `Foundry Agent Consumer`: agent-endpoint interaction and nothing else, assignable at
# project scope or at the scope of a single agent. It is the correct role for a principal
# whose only business is calling a deployed agent.
#
# This identity is not that principal, so narrowing to it would be a downgrade in
# function rather than in privilege. The API container builds its `Concierge` in-process
# and reaches the model through the project endpoint — a data-plane action Agent Consumer
# does not cover — and the result would be a 403 at first invocation rather than at
# deploy. The Foundry role table lists `Foundry User` as the least-privilege role for
# "build agents with pre-deployed models", which is exactly this workload.
#
# Assign `Foundry Agent Consumer`, scoped to the single agent rather than the project, on
# the day something outside this solution calls `shopping-concierge-agent`'s Responses
# endpoint. Nothing does today: the UI's path never leaves the API process.
#
# ## Status
#
# EXECUTED. Run with --apply against the identity `azd provision` created for this
# solution, after a dry run listing the same three grants. Each was then read back with
# `az role assignment list` rather than trusted from this script's own output: the Cosmos
# grant is scoped to `/dbs/ac-shopping` and is one of only a handful of database-scoped
# data-plane assignments in that account. Every pre-existing one is account-scoped —
# which is the state this scoping exists in order not to add to.
#
# The grants are for the deployed identity, which does not exist until `azd provision`
# has run. That is why they come last, and why a first deploy serves `/api/health` and
# fails everything needing data until they land. See `docs/09-deployment.md`.

set -euo pipefail
export MSYS_NO_PATHCONV=1

SOLUTION="shopping"
DATABASE="${COSMOS_DATABASE:-ac-shopping}"

PRINCIPAL=""
APPLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --principal) PRINCIPAL="${2:?--principal needs a value}"; shift 2 ;;
    --apply)     APPLY=1; shift ;;
    -h|--help)   sed -n '2,50p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ -n "$PRINCIPAL" ] || { echo "error: --principal <guid> is required." >&2; exit 2; }

# ---------------------------------------------------------------------------------
# Scopes, derived from the environment rather than written down.
#
# Every name below comes from an endpoint or an id that is already configured. Nothing
# in this file names a resource, which is both a privacy property of the deliverable and
# the only way this script stays correct when it is pointed at a different estate.
# ---------------------------------------------------------------------------------
SUB="${AZURE_SUBSCRIPTION_ID:?source the root .env first}"
RG="${AZURE_RESOURCE_GROUP:?source the root .env first}"
RG_SCOPE="/subscriptions/$SUB/resourceGroups/$RG"
# The Cosmos account may live in a different group from the Foundry account; when it
# does, COSMOS_RESOURCE_GROUP names it. Unset, both are read from AZURE_RESOURCE_GROUP.
COSMOS_RG="${COSMOS_RESOURCE_GROUP:-$RG}"
COSMOS_RG_SCOPE="/subscriptions/$SUB/resourceGroups/$COSMOS_RG"

host_of() {  # host_of <url> -> the first dns label
  printf '%s' "${1#*://}" | cut -d/ -f1 | cut -d: -f1 | cut -d. -f1
}

OPENAI_NAME="$(host_of "${AZURE_OPENAI_ENDPOINT:?AZURE_OPENAI_ENDPOINT is not set}")"
COSMOS_NAME="${COSMOS_ACCOUNT:-$(host_of "${COSMOS_ENDPOINT:?COSMOS_ENDPOINT is not set}")}"

# The project endpoint is `https://<account>.services.ai.azure.com/api/projects/<project>`.
# The account segment is not always the same string as the OpenAI endpoint's, so it is
# taken from here rather than assumed.
#
# The trailing slash is stripped first. Both spellings of the endpoint are in use in the
# wild, and without this the project name parses as the empty string — which would build
# a scope ending in `/projects/` and produce an az error about a malformed resource id,
# several steps away from the .env line that caused it.
PROJECT_URL="${FOUNDRY_PROJECT_ENDPOINT:?FOUNDRY_PROJECT_ENDPOINT is not set}"
PROJECT_URL="${PROJECT_URL%/}"
FOUNDRY_ACCOUNT="$(host_of "$PROJECT_URL")"
PROJECT_NAME="${PROJECT_URL##*/}"

# The shape is asserted positively, against `/projects/`, rather than by checking that
# the last path segment is non-empty and unlike the whole string. A bare account endpoint
# with no path at all passes that negative test: `${url##*/}` on `https://host` returns
# `host`, because the last slash in the string is the one in `https://`. The scope then
# ends `/projects/host.services.ai.azure.com` and is handed to az, which reports a
# malformed resource id and names neither this script nor the variable that caused it.
case "$PROJECT_URL" in
  */projects/?*) : ;;
  *) echo "error: FOUNDRY_PROJECT_ENDPOINT must end in /api/projects/<name>." >&2; exit 2 ;;
esac

OPENAI_SCOPE="$RG_SCOPE/providers/Microsoft.CognitiveServices/accounts/$OPENAI_NAME"
FOUNDRY_ACCOUNT_SCOPE="$RG_SCOPE/providers/Microsoft.CognitiveServices/accounts/$FOUNDRY_ACCOUNT"
PROJECT_SCOPE="$FOUNDRY_ACCOUNT_SCOPE/projects/$PROJECT_NAME"

# Cosmos data-plane, scoped to THIS SOLUTION'S DATABASE rather than the account. The
# account holds the other solution's data and the root application's; an account-scoped
# data role would reach all of it, which is the difference between sharing an account
# and sharing a dataset.
COSMOS_DB_SCOPE="$COSMOS_RG_SCOPE/providers/Microsoft.DocumentDB/databaseAccounts/$COSMOS_NAME/dbs/$DATABASE"
COSMOS_DATA_CONTRIBUTOR="$COSMOS_RG_SCOPE/providers/Microsoft.DocumentDB/databaseAccounts/$COSMOS_NAME/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"

echo "solution   : $SOLUTION"
echo "principal  : $PRINCIPAL"
echo "database   : $DATABASE"
echo "mode       : $([ "$APPLY" = 1 ] && echo APPLY || echo 'DRY RUN (pass --apply to assign)')"
echo

assign() {  # assign <role> <scope> <why>
  local role="$1" scope="$2" why="$3" err
  if [ "$APPLY" != 1 ]; then
    # The scope is printed, not just the role. A dry run that shows only role names
    # cannot catch the mistake it exists to catch: the roles are right in every version
    # of this that is wrong, and it is the scope that was derived from an endpoint and
    # might have parsed into something unintended.
    printf '  would grant %s\n      why   %s\n      scope %s\n' "$role" "$why" "$scope"
    return
  fi
  # stderr is captured rather than discarded, and the cases are told apart. A script
  # that prints one reassuring line for every kind of failure is how a missing grant
  # survives for weeks and then surfaces as a 403 from inside a container.
  if err=$(az role assignment create --role "$role" --assignee-object-id "$PRINCIPAL" \
             --assignee-principal-type ServicePrincipal --scope "$scope" -o none 2>&1); then
    echo "  + $role"
    return 0
  fi
  case "$err" in
    *"already exists"*|*RoleAssignmentExists*) echo "  = $role (already assigned)"; return 0 ;;
    *"doesn't exist"*|*"does not exist"*)      echo "  ! $role — NO SUCH ROLE in this tenant"; return 1 ;;
    *AuthorizationFailed*)                     echo "  ! $role — you lack rights to assign it"; return 1 ;;
    *) echo "  ! $role — $(printf '%s' "$err" | head -1)"; return 1 ;;
  esac
}

# Failures are counted, not fatal. Aborting on the first one would leave the operator
# with a partial grant set and no list of what is still missing — and the next run would
# report the already-assigned ones as "=" and stop in the same place. Every scope is
# attempted, and the exit code at the bottom reflects whether all of them worked.
FAILED=0

echo "== model inference =="
# Account scope, not project scope. See note 2 in the header.
assign "Cognitive Services OpenAI User" "$OPENAI_SCOPE" \
       "chat completions and embeddings against the shared account" || FAILED=$((FAILED + 1))

echo
echo "== Foundry project data plane =="
# Two names for one role, depending on the tenant. Tried in order; if neither exists the
# assign() above has already said so rather than reporting success.
if ! assign "Foundry User" "$PROJECT_SCOPE" "inference and agent data-plane calls against the project"; then
  echo "  retrying under the other name this role goes by"
  assign "Azure AI User" "$PROJECT_SCOPE" "inference and agent data-plane calls against the project" \
    || FAILED=$((FAILED + 1))
fi

echo "  - Foundry Agent Consumer is NOT granted. It is the smaller role, but it covers"
echo "    agent-endpoint calls only, and this identity reaches the model through the"
echo "    project endpoint. Grant it, scoped to one agent, when an outside caller"
echo "    appears. See the header."

echo
echo "== Foundry memory store =="
# `ac-shopping-memory` is created and read through the project data plane, which the
# `Foundry User` grant above already covers. Its *extraction* work does not go through
# that plane: the summary and the shopper profile it maintains after each turn are
# model calls the platform makes on this identity's behalf, and those need `Cognitive
# Services OpenAI User` on the account hosting the deployments.
#
# Usually that is the grant already made under "model inference", because an
# account-scoped assignment inherits to the project beneath it. Usually is not always.
# The two account names are derived from different variables — `AZURE_OPENAI_ENDPOINT`
# and `FOUNDRY_PROJECT_ENDPOINT` — and an estate where they disagree is exactly the
# one where assuming they agree is silent: the store is created, `azd ai` reports it
# healthy, every retrieval returns nothing, and the agent behaves like a system with
# no memory rather than one with a missing role.
if [ "$FOUNDRY_ACCOUNT_SCOPE" = "$OPENAI_SCOPE" ]; then
  echo "  = Cognitive Services OpenAI User (already granted above — the Foundry"
  echo "    account and the Azure OpenAI endpoint resolve to the same account here,"
  echo "    and an account-scoped assignment covers the project beneath it)"
else
  assign "Cognitive Services OpenAI User" "$FOUNDRY_ACCOUNT_SCOPE" \
         "memory-store summarisation and embedding on the Foundry account" \
    || FAILED=$((FAILED + 1))
fi

echo
echo "== Microsoft-Decision-1 (a Foundry Model, not an OpenAI one) =="
# Decision-1 is called on the Foundry resource itself, /providers/microsoft/v1/systemone.
# Neither grant above reaches it: Cognitive Services OpenAI User covers OpenAI models only,
# and Foundry User is scoped to the project. Without this every Decision call fails
# `401 Principal does not have access to API/Operation`, and a Decision-enabled turn stops
# at routing. Microsoft Learn's keyless-authentication guide for Foundry Models names
# Cognitive Services User on the Foundry resource. Made only when Decision-1 is enabled.
case "$(printf '%s' "${AC_DECISION_ENABLED:-0}" | tr '[:upper:]' '[:lower:]')" in
  1|true|yes|on)
    assign "Cognitive Services User" "$FOUNDRY_ACCOUNT_SCOPE" \
           "Microsoft-Decision-1 calls on the Foundry resource" \
      || FAILED=$((FAILED + 1))
    ;;
  *)
    echo "  - no grant. AC_DECISION_ENABLED is off, so nothing calls the Decision API."
    ;;
esac

echo
echo "== Azure AI Search =="
# Printed rather than silently absent. An operator who knows the solution reserves index
# names will look for this grant, and "it is missing" and "it was decided against" are
# very different answers to arrive at on your own.
echo "  - no grant. The index names are reserved but nothing queries Search; the"
echo "    catalogue is in-process. Granting a read role would be unused access on a"
echo "    service that carries other workloads' indexes. See the header."

echo
echo "== Cosmos SQL data plane (a separate system from ARM RBAC — see note 3) =="
if [ "$APPLY" != 1 ]; then
  printf '  would grant %s\n      why   %s\n      scope %s\n' \
         "Cosmos DB Built-in Data Contributor" \
         "read and write inside the '$DATABASE' database only" "$COSMOS_DB_SCOPE"
else
  # The assignment name is derived rather than random, so re-running this script is an
  # idempotent PUT instead of a second assignment for the same principal. Three scripts
  # granting the same role three ways is how an account ends up with twelve assignments
  # for five principals.
  ASSIGNMENT_ID="$(printf '%s' "$PRINCIPAL-$DATABASE" | sha1sum | cut -c1-8)"
  ASSIGNMENT_ID="00000000-0000-0000-0000-0000${ASSIGNMENT_ID}"
  if err=$(az cosmosdb sql role assignment create \
             --account-name "$COSMOS_NAME" --resource-group "$COSMOS_RG" \
             --role-assignment-id "$ASSIGNMENT_ID" \
             --role-definition-id "$COSMOS_DATA_CONTRIBUTOR" \
             --principal-id "$PRINCIPAL" \
             --scope "$COSMOS_DB_SCOPE" -o none 2>&1); then
    echo "  + Cosmos DB Built-in Data Contributor on /dbs/$DATABASE"
  else
    case "$err" in
      *"already exists"*|*Conflict*) echo "  = Cosmos data contributor (already assigned)" ;;
      *) echo "  ! Cosmos data contributor — $(printf '%s' "$err" | head -1)"; FAILED=$((FAILED + 1)) ;;
    esac
  fi
fi

echo
if [ "$APPLY" != 1 ]; then
  echo "Nothing was changed. Re-run with --apply to assign the grants above."
  exit 0
fi

if [ "$FAILED" -gt 0 ]; then
  # Non-zero, so that a caller chaining this into a deploy stops here. A partial grant
  # set fails later, from inside a container, as a 403 with no mention of this script.
  echo "$FAILED grant(s) did NOT succeed. The identity is not fully provisioned."
  exit 1
fi

echo "Done. Verify with:"
echo "  az role assignment list --assignee $PRINCIPAL --all -o table"
echo "  az cosmosdb sql role assignment list --account-name $COSMOS_NAME --resource-group $RG -o table"
echo
echo "Cosmos data-plane assignments do NOT appear in the first command. That is the"
echo "system difference in note 3, not a failed grant."
