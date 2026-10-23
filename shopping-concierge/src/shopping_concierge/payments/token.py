"""Visa MCP bearer tokens, minted server-side and never shown to the model.

The contract is Visa's public token manager (``github.com/visa/ai``,
``packages/token-manager/src/index.ts`` at ``1c544e5c``), reproduced field for field:

* an inner JWS, ``{"alg": "RS256", "typ": "JWT"}``, signed with *our* key (Key Vault),
  whose claims carry the organization's credentials — ``vdp_vic_apikey``,
  ``vdp_vic_apikey_ss``, ``vdp_vts_apikey``, ``vdp_vts_apikey_ss``,
  ``mle_server_cert_value``, ``mle_private_key_value``, ``mle_key_id``,
  ``external_client_id``, ``external_app_id``, optionally ``authorization`` and
  ``relationship_id`` — and ``iat``, ``exp``, ``iss`` and ``aud`` (both the base URL),
  and a unique ``jti``;
* encrypted as a JWE, ``{"alg": "RSA-OAEP-256", "enc": "A256GCM", "x5c": [<Visa's
  certificate>], "kid": <MLE Key-ID>, "typ": "JWT"}``, to Visa's published key.

One deliberate difference. The public sample refuses to mint unless all ten credential
fields are present, VTS included, while Visa's written answer says discovery needs only
a registered signer and a valid token, and VIC and VTS credentials matter only to their
own tools. The minimal discovery claims are in an appendix that was not supplied. So
this minter requires exactly what the token's *purpose* needs and carries only the
credentials that belong to that purpose: a discovery token holds the MLE Key-ID and no
API secret, and a VIC token holds no VTS secret. It never fills a missing field with a
placeholder: a field it does not have is left out, and a field the purpose needs and it
does not have is refused by name. If Visa's appendix turns out to require more on a
discovery token, a 401 at ``initialize`` is the observable result.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from .jose import Signer, jwe_encrypt, jws_rs256
from .jwks import EncryptionKey
from .keyvault import SecretSource
from .secret import SecretValue
from .settings import MAX_TOKEN_LIFETIME_S, MIN_TOKEN_LIFETIME_S, TOKEN_REFRESH_MARGIN_S

DISCOVERY = "discovery"
VIC = "vic"
VTS = "vts"
PURPOSES = (DISCOVERY, VIC, VTS)

#: Bundle item -> token claim. The bundle item is also the suffix of its Key Vault
#: secret name: ``visa-<org>-<item>``.
CLAIMS: dict[str, str] = {
    "vic-api-key": "vdp_vic_apikey",
    "vic-api-key-ss": "vdp_vic_apikey_ss",
    "vts-api-key": "vdp_vts_apikey",
    "vts-api-key-ss": "vdp_vts_apikey_ss",
    "mle-server-cert": "mle_server_cert_value",
    "mle-private-key": "mle_private_key_value",
    "mle-key-id": "mle_key_id",
    "external-client-id": "external_client_id",
    "external-app-id": "external_app_id",
    "authorization": "authorization",
    "relationship-id": "relationship_id",
}

#: What each purpose cannot do without. Discovery's set is provisional until Visa supplies
#: the minimal claim list; the MLE Key-ID is required because it is also the JWE ``kid``.
REQUIRED: dict[str, tuple[str, ...]] = {
    DISCOVERY: ("mle-key-id",),
    VIC: (
        "mle-key-id", "vic-api-key", "vic-api-key-ss", "mle-server-cert",
        "mle-private-key", "external-client-id", "external-app-id",
    ),
    VTS: ("mle-key-id", "vts-api-key", "vts-api-key-ss"),
}

#: Everything a purpose's token may carry: its required items plus the optional ones that
#: belong to it. A token carries nothing else, so a discovery token holds no API secret
#: and a VIC token holds no VTS secret, whatever else the vault has for the organization.
ALLOWED: dict[str, tuple[str, ...]] = {
    DISCOVERY: REQUIRED[DISCOVERY],
    VIC: REQUIRED[VIC] + ("authorization", "relationship-id"),
    VTS: REQUIRED[VTS] + ("authorization", "relationship-id"),
}


class TokenError(Exception):
    """A token could not be minted. Names what is missing, never a value."""


@dataclass(frozen=True)
class VisaCredentialBundle:
    """One customer organization's Visa credentials, as read from its vault."""

    org_id: str
    items: dict[str, SecretValue] = field(repr=False)

    @property
    def key_id(self) -> str:
        """The MLE Key-ID, which is also the registered signer's Key-ID. Not a secret."""
        value = self.items.get("mle-key-id")
        return value.reveal().strip() if value else ""

    def missing_for(self, purpose: str) -> list[str]:
        return [name for name in REQUIRED[purpose] if not self.items.get(name)]

    def present(self) -> list[str]:
        return sorted(name for name, value in self.items.items() if value)


async def load_bundle(source: SecretSource, org_id: str) -> VisaCredentialBundle:
    """Every bundle item the vault holds for ``org_id``; absent items are simply absent."""
    items: dict[str, SecretValue] = {}
    for name in CLAIMS:
        value = await source.get(f"visa-{org_id}-{name}")
        if value:
            items[name] = value
    return VisaCredentialBundle(org_id=org_id, items=items)


@dataclass(frozen=True)
class MintedToken:
    token: SecretValue = field(repr=False)
    issued_at: int
    expires_at: int
    jti: str
    purpose: str
    kid: str

    def expired(self, now: float | None = None, *, margin_s: int = TOKEN_REFRESH_MARGIN_S) -> bool:
        """True from ``margin_s`` before expiry, the toolkit's refresh margin."""
        return (now if now is not None else time.time()) >= self.expires_at - margin_s


def claims(bundle: VisaCredentialBundle, purpose: str) -> dict[str, str]:
    """The credential claims a ``purpose`` token carries. Refuses, by name, what is missing."""
    if purpose not in PURPOSES:
        raise TokenError("unknown token purpose")
    missing = bundle.missing_for(purpose)
    if missing:
        raise TokenError("missing bundle items for a " + purpose + " token: " + ", ".join(missing))
    return {
        CLAIMS[name]: bundle.items[name].reveal()
        for name in ALLOWED[purpose]
        if bundle.items.get(name)
    }


async def mint(
    bundle: VisaCredentialBundle,
    signer: Signer,
    encryption: EncryptionKey,
    *,
    base_url: str,
    purpose: str,
    lifetime_s: int,
    now: float | None = None,
) -> MintedToken:
    if not MIN_TOKEN_LIFETIME_S <= lifetime_s <= MAX_TOKEN_LIFETIME_S:
        raise TokenError(f"token lifetime must be {MIN_TOKEN_LIFETIME_S} to {MAX_TOKEN_LIFETIME_S} seconds")
    payload: dict[str, object] = dict(claims(bundle, purpose))
    issued = int(now if now is not None else time.time())
    jti = f"jti-{uuid.uuid4()}"
    payload.update({
        "iat": issued,
        "exp": issued + lifetime_s,
        "iss": base_url,
        "aud": base_url,
        "jti": jti,
    })
    inner = await jws_rs256(payload, signer, {"alg": "RS256", "typ": "JWT"})
    outer = jwe_encrypt(
        inner.encode("ascii"),
        encryption.public_key,
        {"alg": "RSA-OAEP-256", "enc": "A256GCM", "x5c": [encryption.x5c_leaf], "kid": bundle.key_id, "typ": "JWT"},
    )
    return MintedToken(
        token=SecretValue(outer), issued_at=issued, expires_at=issued + lifetime_s,
        jti=jti, purpose=purpose, kid=bundle.key_id,
    )
