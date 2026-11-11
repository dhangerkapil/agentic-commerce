"""Compact JWS (RS256) and JWE (RSA-OAEP-256 with A256GCM), and nothing else.

Implemented on ``cryptography`` directly rather than through a JOSE library because the
two operations Visa's token needs are small, and the signing half must run inside Azure
Key Vault: the private key is never in this process. A library that wants the key object
cannot do that; a signer that is handed the exact bytes to sign can.

Serialization matches RFC 7515 and RFC 7516 compact form, which is what Visa's public
token manager (the ``jose`` package's ``SignJWT`` and ``CompactEncrypt``) produces.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from typing import Any, Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_SEGMENT = re.compile(r"[A-Za-z0-9_-]*")
OAEP_SHA256 = padding.OAEP(
    mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None
)
OAEP_SHA1 = padding.OAEP(
    mgf=padding.MGF1(algorithm=hashes.SHA1()), algorithm=hashes.SHA1(), label=None
)
#: The key wrappings an encrypted *answer* may use. ``RSA-OAEP`` (SHA-1) is what Visa
#: Acceptance's sandbox wraps its encrypted answers with (observed on 11 November 2026, the
#: key id naming our response key). This module only ever *encrypts* with ``RSA-OAEP-256``.
_KEY_UNWRAP = {"RSA-OAEP-256": OAEP_SHA256, "RSA-OAEP": OAEP_SHA1}


class JoseError(ValueError):
    """A malformed compact serialization. The message never contains its content."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not _SEGMENT.fullmatch(segment):
        raise JoseError("not base64url")
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError):
        raise JoseError("not base64url") from None


def _json(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Signer(Protocol):
    """Something that produces an RS256 signature over the bytes it is given."""

    #: Where the key lives, for logs and readiness. Never key material.
    description: str

    async def sign_rs256(self, signing_input: bytes) -> bytes: ...


async def jws_rs256(payload: dict[str, Any], signer: Signer, header: dict[str, Any]) -> str:
    """``BASE64URL(header).BASE64URL(payload).BASE64URL(signature)`` signed by ``signer``."""
    if header.get("alg") != "RS256":
        raise JoseError("the JWS header must name RS256")
    protected = b64url(_json(header))
    body = b64url(_json(payload))
    signing_input = f"{protected}.{body}".encode("ascii")
    signature = await signer.sign_rs256(signing_input)
    return f"{protected}.{body}.{b64url(signature)}"


def verify_jws_rs256(token: str, key: rsa.RSAPublicKey) -> tuple[dict[str, Any], dict[str, Any]]:
    """Header and payload of ``token`` if ``key`` signed it with RS256, else :class:`JoseError`."""
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3:
        raise JoseError("not a compact JWS")
    header = json.loads(b64url_decode(parts[0]))
    if not isinstance(header, dict) or header.get("alg") != "RS256":
        raise JoseError("not an RS256 JWS")
    from cryptography.exceptions import InvalidSignature

    try:
        key.verify(
            b64url_decode(parts[2]), f"{parts[0]}.{parts[1]}".encode("ascii"),
            padding.PKCS1v15(), hashes.SHA256(),
        )
    except InvalidSignature:
        raise JoseError("signature does not verify") from None
    payload = json.loads(b64url_decode(parts[1]))
    if not isinstance(payload, dict):
        raise JoseError("payload is not a JSON object")
    return header, payload


def jwe_encrypt(plaintext: bytes, public_key: rsa.RSAPublicKey, header: dict[str, Any]) -> str:
    """Compact JWE with RSA-OAEP-256 key wrapping and A256GCM content encryption.

    The protected header is the AES-GCM additional authenticated data, as RFC 7516
    section 5.1 requires, so a header altered in transit fails decryption.
    """
    if header.get("alg") != "RSA-OAEP-256" or header.get("enc") != "A256GCM":
        raise JoseError("only RSA-OAEP-256 with A256GCM is supported")
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 2048:
        raise JoseError("the encryption key is not RSA-2048 or larger")
    protected = b64url(_json(header))
    cek = AESGCM.generate_key(bit_length=256)
    iv = os.urandom(12)
    sealed = AESGCM(cek).encrypt(iv, plaintext, protected.encode("ascii"))
    ciphertext, tag = sealed[:-16], sealed[-16:]
    wrapped = public_key.encrypt(cek, OAEP_SHA256)
    return ".".join([protected, b64url(wrapped), b64url(iv), b64url(ciphertext), b64url(tag)])


def jwe_decrypt(token: str, private_key: rsa.RSAPrivateKey) -> tuple[dict[str, Any], bytes]:
    """The protected header and plaintext of a compact JWE addressed to ``private_key``.

    The application never needs this for Visa's token, which only Visa decrypts. It
    exists so that tests can open a token minted against a test key and check every
    header field and claim, and for responses addressed to our own key — which Visa
    Acceptance wraps with ``RSA-OAEP`` (see :data:`_KEY_UNWRAP`). Content encryption is
    A256GCM either way, with the protected header as its additional authenticated data.
    """
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 5:
        raise JoseError("not a compact JWE")
    protected, wrapped, iv, ciphertext, tag = parts
    header = json.loads(b64url_decode(protected))
    if not isinstance(header, dict):
        raise JoseError("header is not a JSON object")
    if header.get("alg") not in _KEY_UNWRAP or header.get("enc") != "A256GCM":
        raise JoseError("unexpected algorithms")
    try:
        cek = private_key.decrypt(b64url_decode(wrapped), _KEY_UNWRAP[header["alg"]])
        plaintext = AESGCM(cek).decrypt(
            b64url_decode(iv), b64url_decode(ciphertext) + b64url_decode(tag),
            protected.encode("ascii"),
        )
    except JoseError:
        raise
    except Exception:
        raise JoseError("could not be decrypted") from None
    return header, plaintext


class LocalSigner:
    """An in-process RSA key. For tests and a laptop only; refused by readiness elsewhere."""

    def __init__(self, private_key: rsa.RSAPrivateKey, description: str = "local") -> None:
        if not isinstance(private_key, rsa.RSAPrivateKey) or private_key.key_size < 2048:
            raise JoseError("the signing key is not RSA-2048 or larger")
        self._key = private_key
        self.description = description

    async def sign_rs256(self, signing_input: bytes) -> bytes:
        return self._key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())

    def public_key(self) -> rsa.RSAPublicKey:
        return self._key.public_key()
