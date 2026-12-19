#!/usr/bin/env bash
# Create the customer organization's payment vault, its MCP signing key and consumer-id key,
# load the existing Cybersource sandbox credentials into it, and grant each API identity
# read-and-sign on it.
#
#   bash scripts/provision_payment_vault.sh --vault <name> --resource-group <rg> \
#        --location <region> --org <org-id> --grant <principal-id> [--grant <principal-id>] \
#        [--processor-folder <dir>] [--public-key-out <file.pem>]          # DRY RUN
#   ... the same arguments ... --apply                                    # does it
#
# ## Why one vault for both applications
#
# An engineering choice, not a Visa rule. Visa's credentials belong to the customer
# organization, not to an application, and both applications use the same signing key and
# the same credentials; a second vault would copy those secrets without isolating anything
# inside one organization. Visa has not stated a vault or registration-count requirement.
# The applications stay separate where it matters: each has its
# own identity and is granted only Secrets User and Crypto User here (read a secret, sign
# with the key; never list keys' private halves, never write), and each keeps its own
# payment ledger in its own Cosmos database. Only the signing key is non-exportable; the
# secrets are read into each API's memory for the call that needs them.
#
# ## What it never does
#
# * Print a secret. Every `secret set` runs with `-o none`, because the CLI echoes the value
#   by default. The consumer-id key is generated into a mode-600 temporary file that is
#   removed on exit.
# * Replace anything. The key and every secret are created only when absent; an existing
#   signing key is never rotated by this script, because a rotated key is an unregistered
#   one as far as Visa is concerned.
# * Invent a Visa value. The organization's Visa bundle (`visa-<org>-mle-key-id`, the VIC
#   key pair, MLE material, client and app ids) comes from Visa's project and is loaded by
#   hand when Visa supplies it; this script reports which of those names are present.
#
# ## Network access
#
# The Container Apps environments here are not VNet-integrated, so the vault must accept
# public network access (with RBAC and Entra-only auth). A subscription policy that forces
# `publicNetworkAccess=Disabled` makes the vault unreachable from the apps; the script then
# stops and says so rather than leaving a vault nothing can use. See
# SHARED_AZURE_RESOURCES.md, "Key Vault".
#
# ## Status
#
# See docs/13-visa-prerequisites.md (not published) for where and when this was run, and what it reported.

set -euo pipefail
export MSYS_NO_PATHCONV=1   # or --scope-like arguments arrive rewritten under Git Bash

APPLY=0
VAULT=""
RG=""
LOCATION=""
ORG=""
FOLDER=""
PUBLIC_OUT=""
GRANTS=()

while [ $# -gt 0 ]; do
  case "$1" in
    --apply)            APPLY=1; shift ;;
    --vault)            VAULT="${2:?--vault needs a value}"; shift 2 ;;
    --resource-group)   RG="${2:?--resource-group needs a value}"; shift 2 ;;
    --location)         LOCATION="${2:?--location needs a value}"; shift 2 ;;
    --org)              ORG="${2:?--org needs a value}"; shift 2 ;;
    --grant)            GRANTS+=("${2:?--grant needs a principal id}"); shift 2 ;;
    --processor-folder) FOLDER="${2:?--processor-folder needs a value}"; shift 2 ;;
    --public-key-out)   PUBLIC_OUT="${2:?--public-key-out needs a value}"; shift 2 ;;
    -h|--help)          sed -n '2,46p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ -n "$VAULT" ] && [ -n "$RG" ] && [ -n "$LOCATION" ] && [ -n "$ORG" ] || {
  echo "error: --vault, --resource-group, --location and --org are required" >&2; exit 2; }
printf '%s' "$VAULT" | grep -Eq '^ac-[a-z0-9-]{1,21}$' || {
  echo "refusing: vault '$VAULT' is not an ac- name of at most 24 characters" >&2; exit 2; }
printf '%s' "$ORG" | grep -Eq '^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$' || {
  echo "refusing: org '$ORG' must be lower-case letters, digits and hyphens" >&2; exit 2; }

