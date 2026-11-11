"""The Cybersource sandbox: where an issued Visa credential becomes an authorization.

Visa's MCP tools never move money. They issue a network token and cryptogram; the
merchant's gateway authorizes, captures, reverses and refunds. This module is that
gateway call, for the Cybersource *test* hosts only.

Ported from the reviewed payment adapter of the earlier Visa proof of concept
(``azure-agentic-commerce/payment-adapter``): the strict credential reader, JWT request
signing, response decryption, the three delivery states and the exposure classification
are kept as they were, because each encodes a decision that was argued for there:

* **Delivery is reported, not guessed** (``not_sent`` / ``sent_unknown`` / ``answered``).
* **Authorization only, capture false.** Nothing here captures; a held authorization is
  released with a reversal.
* **Exposure** says whether money may be held: ``NONE``, ``HELD``, ``POSSIBLE`` or
  ``NOT_AUTHORIZED``. Anything not proven safe is ``POSSIBLE``, which blocks another
  attempt in the ledger.
* **Nothing here retries a payment.** Lookups (``retrieve``, ``search``) are read-only and
  may be retried by the caller within bounds.

Credentials: on a laptop, the existing private folder (``cybersource-sandbox.env``,
``signing.p12``, ``response-mle.p12``); in Azure, three Key Vault secrets holding the same
content. Error messages name fields and line numbers, never values.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import time
import uuid
import warnings
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, pkcs12
from cryptography.x509.oid import NameOID

from .jose import JoseError, LocalSigner, jwe_decrypt, jwe_encrypt, jws_rs256
from .keyvault import SecretSource
from .secret import SecretValue

NOT_SENT = "not_sent"
SENT_UNKNOWN = "sent_unknown"
ANSWERED = "answered"

SANDBOX_HOSTS = frozenset({"apitest.cybersource.com", "apitest.visaacceptance.com"})
KNOWN_NAMES = frozenset({
    "CYBERSOURCE_MERCHANT_ID", "CYBERSOURCE_P12_PASSWORD", "CYBERSOURCE_RESPONSE_P12_PASSWORD",
    "CYBERSOURCE_RESPONSE_MLE_KEY_ID", "CYBERSOURCE_KEY_ALIAS", "CYBERSOURCE_RUN_ENVIRONMENT",
    "CYBERSOURCE_TOKEN_REQUESTOR_ID", "CYBERSOURCE_RELATIONSHIP_ID", "VTS_CLIENT_APP_ID",
    "VTS_IFRAME_API_KEY", "CYBERSOURCE_SANDBOX_TEST_CARD_NUMBER", "CYBERSOURCE_SANDBOX_TEST_CARD_EXPIRY",
    "CYBERSOURCE_SANDBOX_TEST_CARD_CVV", "CYBERSOURCE_SANDBOX_FINGERPRINT_SESSION_ID",
    "CYBERSOURCE_SHARED_SECRET_KEY_ID", "CYBERSOURCE_SHARED_SECRET",
})
REQUIRED_NAMES = (
    "CYBERSOURCE_MERCHANT_ID", "CYBERSOURCE_P12_PASSWORD", "CYBERSOURCE_RESPONSE_P12_PASSWORD",
    "CYBERSOURCE_RESPONSE_MLE_KEY_ID", "CYBERSOURCE_KEY_ALIAS", "CYBERSOURCE_RUN_ENVIRONMENT",
)
#: The Key Vault secrets that hold the same three files in Azure.
VAULT_SECRETS = ("cybersource-sandbox-env", "cybersource-signing-p12", "cybersource-response-mle-p12")

#: Sandbox billing data from Cybersource's own documentation example. Neither application
#: collects a billing address; a sandbox authorization still requires one. Used only
#: against the test hosts, and never presented as the consumer's.
SANDBOX_BILL_TO = {
    "firstName": "Kyong-Jin", "lastName": "Kim", "address1": "201 S. Division St.",
    "locality": "Ann Arbor", "administrativeArea": "MI", "postalCode": "48104-2201",
    "country": "US", "email": "test@cybs.com",
}

_NOT_SENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
_RELATIVE_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)+")

# Answers that prove no authorization exists. Anything else that is not an approval keeps
# exposure POSSIBLE. Soft declines that can follow an issuer approval are deliberately absent.
NOT_AUTHORIZED_DECLINES = frozenset({
    "PROCESSOR_DECLINED", "INSUFFICIENT_FUND", "STOLEN_LOST_CARD", "EXPIRED_CARD", "INVALID_ACCOUNT",
    "UNAUTHORIZED_CARD",
})
NOT_AUTHORIZED_REJECTIONS = frozenset({
    "MISSING_FIELD", "INVALID_DATA", "INVALID_CARD", "CARD_TYPE_NOT_ACCEPTED", "INVALID_MERCHANT_CONFIGURATION",
})


class CredentialError(Exception):
    """A credential problem. The message never contains a value."""


class DestinationError(ValueError):
    """Not a relative path on an approved sandbox host. Nothing was signed or sent."""


# -- credentials ----------------------------------------------------------------------

def parse_env_text(text: str) -> dict[str, str]:
    if text.startswith(chr(0xFEFF)):
        text = text[1:]
    values: dict[str, str] = {}
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw[:-1] if raw.endswith("\r") else raw
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "=" not in line:
            raise CredentialError(f"line {number}: not NAME=value")
        name, value = line.split("=", 1)
        name = name.strip()
        if name not in KNOWN_NAMES:
            raise CredentialError(f"line {number}: unknown name")
        if name in values:
            raise CredentialError(f"line {number}: repeated name {name}")
        values[name] = value
    return values


def _cn(cert: x509.Certificate) -> str:
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else ""


def _subject_serial(cert: x509.Certificate) -> str:
    attrs = cert.subject.get_attributes_for_oid(NameOID.SERIAL_NUMBER)
    return str(attrs[0].value) if attrs else ""


def _spki(public_key: Any) -> bytes:
    return public_key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


@dataclass(frozen=True)
class _Bundle:
    key: rsa.RSAPrivateKey
    friendly_name: str
    certificates: tuple[x509.Certificate, ...]


def _open_p12(data: bytes, password: str, role: str) -> _Bundle:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            bundle = pkcs12.load_pkcs12(data, password.encode("utf-8"))
    except Exception as exc:
        raise CredentialError(f"{role} P12 could not be opened ({type(exc).__name__})") from None
    if bundle.key is None or bundle.cert is None:
        raise CredentialError(f"{role} P12 has no private key or leaf certificate")
    if not isinstance(bundle.key, rsa.RSAPrivateKey) or bundle.key.key_size < 2048:
        raise CredentialError(f"{role} P12 key is not RSA-2048 or larger")
    name = bundle.cert.friendly_name
    friendly = name.decode("utf-8", "replace") if isinstance(name, bytes) else (name or "")
    certs = (bundle.cert.certificate, *(c.certificate for c in bundle.additional_certs))
    return _Bundle(bundle.key, friendly, certs)


def _key_matching(bundle: _Bundle) -> x509.Certificate:
    want = _spki(bundle.key.public_key())
    matches = [c for c in bundle.certificates if _spki(c.public_key()) == want]
    if len(matches) != 1:
        raise CredentialError("expected exactly one certificate matching the private key")
    return matches[0]


@dataclass(frozen=True)
class Credentials:
    merchant_id: str
    host: str
    signing_key: rsa.RSAPrivateKey = field(repr=False)
    signing_kid: str = field(repr=False)
    response_key: rsa.RSAPrivateKey = field(repr=False)
    response_kid: str = field(repr=False)
    #: Visa Acceptance's request-encryption certificate's public key, from the signing bundle,
    #: and the id a request names it by. ``None`` when the bundle carries no such certificate:
    #: then nothing that needs an encrypted request (ICC, TMS) can be sent.
    request_encryption_key: rsa.RSAPublicKey | None = field(default=None, repr=False)
    request_encryption_kid: str = field(default="", repr=False)
    #: The optional sandbox settings the credential file carries beside the keys (the test
    #: card, the passkey frame's settings), by name. Values stay wrapped.
    sandbox: dict[str, SecretValue] = field(default_factory=dict, repr=False, compare=False)

    def describe(self) -> dict[str, str]:
        """Safe to log: the host, and a digest of the merchant id."""
        return {
            "host": self.host,
            "merchant_ref": "m-" + hashlib.sha256(self.merchant_id.encode("utf-8")).hexdigest()[:12],
        }


#: The optional names :attr:`Credentials.sandbox` keeps: sandbox settings, never keys.
SANDBOX_NAMES = (
    "CYBERSOURCE_SANDBOX_TEST_CARD_NUMBER", "CYBERSOURCE_SANDBOX_TEST_CARD_EXPIRY",
    "CYBERSOURCE_SANDBOX_TEST_CARD_CVV", "CYBERSOURCE_SANDBOX_FINGERPRINT_SESSION_ID",
    "VTS_CLIENT_APP_ID", "VTS_IFRAME_API_KEY", "CYBERSOURCE_TOKEN_REQUESTOR_ID", "CYBERSOURCE_RELATIONSHIP_ID",
)


def _is_ca(cert: x509.Certificate) -> bool:
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def _request_encryption_cert(bundle: _Bundle, signing_cert: x509.Certificate) -> x509.Certificate | None:
    """The certificate in the signing bundle that a request body is encrypted to: Visa
    Acceptance's own (``CyberSource_SJC_US`` in a Business Center bundle), not our certificate
    and not the authority that issued it. ``None`` unless exactly one qualifies."""
    candidates = [
        c for c in bundle.certificates
        if c != signing_cert and "cybersource" in _cn(c).lower() and not _is_ca(c)
        and "certauth" not in _cn(c).lower() and isinstance(c.public_key(), rsa.RSAPublicKey)
    ]
    return candidates[0] if len(candidates) == 1 else None


def build_credentials(env: dict[str, str], signing_p12: bytes, response_p12: bytes) -> Credentials:
    missing = [n for n in REQUIRED_NAMES if not env.get(n)]
    if missing:
        raise CredentialError(f"missing required names: {', '.join(missing)}")
    merchant = env["CYBERSOURCE_MERCHANT_ID"]
    host = env["CYBERSOURCE_RUN_ENVIRONMENT"].strip().lower()
    if host not in SANDBOX_HOSTS:
        raise CredentialError("CYBERSOURCE_RUN_ENVIRONMENT is not an allowed sandbox host")
    signing = _open_p12(signing_p12, env["CYBERSOURCE_P12_PASSWORD"], "signing")
    signing_cert = _key_matching(signing)
    if _cn(signing_cert) != merchant:
        raise CredentialError("signing certificate CN does not equal the merchant ID")
    if env["CYBERSOURCE_KEY_ALIAS"] != signing.friendly_name:
        raise CredentialError("CYBERSOURCE_KEY_ALIAS does not equal the signing bundle's friendly name")
    signing_kid = _subject_serial(signing_cert)
    if not signing_kid:
        raise CredentialError("signing certificate has no subject serialNumber")
    response = _open_p12(response_p12, env["CYBERSOURCE_RESPONSE_P12_PASSWORD"], "response MLE")
    response_cert = _key_matching(response)
    if _cn(response_cert) != merchant:
        raise CredentialError("response MLE certificate CN does not equal the merchant ID")
    if _subject_serial(response_cert) != env["CYBERSOURCE_RESPONSE_MLE_KEY_ID"]:
        raise CredentialError("CYBERSOURCE_RESPONSE_MLE_KEY_ID does not match the response MLE certificate")
    if _spki(response.key.public_key()) == _spki(signing.key.public_key()):
        raise CredentialError("signing and response MLE keys must differ")
    encryption_cert = _request_encryption_cert(signing, signing_cert)
    encryption_key = encryption_cert.public_key() if encryption_cert is not None else None
    encryption_kid = ""
    if encryption_cert is not None:
        encryption_kid = _subject_serial(encryption_cert) or format(encryption_cert.serial_number, "x")
    return Credentials(
        merchant_id=merchant, host=host, signing_key=signing.key, signing_kid=signing_kid,
        response_key=response.key, response_kid=env["CYBERSOURCE_RESPONSE_MLE_KEY_ID"],
        request_encryption_key=encryption_key, request_encryption_kid=encryption_kid,  # type: ignore[arg-type]
        sandbox={name: SecretValue(env[name]) for name in SANDBOX_NAMES if env.get(name)},
    )


def load_folder(folder: str | Path) -> Credentials:
    root = Path(folder)
    try:
        env = parse_env_text((root / "cybersource-sandbox.env").read_bytes().decode("utf-8"))
        signing = (root / "signing.p12").read_bytes()
        response = (root / "response-mle.p12").read_bytes()
    except OSError:
        raise CredentialError("the local credential folder is incomplete") from None
    return build_credentials(env, signing, response)


async def load_vault(source: SecretSource) -> Credentials:
    env_text, signing_b64, response_b64 = [await source.get(name) for name in VAULT_SECRETS]
    missing = [n for n, v in zip(VAULT_SECRETS, (env_text, signing_b64, response_b64)) if not v]
    if missing:
        raise CredentialError("missing vault secrets: " + ", ".join(missing))
    try:
        # Line breaks are removed first: `az keyvault secret set --encoding base64` stores the
        # file as MIME-style base64, wrapped every 76 characters, and a strict decode of that
        # rejects the newlines. Anything else outside the alphabet is still refused.
        signing = base64.b64decode("".join(signing_b64.reveal().split()), validate=True)  # type: ignore[union-attr]
        response = base64.b64decode("".join(response_b64.reveal().split()), validate=True)  # type: ignore[union-attr]
    except (binascii.Error, ValueError):
        raise CredentialError("a P12 vault secret is not base64") from None
    return build_credentials(parse_env_text(env_text.reveal()), signing, response)  # type: ignore[union-attr]


# -- the wire -------------------------------------------------------------------------

@dataclass
class ProviderAnswer:
    operation: str
    delivery: str
    status: int | None = None
    body: Any = field(default=None, repr=False)
    correlation_id: str | None = None
    elapsed_ms: int = 0
    error: str | None = None
    encrypted: bool = False

    @property
    def ok(self) -> bool:
        return self.delivery == ANSWERED and self.status is not None and 200 <= self.status < 300


def body_digest(body: bytes) -> str:
    return base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")


def _sandbox_url(host: str, path: str) -> httpx.URL:
    if host not in SANDBOX_HOSTS:
        raise DestinationError("only sandbox hosts are allowed")
    if not isinstance(path, str) or not _RELATIVE_PATH.fullmatch(path) or any(
        segment in (".", "..") for segment in path.split("/")
    ):
        raise DestinationError("only relative sandbox paths are allowed")
    url = httpx.URL(f"https://{host}{path}")
    if url.scheme != "https" or url.host != host or url.port is not None or url.userinfo:
        raise DestinationError("destination is not the approved sandbox origin")
    return url


class SandboxClient:
    """The only HTTP client that talks to the processor. Test hosts only; nothing retries."""

    def __init__(self, creds: Credentials, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 20.0, clock: Any = time.time) -> None:
        if creds.host not in SANDBOX_HOSTS:
            raise ValueError("only sandbox hosts are allowed")
        self._creds = creds
        self._clock = clock
        self._signer = LocalSigner(creds.signing_key, description="cybersource-signing")
        self._http = httpx.AsyncClient(
            verify=True, follow_redirects=False, transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            headers={"User-Agent": "agentic-commerce-payments/1.0"},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def authorization(self, method: str, path: str, body: bytes | None, *, response_mle: bool = False) -> str:
        """``Bearer <JWS>`` per Cybersource's JSON Web Token authentication."""
        now = int(self._clock())
        claims: dict[str, Any] = {
            "iat": now, "exp": now + 120, "iss": self._creds.merchant_id,
            "v-c-merchant-id": self._creds.merchant_id, "jti": str(uuid.uuid4()),
            "v-c-jwt-version": "2", "request-method": method, "request-host": self._creds.host,
            "request-resource-path": path,
        }
        if method in ("POST", "PUT", "PATCH") and body is not None:
            claims["digest"] = body_digest(body)
            claims["digestAlgorithm"] = "SHA-256"
        if response_mle:
            # Opt-in, as in the adapter this was ported from: asks Cybersource to encrypt
            # the answer to our response key.
            claims["v-c-response-mle-kid"] = self._creds.response_kid
        token = await jws_rs256(claims, self._signer, {"alg": "RS256", "typ": "JWT", "kid": self._creds.signing_kid})
        return f"Bearer {token}"

    def _decrypt(self, compact: str) -> Any:
        header, plaintext = jwe_decrypt(compact, self._creds.response_key)
        if str(header.get("kid", "")) != self._creds.response_kid:
            raise JoseError("encrypted response is not addressed to our response key")
        return json.loads(plaintext)

    def encrypt_request(self, payload: dict | None) -> str:
        """``payload`` as a compact JWE to Visa Acceptance's request-encryption certificate."""
        if payload is None:
            raise ValueError("an encrypted request needs a body")
        key = self._creds.request_encryption_key
        if key is None or not self._creds.request_encryption_kid:
            raise CredentialError("the signing bundle has no request-encryption certificate")
        header = {"alg": "RSA-OAEP-256", "enc": "A256GCM", "cty": "JWT",
                  "kid": self._creds.request_encryption_kid, "iat": int(self._clock())}
        return jwe_encrypt(json.dumps(payload, separators=(",", ":")).encode("utf-8"), key, header)

    async def call(self, operation: str, method: str, path: str, payload: dict | None = None, *,
                   response_mle: bool = False, request_mle: bool = False, accept: str = "") -> ProviderAnswer:
        """One request, answered or not. With ``request_mle`` the body is encrypted to Visa
        Acceptance's request-encryption certificate (message-level encryption) and sent as
        ``{"encryptedRequest": ...}``; the JWT's digest covers that encrypted body. A request
        that cannot be encrypted raises :class:`CredentialError` before anything is signed or sent."""
        method = method.upper()
        url = _sandbox_url(self._creds.host, path)
        if request_mle:
            payload = {"encryptedRequest": self.encrypt_request(payload)}
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else None
        headers = {"Accept": accept or "application/hal+json;charset=utf-8"}
        if body is not None:
            headers["Content-Type"] = "application/json;charset=utf-8"
        headers["Authorization"] = await self.authorization(method, path, body, response_mle=response_mle)
        request = self._http.build_request(method, url, content=body, headers=headers)
        if request.url.host != self._creds.host:
            raise DestinationError("destination is not the approved sandbox origin")
        started = time.monotonic()
        try:
            response = await self._http.send(request, follow_redirects=False)
        except _NOT_SENT_ERRORS as exc:
            return ProviderAnswer(operation, NOT_SENT, elapsed_ms=_ms(started), error=type(exc).__name__)
        except httpx.HTTPError as exc:
            return ProviderAnswer(operation, SENT_UNKNOWN, elapsed_ms=_ms(started), error=type(exc).__name__)
        answer = ProviderAnswer(operation, ANSWERED, status=response.status_code, elapsed_ms=_ms(started),
                                correlation_id=response.headers.get("v-c-correlation-id"))
        text = response.text
        if not text:
            return answer
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError):
            return answer
        if isinstance(parsed, dict) and isinstance(parsed.get("encryptedResponse"), str):
            try:
                parsed = self._decrypt(parsed["encryptedResponse"])
                answer.encrypted = True
            except (JoseError, ValueError, UnicodeDecodeError, RecursionError):
                answer.error = "UNREADABLE_ENCRYPTED_RESPONSE"
                parsed = None
        answer.body = parsed
        return answer


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# -- operations -----------------------------------------------------------------------

