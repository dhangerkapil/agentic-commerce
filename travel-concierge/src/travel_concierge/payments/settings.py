"""Payment configuration: which rail this process may use, and where its secrets live.

Owned here rather than in ``config.py`` so that this package stays byte-identical in both
applications. Read once per process, frozen, and validated fail-closed: a typo in the
provider name does not quietly become the simulator, and an unexpected Visa origin is not
contacted at all.

Nothing here is secret. Secrets live in Azure Key Vault (or, on a laptop only, in a local
folder) and are named here only by reference.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

SIMULATED = "simulated"
VISA_SANDBOX = "visa_sandbox"
#: What an unrecognised ``AC_PAYMENT_PROVIDER`` resolves to: a provider that refuses
#: every purchase, so the mistake is loud rather than a silent fall-back to simulation.
INVALID = "invalid"
PROVIDERS = (SIMULATED, VISA_SANDBOX)

#: The only Visa MCP origin this code will contact. Production is a separate onboarding
#: and is deliberately not selectable by configuration.
VISA_SANDBOX_BASE_URL = "https://sandbox.mcp.visa.com"
#: Visa's stated maximum token lifetime.
MAX_TOKEN_LIFETIME_S = 3600
#: A token is treated as expired this long before its ``exp``: the public token manager's
#: refresh margin, so a request never leaves with a token about to lapse in flight.
TOKEN_REFRESH_MARGIN_S = 60
#: The shortest lifetime accepted. It must exceed the margin, or a freshly minted token is
#: already "expired" and opens nothing; twice the margin leaves a usable minute.
MIN_TOKEN_LIFETIME_S = 2 * TOKEN_REFRESH_MARGIN_S
if not TOKEN_REFRESH_MARGIN_S < MIN_TOKEN_LIFETIME_S <= MAX_TOKEN_LIFETIME_S:  # pragma: no cover - a constant
    raise RuntimeError("token lifetime bounds are inconsistent with the refresh margin")

_VAULT_URL = re.compile(r"^https://[a-z0-9][a-z0-9-]{1,22}[a-z0-9]\.vault\.azure\.net/?$")
_ORG_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$")
_KEY_NAME = re.compile(r"^[A-Za-z0-9-]{1,127}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return -1


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return -1.0


@dataclass(frozen=True)
class PaymentSettings:
    #: ``simulated`` (default) or ``visa_sandbox``.
    provider_raw: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_PROVIDER", SIMULATED)
    )
    #: ``https://<vault>.vault.azure.net/``: where the signer key and credential bundles are.
    key_vault_url: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_KEY_VAULT_URL", "")
    )
    #: A local credential folder, honoured only when the application runs as ``local``.
    secrets_dir: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_SECRETS_DIR", "")
    )
    visa_base_url: str = field(
        default_factory=lambda: os.environ.get("AC_VISA_MCP_BASE_URL", VISA_SANDBOX_BASE_URL)
    )
    #: The customer organization this deployment serves. Its Visa credentials, signer key
    #: and consumer-id key are named after it. One organization per deployment: Visa
    #: recommends separate credentials, tokens and sessions per organization, and a
    #: process that held two would have to choose between them on something a request
    #: said, which is the shape of a cross-customer mistake.
    visa_org_id: str = field(default_factory=lambda: os.environ.get("AC_VISA_ORG_ID", ""))
    #: The Key Vault key that signs MCP tokens. Generated in the vault; its private half
    #: never leaves it. Visa registers its public half under the MLE Key-ID.
    signer_key_name: str = field(
        default_factory=lambda: os.environ.get("AC_VISA_SIGNER_KEY_NAME", "")
    )
    #: Shorter than Visa's maximum on purpose: the token carries the organization's API
    #: secrets, and its lifetime is the main control over any one token.
    token_lifetime_s: int = field(
        default_factory=lambda: _int("AC_VISA_TOKEN_LIFETIME_S", 900)
    )
    #: Select Visa's encryption key by id when set, instead of taking the first key.
    jwks_kid: str = field(default_factory=lambda: os.environ.get("AC_VISA_JWKS_KID", ""))
    #: Optional certificate pin for that key: an engineering choice, not a Visa
    #: requirement. HTTPS to Visa's origin is already validated against public CAs.
    jwks_cert_sha256: str = field(
        default_factory=lambda: os.environ.get("AC_VISA_JWKS_CERT_SHA256", "").lower()
    )
    #: Client deadline for any one provider call. Visa's MCP layer sets none of its own.
    call_timeout_s: float = field(
        default_factory=lambda: _float("AC_PAYMENT_CALL_TIMEOUT_S", 20.0)
    )
    #: The merchant named in credential requests and processor calls. Purchase data, not
    #: the customer's credential identity.
    merchant_name: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_MERCHANT_NAME", "")
    )
    merchant_url: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_MERCHANT_URL", "")
    )
    merchant_country: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_MERCHANT_COUNTRY", "US")
    )

    @property
    def provider(self) -> str:
        raw = (self.provider_raw or "").strip().lower()
        if not raw:
            return SIMULATED
        return raw if raw in PROVIDERS else INVALID

    def problems(self) -> list[str]:
        """Configuration that cannot be what it claims, by name. Empty if consistent.

        Only checks that values are well-formed; whether the named secrets exist is a
        readiness question, answered by looking at the vault.
        """
        out: list[str] = []
        if self.provider == INVALID:
            out.append("AC_PAYMENT_PROVIDER is not one of: " + ", ".join(PROVIDERS))
        if self.visa_base_url.rstrip("/") != VISA_SANDBOX_BASE_URL:
            out.append("AC_VISA_MCP_BASE_URL is not the Visa sandbox origin")
        if self.key_vault_url and not _VAULT_URL.fullmatch(self.key_vault_url):
            out.append("AC_PAYMENT_KEY_VAULT_URL is not a Key Vault URL")
        if self.visa_org_id and not _ORG_ID.fullmatch(self.visa_org_id):
            out.append("AC_VISA_ORG_ID must be lower-case letters, digits and hyphens")
        if self.signer_key_name and not _KEY_NAME.fullmatch(self.signer_key_name):
            out.append("AC_VISA_SIGNER_KEY_NAME is not a Key Vault key name")
        if not MIN_TOKEN_LIFETIME_S <= self.token_lifetime_s <= MAX_TOKEN_LIFETIME_S:
            out.append(f"AC_VISA_TOKEN_LIFETIME_S must be {MIN_TOKEN_LIFETIME_S} to {MAX_TOKEN_LIFETIME_S}")
        if self.jwks_cert_sha256 and not _SHA256_HEX.fullmatch(self.jwks_cert_sha256):
            out.append("AC_VISA_JWKS_CERT_SHA256 is not a hex SHA-256")
        if not 1.0 <= self.call_timeout_s <= 120.0:
            out.append("AC_PAYMENT_CALL_TIMEOUT_S must be 1 to 120 seconds")
        if not re.fullmatch(r"[A-Z]{2}", self.merchant_country or ""):
            out.append("AC_PAYMENT_MERCHANT_COUNTRY must be a two-letter country code")
        return out

    def secret_name(self, purpose: str) -> str:
        """The Key Vault secret holding one item of this organization's Visa bundle."""
        return f"visa-{self.visa_org_id}-{purpose}"


_settings: PaymentSettings | None = None


def payment_settings() -> PaymentSettings:
    global _settings
    if _settings is None:
        _settings = PaymentSettings()
    return _settings


def reset_payment_settings() -> None:
    """Drop the cached settings. Test-support only."""
    global _settings
    _settings = None