SIGNER="visa-$ORG-mcp-signer"
CONSUMER="visa-$ORG-consumer-key"
PROCESSOR_SECRETS="cybersource-sandbox-env:cybersource-sandbox.env:utf-8 cybersource-signing-p12:signing.p12:base64 cybersource-response-mle-p12:response-mle.p12:base64"
BUNDLE="mle-key-id vic-api-key vic-api-key-ss mle-server-cert mle-private-key external-client-id external-app-id vts-api-key vts-api-key-ss"

echo "vault      : $VAULT ($RG, $LOCATION)"
echo "org        : $ORG"
echo "signer key : $SIGNER"
echo "grants     : ${#GRANTS[@]} identity(ies)"
echo "processor  : ${FOLDER:-not loading}"
echo "mode       : $([ "$APPLY" = 1 ] && echo APPLY || echo 'DRY RUN (pass --apply to make changes)')"
echo

act() {  # act <description> <az args...>
  local what="$1"; shift
  if [ "$APPLY" != 1 ]; then echo "  would: $what"; return 0; fi
  az "$@" -o none
  echo "  + $what"
}

echo "== vault =="
if az keyvault show --name "$VAULT" --resource-group "$RG" -o none 2>/dev/null; then
  echo "  = exists"
else
  act "create $VAULT (RBAC authorization, public network access, 7-day soft delete)" \
    keyvault create --name "$VAULT" --resource-group "$RG" --location "$LOCATION" \
    --enable-rbac-authorization true --public-network-access Enabled --retention-days 7
fi
if [ "$APPLY" != 1 ] && ! az keyvault show --name "$VAULT" --resource-group "$RG" -o none 2>/dev/null; then
  echo
  echo "Nothing was created. Re-run with --apply."
  exit 0
fi
VAULT_ID="$(az keyvault show --name "$VAULT" --resource-group "$RG" --query id -o tsv | tr -d '\r')"
ACCESS="$(az keyvault show --name "$VAULT" --resource-group "$RG" --query properties.publicNetworkAccess -o tsv | tr -d '\r')"
RBAC="$(az keyvault show --name "$VAULT" --resource-group "$RG" --query properties.enableRbacAuthorization -o tsv | tr -d '\r')"
echo "  publicNetworkAccess=$ACCESS enableRbacAuthorization=$RBAC"
if [ "$ACCESS" != "Enabled" ]; then
  echo "refusing to continue: public network access is '$ACCESS', so no container app here can reach it" >&2
  exit 1
fi
[ "$RBAC" = "true" ] || { echo "refusing to continue: the vault is not in RBAC mode" >&2; exit 1; }

echo
echo "== access =="
ME="$(az ad signed-in-user show --query id -o tsv | tr -d '\r')"
act "Key Vault Administrator for the signed-in operator (to create the key and secrets)" \
  role assignment create --assignee-object-id "$ME" --assignee-principal-type User \
  --role "Key Vault Administrator" --scope "$VAULT_ID"
for principal in "${GRANTS[@]}"; do
  act "Key Vault Secrets User for $principal" role assignment create --assignee-object-id "$principal" \
    --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" --scope "$VAULT_ID"
  act "Key Vault Crypto User for $principal" role assignment create --assignee-object-id "$principal" \
    --assignee-principal-type ServicePrincipal --role "Key Vault Crypto User" --scope "$VAULT_ID"
done

if [ "$APPLY" = 1 ]; then
  # Role assignments take a while to reach the data plane; wait for ours rather than fail.
  for attempt in $(seq 1 30); do
    if az keyvault secret list --vault-name "$VAULT" -o none 2>/dev/null; then break; fi
    [ "$attempt" = 30 ] && { echo "error: operator access never reached the data plane" >&2; exit 1; }
    sleep 10
  done
fi