@dataclass(frozen=True)
class NetworkCredential:
    """A Visa network token and its one-time cryptogram. Held in memory for one call only."""

    number: SecretValue = field(repr=False)
    expiration_month: str = field(repr=False)
    expiration_year: str = field(repr=False)
    cryptogram: SecretValue = field(repr=False)

    def masked(self) -> str:
        digits = self.number.reveal()
        return f"token ending {digits[-4:]}" if len(digits) >= 4 else "token"


def network_token_authorization(
    *, reference: str, amount: str, currency: str, credential: NetworkCredential,
    bill_to: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The Smartpay "authorization with payment network tokens" request, capture off."""
    return {
        "clientReferenceInformation": {"code": reference},
        "processingInformation": {"capture": False, "commerceIndicator": "internet"},
        "paymentInformation": {"tokenizedCard": {
            "number": credential.number.reveal(),
            "expirationMonth": credential.expiration_month,
            "expirationYear": credential.expiration_year,
            "cryptogram": credential.cryptogram.reveal(),
            "transactionType": "1",
            "type": "001",
        }},
        "orderInformation": {
            "amountDetails": {"totalAmount": amount, "currency": currency},
            "billTo": dict(bill_to or SANDBOX_BILL_TO),
        },
    }


async def authorize(client: SandboxClient, payload: dict[str, Any]) -> ProviderAnswer:
    if payload.get("processingInformation", {}).get("capture") is not False:
        raise ValueError("authorization must set capture to false")
    return await client.call("authorize", "POST", "/pts/v2/payments", payload)


async def reverse(client: SandboxClient, transaction_id: str, *, reference: str, amount: str) -> ProviderAnswer:
    if not TRANSACTION_ID.fullmatch(transaction_id or ""):
        raise DestinationError("not a processor transaction id")
    payload = {"clientReferenceInformation": {"code": reference},
               "reversalInformation": {"amountDetails": {"totalAmount": amount}, "reason": "sandbox hold release"}}
    return await client.call("reverse", "POST", f"/pts/v2/payments/{transaction_id}/reversals", payload)


#: What a processor transaction id may look like before it goes into a request path.
TRANSACTION_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


async def retrieve(client: SandboxClient, transaction_id: str) -> ProviderAnswer:
    """Read-only."""
    if not TRANSACTION_ID.fullmatch(transaction_id or ""):
        raise DestinationError("not a processor transaction id")
    return await client.call("retrieve", "GET", f"/tss/v2/transactions/{transaction_id}")


async def search_by_reference(client: SandboxClient, reference: str) -> ProviderAnswer:
    """Read-only transaction search by merchant reference. An empty result is not proof:
    search indexes lag, so absence never settles an unknown authorization."""
    if not re.fullmatch(r"[A-Za-z0-9-]{1,50}", reference or ""):
        raise DestinationError("reference is not a merchant reference")
    payload = {"save": False, "name": "reconcile", "timezone": "UTC",
               "query": f"clientReferenceInformation.code:{reference}", "offset": 0, "limit": 20,
               "sort": "id:asc,submitTimeUtc:asc"}
    return await client.call("search", "POST", "/tss/v2/searches", payload)


#: The Transaction Search application name of an authorization.
AUTH_APPLICATION = "ics_auth"
#: Applications that reverse, void, refund or settle an authorization. A record carrying
#: any of them is not an open authorization of ours: this code never captures.
_UNDOING_APPLICATIONS = frozenset({"ics_auth_reversal", "ics_void", "ics_credit", "ics_bill"})
_UNDOING_WORDS = ("revers", "void", "refund", "credit", "captur", "settle")
#: Words in a status that say the operation did not succeed. A record's ``status`` and each
#: application's are descriptions rather than codes, so they can only contradict success.
_FAILED_WORDS = ("declin", "reject", "invalid", "fail", "error", "review", "cancel", "pending_authentication")
#: The result codes that mean success. ``rCode`` is documented as ``-1`` error, ``0``
#: declined, ``1`` successful; reason code ``100`` is success; ``SOK`` is the success reply
#: flag in Cybersource's Simple Order naming that ``rFlag`` carries over.
_SUCCESS_RCODE, _SUCCESS_REASON, _SUCCESS_RFLAG = "1", "100", "SOK"


def _says_failure(status: str) -> bool:
    lowered = status.lower()
    return any(word in lowered for word in _FAILED_WORDS)


def _says_undone(status: str) -> bool:
    lowered = status.lower()
    return any(word in lowered for word in _UNDOING_WORDS)


def _applications(record: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    app_info = record.get("applicationInformation") if isinstance(record.get("applicationInformation"), dict) else {}
    return app_info, [a for a in app_info.get("applications") or [] if isinstance(a, dict)]


def _status_contradiction(record: dict[str, Any]) -> str:
    """What the record's stated statuses contradict in an open, successful authorization, or ``""``.

    A status is stated in three places — the record's own ``status``, its
    ``applicationInformation.status``, and each application's ``status`` — and each is a
    description, so it can only contradict, never establish. Any of them reporting a
    reversal, void, refund, credit, capture or settlement is a lifecycle contradiction; any
    reporting a failure, decline, review or cancellation is an unsuccessful status. An
    authorization application's failure words are its result, judged with its codes by
    :func:`_result_of`, so they are not counted twice here."""
    app_info, applications = _applications(record)
    statuses = [_text(record.get("status")), _text(app_info.get("status"))]
    auth_statuses = [_text(a.get("status")) for a in applications if _text(a.get("name")).lower() == AUTH_APPLICATION]
    statuses += [_text(a.get("status")) for a in applications if _text(a.get("name")).lower() != AUTH_APPLICATION]
    if any(_says_undone(s) for s in statuses + auth_statuses):
        return "reversed_voided_refunded_or_captured"
    if any(_says_failure(s) for s in statuses):
        return "status_not_successful"
    return ""


def _result_of(fields: dict[str, Any]) -> str:
    """Whether one application's result fields agree on success: ``""`` when every field present
    says success and at least one code does; otherwise why not. One positive field never
    outweighs another that says the opposite."""
    rcode, reason = _text(fields.get("rCode")), _text(fields.get("reasonCode"))
    rflag, status = _text(fields.get("rFlag")).upper(), _text(fields.get("status"))
    if not rcode and not reason:
        return "authorization_result_missing"
    agreeing = ((not rcode or rcode == _SUCCESS_RCODE) and (not reason or reason == _SUCCESS_REASON)
                and (not rflag or rflag == _SUCCESS_RFLAG) and not _says_failure(status))
    if agreeing:
        return ""
    partly = rcode == _SUCCESS_RCODE or reason == _SUCCESS_REASON or rflag == _SUCCESS_RFLAG
    return "authorization_result_inconsistent" if partly else "authorization_not_successful"


def _text(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int)) else ""


def _amount(value: Any) -> Decimal | None:
    try:
        return Decimal(_text(value)) if _text(value) else None
    except (ArithmeticError, ValueError):
        return None


def authorization_mismatches(
    record: Any, *, reference: str, merchant_id: str, amount: str, currency: str,
) -> list[str]:
    """Why a Transaction Search or Retrieve record is *not* exactly our authorization.

    Empty means every criterion held: the record names this attempt's exact reference and
    our merchant; it is an authorization (``ics_auth``) whose result fields all agree it
    succeeded — ``rCode`` 1, reason ``100``, reply flag ``SOK``, no failure in its status,
    each where present, and at least one code present — with any record-level result fields
    agreeing too; no status the record states — its own, its application information's or
    any application's — reports a failure, a reversal, a void, a refund or a capture, and no
    application undoes it; its total and currency equal the purchase's; and, where the
    processor reports the authorized amount, it is the whole amount. A field the record does
    not carry fails its criterion: absence is never agreement. Field names follow
    Cybersource's Transaction Search and Details API.
    """
    if not isinstance(record, dict):
        return ["not_a_record"]
    out: list[str] = []
    client_ref = record.get("clientReferenceInformation") if isinstance(record.get("clientReferenceInformation"), dict) else {}
    if _text(client_ref.get("code")) != reference:
        out.append("reference")
    if not merchant_id or _text(record.get("merchantId")) != merchant_id:
        out.append("merchant")
    app_info, applications = _applications(record)
    names = {_text(a.get("name")).lower() for a in applications}
    auths = [a for a in applications if _text(a.get("name")).lower() == AUTH_APPLICATION]
    if not auths:
        out.append("operation")
    else:
        results = [_result_of(a) for a in auths]
        # Record-level result fields are not required, but where present they may not contradict.
        level = {k: app_info.get(k) for k in ("rCode", "reasonCode", "rFlag") if _text(app_info.get(k))}
        if level and _result_of({"rCode": _SUCCESS_RCODE, **level}):
            results.append("authorization_result_inconsistent")
        failed = [r for r in results if r]
        if failed:
            out.append("authorization_result_inconsistent"
                       if len(failed) < len(results) or "authorization_result_inconsistent" in failed
                       else failed[0])
    contradiction = _status_contradiction(record)
    if names & _UNDOING_APPLICATIONS or contradiction == "reversed_voided_refunded_or_captured":
        out.append("reversed_voided_refunded_or_captured")
    elif contradiction:
        out.append(contradiction)
    order = record.get("orderInformation") if isinstance(record.get("orderInformation"), dict) else {}
    details = order.get("amountDetails") if isinstance(order.get("amountDetails"), dict) else {}
    expected = _amount(amount)
    total = _amount(details.get("totalAmount"))
    if expected is None or total is None or total != expected:
        out.append("amount")
    if not currency or _text(details.get("currency")).upper() != currency.upper():
        out.append("currency")
    authorized = _amount(details.get("authorizedAmount"))
    if authorized is not None and expected is not None and authorized != expected:
        out.append("partial_authorization")
    return out


def undoes_authorization(record: Any) -> bool:
    """Whether a Transaction Search or Details record reverses, voids, refunds or captures: by an
    application that does, or by any status it states saying so."""
    if not isinstance(record, dict):
        return False
    _, applications = _applications(record)
    names = {_text(a.get("name")).lower() for a in applications}
    return bool(names & _UNDOING_APPLICATIONS) or _status_contradiction(record) == "reversed_voided_refunded_or_captured"


def _names(value: Any, transaction_id: str, *, top: bool = True) -> bool:
    """Whether ``value`` names ``transaction_id`` anywhere — as a value or a link's last path
    segment — other than as its own top-level ``id``."""
    if isinstance(value, dict):
        return any(_names(v, transaction_id, top=False) for k, v in value.items() if not (top and k == "id"))
    if isinstance(value, list):
        return any(_names(v, transaction_id, top=False) for v in value)
    if isinstance(value, str):
        return value == transaction_id or value.rstrip("/").endswith("/" + transaction_id) or (
            "/" + transaction_id + "/") in value
    return False


def related_records(records: list[Any], authorization: dict[str, Any], *, reference: str) -> list[dict[str, Any]]:
    """The records, other than ``authorization`` itself, that concern the same attempt.

    Related means carrying the attempt's exact merchant reference, or naming the
    authorization's transaction id (a reversal's link to the original, for instance).
    A record about another reference that names nothing of ours is not related.
    """
    transaction = _text(authorization.get("id"))
    out = []
    for record in records:
        if record is authorization or not isinstance(record, dict):
            continue
        if transaction and _text(record.get("id")) == transaction:
            continue
        client_ref = record.get("clientReferenceInformation") if isinstance(record.get("clientReferenceInformation"), dict) else {}
        if _text(client_ref.get("code")) == reference or (transaction and _names(record, transaction)):
            out.append(record)
    return out


def linked_transactions(record: Any) -> list[str]:
    """The transactions a Transaction Details record links to as related, other than itself.

    Read from ``_links.relatedTransactions``, the list of ``{href, method}`` links the
    Details API returns for a transaction that later ones — a reversal, a capture, a
    refund — refer back to. A reference search only finds records that carry the
    attempt's own reference; this is how the authorization's own record says something
    else happened to it. A link whose target cannot be read is returned as
    ``"unreadable"``: an unidentified related transaction is still a related transaction.
    """
    if not isinstance(record, dict):
        return []
    links = record.get("_links") if isinstance(record.get("_links"), dict) else {}
    related = links.get("relatedTransactions")
    if related in (None, [], {}, ""):
        return []
    own = _text(record.get("id"))
    out: list[str] = []
    for link in related if isinstance(related, list) else [related]:
        href = _text(link.get("href")) if isinstance(link, dict) else ""
        target = href.rstrip("/").rsplit("/", 1)[-1] if href else ""
        if not TRANSACTION_ID.fullmatch(target):
            out.append("unreadable")
        elif target != own:
            out.append(target)
    return out


@dataclass(frozen=True)
class ProcessorResult:
    state: str
    exposure: str
    provider_status: str | None
    reason: str | None
    transaction_id: str | None
    authorized_amount: str | None = None
    currency: str | None = None
    #: The processor's own response fields, reported to Visa as they came. Never invented.
    response_code: str | None = None
    approval_code: str | None = None
    network_transaction_id: str | None = None


def _reason(body: Any) -> str | None:
    if isinstance(body, dict):
        info = body.get("errorInformation") or {}
        return body.get("reason") or info.get("reason")
    return None


def _processor_fields(body: dict[str, Any]) -> dict[str, str | None]:
    info = body.get("processorInformation") or {}
    if not isinstance(info, dict):
        return {"response_code": None, "approval_code": None, "network_transaction_id": None}
    def text(key: str) -> str | None:
        value = info.get(key)
        return str(value) if isinstance(value, (str, int)) and str(value) else None
    return {
        "response_code": text("responseCode"),
        "approval_code": text("approvalCode"),
        "network_transaction_id": text("networkTransactionId"),
    }


def classify_authorization(answer: ProviderAnswer) -> ProcessorResult:
    if answer.delivery == NOT_SENT:
        return ProcessorResult("NOT_SENT", "NONE", None, answer.error, None)
    if answer.delivery != ANSWERED or answer.status is None:
        return ProcessorResult("UNKNOWN", "POSSIBLE", None, answer.error, None)
    body = answer.body if isinstance(answer.body, dict) else {}
    status, reason = body.get("status"), _reason(body)
    txn = body.get("id") if isinstance(body.get("id"), str) else None
    amounts = (body.get("orderInformation") or {}).get("amountDetails") or {}
    authorized, currency = amounts.get("authorizedAmount"), amounts.get("currency")
    extra = _processor_fields(body)
    if answer.status in (200, 201):
        if status == "AUTHORIZED":
            return ProcessorResult("AUTHORIZED", "HELD", status, reason, txn, authorized, currency, **extra)
        if status in ("PARTIAL_AUTHORIZED", "AUTHORIZED_RISK_DECLINED"):
            return ProcessorResult("REVERSAL_PENDING", "HELD", status, reason, txn, authorized, currency, **extra)
        if status in ("AUTHORIZED_PENDING_REVIEW", "PENDING_REVIEW"):
            return ProcessorResult("PENDING_REVIEW", "HELD", status, reason, txn, authorized, currency, **extra)
        if status == "DECLINED":
            exposure = "NOT_AUTHORIZED" if reason in NOT_AUTHORIZED_DECLINES else "POSSIBLE"
            return ProcessorResult("DECLINED", exposure, status, reason, txn, **extra)
        return ProcessorResult("UNKNOWN", "POSSIBLE", status, reason, txn, **extra)
    if answer.status == 400:
        exposure = "NOT_AUTHORIZED" if reason in NOT_AUTHORIZED_REJECTIONS else "POSSIBLE"
        return ProcessorResult("REJECTED", exposure, status, reason, txn)
    if answer.status in (401, 403):
        return ProcessorResult("REJECTED", "NOT_AUTHORIZED", status, reason or f"HTTP_{answer.status}", txn)
    return ProcessorResult("UNKNOWN", "POSSIBLE", status, reason or f"HTTP_{answer.status}", txn)


def classify_reversal(answer: ProviderAnswer) -> str:
    body = answer.body if isinstance(answer.body, dict) else {}
    if answer.ok and body.get("status") == "REVERSED":
        return "REVERSED"
    if answer.delivery == NOT_SENT:
        return "NOT_SENT"
    return "UNRESOLVED"
