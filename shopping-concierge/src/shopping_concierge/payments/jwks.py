"""Visa's published token-encryption key, fetched from the one allowed origin and checked.

What is checked, and why each check is there:

* **The origin.** Only ``https://sandbox.mcp.visa.com/.well-known/jwks``, over HTTPS with
  certificate validation on and redirects off. That validation, against the public CA
  store, is what authenticates the key's source; Visa states its server TLS uses public
  certificate authorities.
* **The key.** An RSA key of at least 2048 bits whose JWK modulus and exponent equal the
  certificate's, inside the certificate's validity window, selected by an expected key
  id when one is configured rather than by position.
* **Chain linkage**, when the response carries more than one certificate.
* **An optional pin** of the leaf certificate's SHA-256. This is an engineering choice,
  not a Visa requirement, and it is off unless configured. The sandbox key is published
  with its leaf certificate only, which is not a missing prerequisite: the key arrives
  over the validated origin.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding

from .jose import b64url_decode
from .settings import VISA_SANDBOX_BASE_URL

JWKS_PATH = "/.well-known/jwks"
CACHE_TTL_S = 3600.0


class JwksError(Exception):
    """The key could not be fetched or did not pass a check. Names the check, nothing else."""


@dataclass(frozen=True)
class EncryptionKey:
    kid: str
    public_key: rsa.RSAPublicKey
    #: The leaf certificate exactly as published, for the JWE ``x5c`` header.
    x5c_leaf: str
    cert_sha256: str
    not_after: datetime


_cache: dict[tuple[str, str], tuple[float, EncryptionKey]] = {}


def reset_cache() -> None:
    _cache.clear()


def _validate(key: dict, *, pinned_sha256: str, now: datetime) -> EncryptionKey:
    if key.get("kty") != "RSA" or not key.get("n") or not key.get("e"):
        raise JwksError("the key is not an RSA key with a modulus and exponent")
    x5c = key.get("x5c")
    if not isinstance(x5c, list) or not x5c or not all(isinstance(c, str) for c in x5c):
        raise JwksError("the key has no x5c certificate")
    try:
        certs = [x509.load_der_x509_certificate(base64.b64decode("".join(c.split()), validate=True)) for c in x5c]
    except (ValueError, binascii.Error):
        raise JwksError("an x5c certificate does not parse") from None
    leaf = certs[0]
    if not leaf.not_valid_before_utc <= now <= leaf.not_valid_after_utc:
        raise JwksError("the certificate is outside its validity window")
    public = leaf.public_key()
    if not isinstance(public, rsa.RSAPublicKey) or public.key_size < 2048:
        raise JwksError("the certificate key is not RSA-2048 or larger")
    numbers = public.public_numbers()
    try:
        n = int.from_bytes(b64url_decode(key["n"]), "big")
        e = int.from_bytes(b64url_decode(key["e"]), "big")
    except ValueError:
        raise JwksError("the JWK modulus or exponent is not base64url") from None
    if (n, e) != (numbers.n, numbers.e):
        raise JwksError("the JWK does not match its certificate")
    for child, issuer in zip(certs, certs[1:]):
        try:
            child.verify_directly_issued_by(issuer)
        except Exception:
            raise JwksError("the certificate chain is broken") from None
    digest = hashlib.sha256(leaf.public_bytes(Encoding.DER)).hexdigest()
    if pinned_sha256 and digest != pinned_sha256:
        raise JwksError("the certificate does not match the configured pin")
    return EncryptionKey(
        kid=str(key.get("kid") or ""),
        public_key=public,
        x5c_leaf="".join(x5c[0].split()),
        cert_sha256=digest,
        not_after=leaf.not_valid_after_utc,
    )


async def encryption_key(
    *,
    base_url: str = VISA_SANDBOX_BASE_URL,
    expected_kid: str = "",
    pinned_sha256: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
    use_cache: bool = True,
) -> EncryptionKey:
    """Visa's current encryption key, cached for an hour."""
    if base_url.rstrip("/") != VISA_SANDBOX_BASE_URL:
        raise JwksError("only the Visa sandbox origin is allowed")
    cache_key = (expected_kid, pinned_sha256)
    hit = _cache.get(cache_key)
    when = now or datetime.now(timezone.utc)
    if use_cache and hit and time.monotonic() - hit[0] < CACHE_TTL_S and hit[1].not_after > when:
        return hit[1]
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False, transport=transport,
    ) as http:
        try:
            response = await http.get(VISA_SANDBOX_BASE_URL + JWKS_PATH, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise JwksError(f"the key could not be fetched ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise JwksError(f"the key endpoint returned {response.status_code}")
    try:
        keys = response.json().get("keys")
    except ValueError:
        raise JwksError("the key endpoint did not return JSON") from None
    if not isinstance(keys, list) or not keys:
        raise JwksError("the key set is empty")
    if expected_kid:
        chosen = next((k for k in keys if isinstance(k, dict) and k.get("kid") == expected_kid), None)
        if chosen is None:
            raise JwksError("no key has the expected kid")
    else:
        chosen = keys[0] if isinstance(keys[0], dict) else None
        if chosen is None:
            raise JwksError("the first key is not an object")
    key = _validate(chosen, pinned_sha256=pinned_sha256, now=when)
    _cache[cache_key] = (time.monotonic(), key)
    return key
