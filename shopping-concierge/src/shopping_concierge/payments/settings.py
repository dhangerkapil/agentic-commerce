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
#: Visa Intelligent Commerce Connect: Visa's agentic tokens through Visa Acceptance's REST
#: APIs, sandbox only.
VISA_ICC = "visa_icc"
#: What an unrecognised ``AC_PAYMENT_PROVIDER`` resolves to: a provider that refuses
#: every purchase, so the mistake is loud rather than a silent fall-back to simulation.
INVALID = "invalid"
PROVIDERS = (SIMULATED, VISA_SANDBOX, VISA_ICC)
#: The only hosts an ICC call may go to: Visa Acceptance's test hosts. Production is a
#: separate onboarding and is deliberately not selectable by configuration.
ICC_SANDBOX_HOSTS = ("apitest.visaacceptance.com", "apitest.cybersource.com")
#: The cryptogram types Visa issues with an ICC credential.
ICC_CRYPTOGRAM_TYPES = ("TAVV", "DAVV")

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
_MERCHANT_URL = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[^\s]{0,200})?$")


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
    #: ``simulated`` (default), ``visa_sandbox`` or ``visa_icc``.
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
    #: The merchant's web address. Visa's ICC credential request refuses one without it
    #: (``merchantDescriptor.url: must not be empty``, sandbox, 11 November 2026).
    merchant_url: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_MERCHANT_URL", "").strip()
    )
    merchant_country: str = field(
        default_factory=lambda: os.environ.get("AC_PAYMENT_MERCHANT_COUNTRY", "US")
    )
    #: The ICC host. Empty: the host the processor credentials name. Either way, one of
    #: :data:`ICC_SANDBOX_HOSTS`.
    icc_host: str = field(default_factory=lambda: os.environ.get("AC_ICC_HOST", "").strip().lower())
    #: The cryptogram type asked for with each credential: what the processor expects.
    icc_cryptogram_type: str = field(
        default_factory=lambda: os.environ.get("AC_ICC_CRYPTOGRAM_TYPE", "TAVV").strip().upper()
    )
    #: How long a purchase intent's mandate is valid. Minutes, not hours: it is created after
    #: the customer approved, and used at once.
    icc_mandate_ttl_s: int = field(default_factory=lambda: _int("AC_ICC_MANDATE_TTL_S", 600))
    #: At most this many ICC purchases are attempted per hour by one process. The sandbox is
    #: for testing, and Visa's terms forbid load on it; a public demo must not be a way to make it.
    icc_max_purchases_per_hour: int = field(
        default_factory=lambda: _int("AC_ICC_MAX_PURCHASES_PER_HOUR", 30)
    )
    #: The secret holding Visa's sandbox test assurance value (the passkey result the
    #: sandbox accepts for tests). Kept in the vault, never in code.
    icc_assurance_secret: str = field(
        default_factory=lambda: os.environ.get("AC_ICC_ASSURANCE_SECRET", "icc-sandbox-assurance")
    )
    #: The secret holding the sandbox test card, when the credential file carries none: one of
    #: the cards Visa Acceptance publishes for network-token provisioning. Never a customer's.
    icc_test_card_secret: str = field(
        default_factory=lambda: os.environ.get("AC_ICC_TEST_CARD_SECRET", "icc-sandbox-test-card")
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
        if self.merchant_url and not _MERCHANT_URL.fullmatch(self.merchant_url):
            out.append("AC_PAYMENT_MERCHANT_URL is not an https URL")
        if self.icc_host and self.icc_host not in ICC_SANDBOX_HOSTS:
            out.append("AC_ICC_HOST is not a Visa Acceptance test host")
        if self.icc_cryptogram_type not in ICC_CRYPTOGRAM_TYPES:
            out.append("AC_ICC_CRYPTOGRAM_TYPE must be TAVV or DAVV")
        if not 60 <= self.icc_mandate_ttl_s <= 3600:
            out.append("AC_ICC_MANDATE_TTL_S must be 60 to 3600")
        if not 1 <= self.icc_max_purchases_per_hour <= 500:
            out.append("AC_ICC_MAX_PURCHASES_PER_HOUR must be 1 to 500")
        if not _KEY_NAME.fullmatch(self.icc_assurance_secret or ""):
            out.append("AC_ICC_ASSURANCE_SECRET is not a Key Vault secret name")
        if not _KEY_NAME.fullmatch(self.icc_test_card_secret or ""):
            out.append("AC_ICC_TEST_CARD_SECRET is not a Key Vault secret name")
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


#: What a purchase does with money on the simulated rail, and on a misconfigured one,
#: which refuses every payment.
NO_PAYMENT = "no payment is taken"


def payment_disclosure() -> str:
    """What an approved purchase does with money on the selected rail, as one clause for
    the shopper-facing disclaimer and the model's instructions. Never more than the rail
    does: a sandbox authorization can still be declined, and nothing is ever captured."""
    provider = payment_settings().provider
    if provider == VISA_ICC:
        return ("the approved total goes to Visa's sandbox for authorization through Visa Intelligent "
                "Commerce Connect, on Visa Acceptance's test card, and is never captured")
    if provider == VISA_SANDBOX:
        return ("the approved total goes to the Visa and Cybersource sandbox for authorization, and is "
                "never captured")
    return NO_PAYMENT


def reset_payment_settings() -> None:
    """Drop the cached settings. Test-support only."""
    global _settings
    _settings = None
