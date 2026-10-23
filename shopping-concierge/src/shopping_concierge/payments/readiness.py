"""What the payment rail can and cannot do right now, by name, never by value.

Two levels, because they cost different things:

* :func:`summary` is computed from configuration and code, plus the last :func:`observe`
  result when there is one. It is cheap enough to publish on every ``/api/config`` read, and
  it is what the UI shows under *Payment rail*.
* :func:`probe` looks at the vault (secret *names* only), the signer key's public half and
  Visa's published encryption key. :func:`observe` runs it once, in the background, when an
  API process with a configured vault starts, so that what ``/api/config`` reports about the
  vault was seen by *this deployment's* identity rather than assumed from its settings.

Each prerequisite says who can satisfy it — ``engineering``, ``deployment``, ``visa`` or
``customer`` — and its state: ``ok``, ``missing``, ``unverified`` (required and not
established from the evidence available, which is not the same as absent), ``invalid``,
``not_checked`` or ``unreachable``. Engineering this build has not finished is listed as
engineering, not as something Visa owes, and is never used to infer the state of anything
Visa owns: a Visa setting this build cannot observe stays ``unverified`` whatever our own
code can or cannot do yet.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import contract
from .assurance import ceremony_verifier_written
from .settings import SIMULATED, VISA_SANDBOX, payment_settings
from .token import CLAIMS, REQUIRED, VIC

#: The last :func:`observe` result: names and outcomes only. ``None`` until one has run.
_observed: dict[str, Any] | None = None


def _item(name: str, state: str, owner: str, detail: str) -> dict[str, str]:
    return {"name": name, "state": state, "owner": owner, "detail": detail}


def _observed_states() -> dict[str, str]:
    """Prerequisite states that the last probe actually saw, by prerequisite name."""
    seen = _observed or {}
    vault = seen.get("vault") or {}
    out: dict[str, str] = {}
    if vault:
        out["key_vault"] = "ok" if vault.get("reachable") else "unreachable"
    if vault.get("reachable"):
        out["signer_key"] = "ok" if (seen.get("signer") or {}).get("present") else "missing"
        out["visa_project_credentials"] = "missing" if vault.get("visa_bundle_missing_for_vic") else "ok"
        present = set(vault.get("processor_secrets_present") or [])
        loads = (seen.get("processor") or {}).get("loads")
        # Present is not enough: "ok" means they loaded and parsed with this deployment's
        # identity. It still says nothing about what the merchant account is enabled for.
        out["processor_credentials"] = "ok" if len(present) == 3 and loads else (
            "invalid" if len(present) == 3 and loads is False else "missing")
    jwks = seen.get("visa_jwks") or {}
    if jwks:
        out["visa_encryption_key"] = "ok" if jwks.get("valid") else "invalid"
    return out


def summary() -> dict[str, Any]:
    from .. import identity
    from .provider import CREDENTIAL_FORMAT_PINNED, PURCHASE_TOOLS

    ps = payment_settings()
    pins = contract.pins()
    pinned = all(t in pins for t in PURCHASE_TOOLS)
    prerequisites = [
        _item("verified_sign_in", "ok" if identity.verifies_identity() else "missing", "deployment",
              "Real payment needs a signed-in customer; demo identities are refused."),
        _item("key_vault", "ok" if ps.key_vault_url else "missing", "deployment",
              "Where the signer key and the organization's credentials are kept."),
        _item("customer_organization", "ok" if ps.visa_org_id else "missing", "deployment",
              "The customer organization this deployment serves."),
        _item("signer_key", "ok" if ps.signer_key_name else "missing", "engineering",
              "Our RS256 signing key, generated in Key Vault."),
        _item("signer_registration", "unverified", "visa",
              "Visa registers the signer's public key under the project's MLE Key-ID."),
        _item("visa_project_credentials", "not_checked", "visa",
              "The VIC project's MLE Key-ID, API key pair, MLE material and client/app ids."),
        _item("tool_schemas_pinned", "ok" if pinned else "missing", "engineering",
              "Visa's tool schemas, observed by authenticated discovery and reviewed. Needs Visa's credentials first."),
        _item("credential_reader", "ok" if CREDENTIAL_FORMAT_PINNED else "missing", "engineering",
              "Reading an issued network token, written against an observed get-transaction-credentials answer."),
        _item("consumer_authentication", "unverified", "visa",
              "Visa's passkey experience for consumers: the application's ICC/VPP settings, which Visa issues. "
              "This deployment has no setting for them and cannot observe them, so neither present nor absent "
              "is established."),
        _item("ceremony_verifier", "ok" if ceremony_verifier_written() else "missing", "engineering",
              "Our verifier for the ceremony's result, binding it to the hold. The intake endpoint exists and "
              "refuses every result; the verifier is not written, because no result has been observed to "
              "write it against."),
        _item("reversal_reporting", "missing", "engineering",
              "Reporting a reversal to Visa. What confirmations expects for one has not been observed, so a "
              "reversal is recorded and its report owed."),
        _item("owed_report_delivery", "unverified", "engineering",
              "Delivering an outcome report that provably never left: manual, owner-checked, one attempt, and "
              "refused for any report whose delivery is uncertain. Built and tested offline only; it sends "
              "nothing until Visa's report schema is observed and pinned, and nothing runs it on a timer."),
        _item("processor_credentials", "not_checked", "engineering",
              "The existing Cybersource sandbox credentials, held in Key Vault; ok means they load here."),
        _item("visa_encryption_key", "not_checked", "visa",
              "Visa's published token-encryption key, fetched and validated."),
        _item("vic_to_smartpay", "unverified", "visa",
              "Not yet shown: a VIC-issued sandbox credential authorizing through this merchant's Smartpay configuration."),
    ]
    # What this deployment's own identity saw replaces what configuration implies. Only for
    # a provider that would use it; a probe of a vault the settings no longer name is stale.
    seen = _observed_states() if _observed and _observed.get("vault_url") == ps.key_vault_url else {}
    for item in prerequisites:
        if item["name"] in seen:
            item["state"] = seen[item["name"]]
    blocked = [p["name"] for p in prerequisites if p["state"] != "ok"]
    return {
        "provider": ps.provider,
        "simulated": ps.provider == SIMULATED,
        "visa_sandbox": {
            "implemented": True,
            "selected": ps.provider == VISA_SANDBOX,
            "ready": not blocked and not ps.problems(),
            "settings_problems": ps.problems(),
            "prerequisites": prerequisites,
            "blocked_by": blocked,
            # When the deployment last looked, or None: then every vault-backed state above
            # is what the configuration claims, not what was seen.
            "observed_at": (_observed or {}).get("observed_at") if seen else None,
        },
    }


async def observe() -> dict[str, Any]:
    """Run :func:`probe` once and keep its names-and-outcomes result for :func:`summary`."""
    global _observed
    ps = payment_settings()
    try:
        result = await probe()
    except Exception as exc:  # noqa: BLE001 - recorded as an outcome, never raised at startup
        result = {"error": type(exc).__name__}
    result.pop("summary", None)
    result["vault_url"] = ps.key_vault_url
    result["observed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _observed = result
    return result


def reset_observed() -> None:
    """Forget the last observation. Test-support only."""
    global _observed
    _observed = None


async def probe(*, transport: Any = None, jwks_transport: Any = None) -> dict[str, Any]:
    """Look at the vault, the signer and Visa's key. Names and outcomes only."""
    from .jwks import JwksError, encryption_key
    from .keyvault import KeyVaultClient, VaultError
    from .processor import VAULT_SECRETS, CredentialError, load_vault

    ps = payment_settings()
    result: dict[str, Any] = {"summary": summary()}
    if ps.key_vault_url:
        vault = KeyVaultClient(ps.key_vault_url, transport=transport)
        try:
            names = await vault.names()
            org = ps.visa_org_id
            result["vault"] = {
                "reachable": True,
                "visa_bundle_present": sorted(n for n in CLAIMS if f"visa-{org}-{n}" in names) if org else [],
                "visa_bundle_missing_for_vic": sorted(n for n in REQUIRED[VIC] if f"visa-{org}-{n}" not in names) if org else list(REQUIRED[VIC]),
                "consumer_key_present": bool(org) and f"visa-{org}-consumer-key" in names,
                "processor_secrets_present": [n for n in VAULT_SECRETS if n in names],
            }
            if all(n in names for n in VAULT_SECRETS):
                # Loaded and parsed, then dropped: only whether that worked is kept.
                try:
                    await load_vault(vault)
                    result["processor"] = {"loads": True}
                except Exception as exc:  # noqa: BLE001 - an outcome, never raised at startup
                    known = isinstance(exc, (CredentialError, VaultError))
                    result["processor"] = {"loads": False, "error": str(exc) if known else type(exc).__name__}
            if ps.signer_key_name:
                kid, public = await vault.public_key(ps.signer_key_name)
                from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
                import hashlib

                spki = public.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
                result["signer"] = {
                    "present": True, "key_size": public.key_size,
                    "public_key_sha256": hashlib.sha256(spki).hexdigest(),
                    "version": kid.rsplit("/", 1)[-1],
                }
        except VaultError as exc:
            result["vault"] = {"reachable": False, "error": str(exc)}
        finally:
            await vault.aclose()
    try:
        key = await encryption_key(expected_kid=ps.jwks_kid, pinned_sha256=ps.jwks_cert_sha256,
                                   transport=jwks_transport, use_cache=False)
        result["visa_jwks"] = {"valid": True, "kid": key.kid, "cert_sha256": key.cert_sha256,
                               "not_after": key.not_after.isoformat()}
    except JwksError as exc:
        result["visa_jwks"] = {"valid": False, "error": str(exc)}
    return result