echo
echo "== signing key =="
if [ "$APPLY" = 1 ] || az keyvault key list --vault-name "$VAULT" -o none 2>/dev/null; then
  if az keyvault key show --vault-name "$VAULT" --name "$SIGNER" -o none 2>/dev/null; then
    echo "  = $SIGNER exists (never rotated here)"
  else
    act "create $SIGNER: RSA-2048, sign/verify only, private half non-exportable" \
      keyvault key create --vault-name "$VAULT" --name "$SIGNER" --kty RSA --size 2048 --ops sign verify
  fi
fi

echo
echo "== consumer-id key =="
if az keyvault secret show --vault-name "$VAULT" --name "$CONSUMER" --query id -o none 2>/dev/null; then
  echo "  = $CONSUMER exists"
elif [ "$APPLY" = 1 ]; then
  TMP="$(mktemp)"
  trap 'rm -f "$TMP"' EXIT
  chmod 600 "$TMP"
  openssl rand -hex 32 | tr -d '\r\n' > "$TMP"
  # `az` is a Windows program under Git Bash and path conversion is off (above), so it is
  # handed the Windows form of the temporary file's path.
  TMP_FOR_AZ="$(cygpath -w "$TMP" 2>/dev/null || printf '%s' "$TMP")"
  act "create $CONSUMER (random 256-bit, generated here, never printed)" \
    keyvault secret set --vault-name "$VAULT" --name "$CONSUMER" --file "$TMP_FOR_AZ" --encoding utf-8
  rm -f "$TMP"
else
  echo "  would: create $CONSUMER (random 256-bit)"
fi

echo
echo "== processor credentials =="
for entry in $PROCESSOR_SECRETS; do
  name="${entry%%:*}"; rest="${entry#*:}"; file="${rest%%:*}"; encoding="${rest#*:}"
  if az keyvault secret show --vault-name "$VAULT" --name "$name" --query id -o none 2>/dev/null; then
    echo "  = $name exists"
  elif [ -n "$FOLDER" ]; then
    [ -f "$FOLDER/$file" ] || { echo "error: $FOLDER/$file is missing" >&2; exit 1; }
    act "load $name from $file ($encoding)" keyvault secret set --vault-name "$VAULT" --name "$name" \
      --file "$FOLDER/$file" --encoding "$encoding"
  else
    echo "  - $name absent (pass --processor-folder to load it)"
  fi
done

echo
echo "== Visa bundle for $ORG (names only; loaded by hand from Visa's project) =="
for item in $BUNDLE; do
  if az keyvault secret show --vault-name "$VAULT" --name "visa-$ORG-$item" --query id -o none 2>/dev/null; then
    echo "  present  visa-$ORG-$item"
  else
    echo "  absent   visa-$ORG-$item"
  fi
done

if az keyvault key show --vault-name "$VAULT" --name "$SIGNER" -o none 2>/dev/null; then
  echo
  echo "== signer public key (for Visa to register under the project's MLE Key-ID) =="
  OUT="${PUBLIC_OUT:-$(mktemp)}"
  rm -f "$OUT"
  az keyvault key download --vault-name "$VAULT" --name "$SIGNER" --encoding PEM \
    --file "$(cygpath -w "$OUT" 2>/dev/null || printf '%s' "$OUT")"
  echo "  version     : $(az keyvault key show --vault-name "$VAULT" --name "$SIGNER" --query key.kid -o tsv | tr -d '\r' | sed 's#.*/##')"
  echo "  spki sha256 : $(openssl pkey -pubin -in "$OUT" -outform DER | openssl dgst -sha256 -r | cut -d' ' -f1)"
  [ -n "$PUBLIC_OUT" ] && echo "  public key  : $PUBLIC_OUT" || rm -f "$OUT"
fi

echo
echo "Set these on each application's azd environment (values are not secrets):"
echo "  azd env set AC_PAYMENT_KEY_VAULT_URL https://$VAULT.vault.azure.net/"
echo "  azd env set AC_VISA_ORG_ID $ORG"
echo "  azd env set AC_VISA_SIGNER_KEY_NAME $SIGNER"
