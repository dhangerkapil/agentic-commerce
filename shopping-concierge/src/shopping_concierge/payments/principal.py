"""Who a payment is for: tenant, organization, consumer, application and conversation.

Bound by the entry point — the API's request handler or the hosted agent's middleware —
from the request's *verified* identity, the same way the shopper id is bound, and read by
the payment provider from a ContextVar. Never a tool argument: a model that could name
the organization or the consumer could spend someone else's credentials, and the text a
model reads (a product review, a hotel description) is text an attacker can write.

Each part is separate on purpose. Visa identifies the partner application by its signing
key, the customer organization by its credentials and client ids, and the consumer by the
id the application sends; mixing any two of them is how one customer's purchase is made
with another's credentials. The merchant is none of these: it is purchase data.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from contextvars import ContextVar
from dataclasses import asdict, dataclass

from ..config import settings as app_settings
from .secret import SecretValue
from .settings import payment_settings

_ISSUER_TENANT = re.compile(
    r"^https://(?:login\.microsoftonline\.com|sts\.windows\.net)/([0-9a-fA-F-]{36})(?:/v2\.0)?/?$"
)


@dataclass(frozen=True)
class PaymentPrincipal:
    #: The store partition key: the verified subject (or the demo id, when unverified).
    user_id: str
    #: The Entra tenant the caller authenticated in. Empty when nothing verified it.
    tenant_id: str
    #: This deployment's customer organization, only when the caller's tenant is the one
    #: the deployment is configured for. Empty otherwise: a caller from another tenant is
    #: not that organization's consumer, whatever else is true of them.
    org_id: str
    app: str
    session_id: str
    verified: bool
    method: str

    def owner(self) -> dict[str, str]:
        """The record-owner fields stored beside anything this principal creates."""
        return {
            "tenant": self.tenant_id, "org": self.org_id, "app": self.app,
            "user": self.user_id, "session": self.session_id,
        }

    def refusal(self) -> str:
        """Why this principal may not pay through a real provider, or ``""``."""
        if not self.verified:
            return "payment_identity_not_verified"
        if not self.tenant_id:
            return "payment_tenant_unknown"
        if not self.org_id:
            return "payment_org_not_bound"
        if not self.session_id or self.session_id.startswith("anon-"):
            return "payment_session_unbound"
        return ""


_current: ContextVar[PaymentPrincipal | None] = ContextVar("ac_payment_principal", default=None)


def tenant_of(issuer: str, method: str, verified: bool) -> str:
    """The tenant a verified identity came from. Empty for anything unverified."""
    if not verified:
        return ""
    match = _ISSUER_TENANT.fullmatch(issuer or "")
    if match:
        return match.group(1).lower()
    if method == "platform":
        # Easy Auth on a single-tenant registration: the platform authenticated the
        # caller against the configured tenant, and its headers carry no tenant id.
        return (app_settings().auth_tenant_id or "").lower()
    return ""


def bind(identity: object, session_id: str) -> PaymentPrincipal:
    """Bind the payment principal for this request from an ``identity.Identity``."""
    verified = bool(getattr(identity, "verified", False))
    method = str(getattr(identity, "method", "") or "")
    tenant = tenant_of(str(getattr(identity, "issuer", "") or ""), method, verified)
    configured_tenant = (app_settings().auth_tenant_id or "").lower()
    org = payment_settings().visa_org_id if tenant and tenant == configured_tenant else ""
    principal = PaymentPrincipal(
        user_id=str(getattr(identity, "user_id", "") or ""),
        tenant_id=tenant,
        org_id=org,
        app=app_settings().solution,
        session_id=session_id or "",
        verified=verified,
        method=method,
    )
    _current.set(principal)
    return principal


def current() -> PaymentPrincipal | None:
    return _current.get()


def reset() -> None:
    """Forget the bound principal. Test-support only."""
    _current.set(None)


def consumer_id(principal: PaymentPrincipal, key: SecretValue) -> str:
    """The stable consumer id sent to Visa: keyed HMAC of tenant and subject.

    Stable, so the consumer's enrolled card and instructions follow them across sessions;
    keyed with the organization's own secret, so it says nothing about the person to
    anyone without that key, and the same person in two organizations is two consumers.
    """
    if principal.refusal():
        raise ValueError("an unverified or unbound principal has no consumer id")
    message = f"{principal.tenant_id}|{principal.user_id}".encode("utf-8")
    digest = hmac.new(key.reveal().encode("utf-8"), message, hashlib.sha256).hexdigest()
    return "cid-" + digest[:32]


def same_owner(owner: dict[str, str] | None, principal: PaymentPrincipal, *, same_session: bool = True) -> bool:
    """Whether a stored record belongs to ``principal`` — tenant, org, app, user and, by
    default, the same conversation. Every field must match; none may be empty."""
    if not owner:
        return False
    mine = principal.owner()
    keys = ("tenant", "org", "app", "user") + (("session",) if same_session else ())
    return all(owner.get(k) and owner.get(k) == mine[k] for k in keys)


def describe(principal: PaymentPrincipal | None) -> dict[str, object]:
    """For readiness and logs: no user id, no session id."""
    if principal is None:
        return {"bound": False}
    data = asdict(principal)
    return {
        "bound": True, "verified": data["verified"], "method": data["method"],
        "tenant_bound": bool(data["tenant_id"]), "org_bound": bool(data["org_id"]),
        "refusal": principal.refusal(),
    }
