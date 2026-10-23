"""Where payment secrets come from: Azure Key Vault in Azure, a local folder on a laptop.

Key Vault is called through its REST API with the process's managed identity, rather
than through the Key Vault SDKs, for one reason: signing. :class:`KeyVaultSigner` sends
Key Vault the SHA-256 digest to sign and gets a signature back, so the private key that
Visa registers never exists in this process, in an environment variable, or in a file.

Every value read here is wrapped in :class:`SecretValue` at the boundary. Error messages
name the secret and the HTTP status, never a value.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Protocol

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa

from .jose import b64url, b64url_decode
from .secret import SecretValue

logger = logging.getLogger(__name__)

API_VERSION = "7.4"
SCOPE = "https://vault.azure.net/.default"
_SECRET_NAME = re.compile(r"^[A-Za-z0-9-]{1,127}$")


class VaultError(Exception):
    """A vault call failed. Carries the secret or key name and status, never a value."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class SecretSource(Protocol):
    description: str

    async def get(self, name: str) -> SecretValue | None: ...

    async def names(self) -> set[str]: ...


class _Credential:
    """One shared credential per process: managed-identity discovery is slow the first time."""

    _instance: Any = None
    _lock = asyncio.Lock()

    @classmethod
    async def token(cls) -> str:
        if cls._instance is None:
            async with cls._lock:
                if cls._instance is None:
                    from azure.identity.aio import DefaultAzureCredential

                    cls._instance = DefaultAzureCredential()
        return (await cls._instance.get_token(SCOPE)).token

    @classmethod
    async def close(cls) -> None:
        if cls._instance is not None:
            instance, cls._instance = cls._instance, None
            await instance.close()


async def close_credential() -> None:
    """Release the shared credential's HTTP session. Called at shutdown."""
    await _Credential.close()


class KeyVaultClient:
    """Secrets and RSA signing in one vault. Read-only except for ``sign``."""

    def __init__(
        self,
        vault_url: str,
        *,
        token_provider: Any = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self._base = vault_url.rstrip("/")
        self._token_provider = token_provider or _Credential.token
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            follow_redirects=False,
            transport=transport,
        )
        self.description = f"keyvault:{httpx.URL(self._base).host}"

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(
        self, method: str, path: str, *, json_body: dict | None = None, absolute: str = "",
    ) -> httpx.Response:
        token = await self._token_provider()
        if absolute:
            url = absolute
        else:
            sep = "&" if "?" in path else "?"
            url = f"{self._base}{path}{sep}api-version={API_VERSION}"
        try:
            return await self._http.request(
                method, url, headers={"Authorization": f"Bearer {token}"}, json=json_body,
            )
        except httpx.HTTPError as exc:
            raise VaultError(f"vault request failed ({type(exc).__name__})") from None

    async def get(self, name: str) -> SecretValue | None:
        if not _SECRET_NAME.fullmatch(name or ""):
            raise VaultError("not a secret name")
        response = await self._request("GET", f"/secrets/{name}")
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise VaultError(f"reading secret {name} returned {response.status_code}", status=response.status_code)
        value = response.json().get("value")
        if not isinstance(value, str):
            raise VaultError(f"secret {name} has no string value")
        return SecretValue(value)

    async def names(self) -> set[str]:
        """Secret names only. Listing returns identifiers and attributes, never values."""
        found: set[str] = set()
        response = await self._request("GET", "/secrets?maxresults=25")
        for _ in range(40):
            if response.status_code != 200:
                raise VaultError(f"listing secrets returned {response.status_code}", status=response.status_code)
            body = response.json()
            for item in body.get("value") or []:
                ident = str(item.get("id") or "")
                if "/secrets/" in ident:
                    found.add(ident.rsplit("/secrets/", 1)[1].split("/", 1)[0])
            nxt = body.get("nextLink")
            if not nxt:
                break
            next_url = httpx.URL(nxt)
            if next_url.scheme != "https" or next_url.host != httpx.URL(self._base).host:
                raise VaultError("vault paging left the vault")
            response = await self._request("GET", "", absolute=str(next_url))
        return found

    async def public_key(self, key_name: str) -> tuple[str, rsa.RSAPublicKey]:
        """The current version's key id and RSA public key."""
        if not _SECRET_NAME.fullmatch(key_name or ""):
            raise VaultError("not a key name")
        response = await self._request("GET", f"/keys/{key_name}")
        if response.status_code != 200:
            raise VaultError(f"reading key {key_name} returned {response.status_code}", status=response.status_code)
        jwk = response.json().get("key") or {}
        if jwk.get("kty") not in ("RSA", "RSA-HSM"):
            raise VaultError(f"key {key_name} is not an RSA key")
        numbers = rsa.RSAPublicNumbers(
            int.from_bytes(b64url_decode(jwk["e"]), "big"),
            int.from_bytes(b64url_decode(jwk["n"]), "big"),
        )
        return str(jwk.get("kid") or ""), numbers.public_key()

    async def sign_rs256_digest(self, key_id_url: str, digest: bytes) -> bytes:
        """RS256 over a SHA-256 digest, performed by the vault with the named key version."""
        kid = httpx.URL(key_id_url)
        if kid.host != httpx.URL(self._base).host or "/keys/" not in kid.path:
            raise VaultError("the key id does not belong to this vault")
        response = await self._request(
            "POST", f"{kid.path}/sign", json_body={"alg": "RS256", "value": b64url(digest)},
        )
        if response.status_code != 200:
            raise VaultError(f"signing returned {response.status_code}", status=response.status_code)
        return b64url_decode(str(response.json().get("value") or ""))


class KeyVaultSigner:
    """RS256 signatures from a Key Vault key whose private half never leaves the vault."""

    def __init__(self, vault: KeyVaultClient, key_name: str) -> None:
        self._vault = vault
        self._key_name = key_name
        self._kid = ""
        self._public: rsa.RSAPublicKey | None = None
        self.description = f"{vault.description}/keys/{key_name}"

    async def public_key(self) -> rsa.RSAPublicKey:
        if self._public is None:
            self._kid, self._public = await self._vault.public_key(self._key_name)
        return self._public

    async def sign_rs256(self, signing_input: bytes) -> bytes:
        await self.public_key()
        signature = await self._vault.sign_rs256_digest(
            self._kid, hashlib.sha256(signing_input).digest()
        )
        # Verified locally before use: a vault answering with the wrong key, or a
        # truncated answer, must fail here rather than as an opaque 401 at Visa.
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        assert self._public is not None
        try:
            self._public.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
        except Exception:
            raise VaultError("the vault's signature does not verify against the key") from None
        return signature


class FolderSecretSource:
    """Secrets as files named after the secret, in one local folder. Laptops only.

    Refused by readiness whenever the application is not running as ``local``: a folder
    of credentials on a container's file system is exactly what Key Vault replaces.
    """

    def __init__(self, folder: str | Path) -> None:
        self._root = Path(folder)
        self.description = "folder"

    async def get(self, name: str) -> SecretValue | None:
        if not _SECRET_NAME.fullmatch(name or ""):
            raise VaultError("not a secret name")
        path = self._root / name
        if not path.is_file():
            return None
        return SecretValue(path.read_bytes().decode("utf-8").strip())

    async def names(self) -> set[str]:
        if not self._root.is_dir():
            return set()
        return {p.name for p in self._root.iterdir() if p.is_file() and _SECRET_NAME.fullmatch(p.name)}


class MemorySecretSource:
    """Secrets held in memory. Test-support only."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self._values = dict(values or {})
        self.description = "memory"

    async def get(self, name: str) -> SecretValue | None:
        value = self._values.get(name)
        return SecretValue(value) if value is not None else None

    async def names(self) -> set[str]:
        return set(self._values)
