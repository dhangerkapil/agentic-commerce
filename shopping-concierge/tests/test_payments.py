"""The payment rail's own controls, against fakes on the wire.

Every provider here is an ``httpx.MockTransport``. Nothing in this file contacts Visa,
Cybersource or Azure, and nothing here is evidence that the live sandbox works. It is
evidence that this code keeps its rules whatever the sandbox does: token shape, secrecy
and expiry; isolation by tenant, organization, person and conversation; genuine
assurance; no replay of anything that issues, authorizes or reports; and the DELETE
lifecycle of every MCP session.

The instruction documents some tests write directly stand in for the one step only the
consumer and Visa can perform, the passkey ceremony and the instruction it creates.
Production code has no way to write one: ``assurance.accept_ceremony`` refuses.

Identical in both applications apart from the package name.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import json
import os
import pickle
import time
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from shopping_concierge import config as app_config
from shopping_concierge import identity, store, telemetry
from shopping_concierge.payments import (
    assurance,
    contract,
    jose,
    jwks,
    ledger,
    mcp,
    principal,
    processor,
    provider,
    readiness,
)
from shopping_concierge.payments import settings as psettings
from shopping_concierge.payments import token as ptoken
from shopping_concierge.payments.keyvault import MemorySecretSource
from shopping_concierge.payments.secret import SecretValue

PACKAGE_DIR = Path(provider.__file__).resolve().parent
TENANT = "11111111-2222-3333-4444-555555555555"
OTHER_TENANT = "99999999-8888-7777-6666-555555555555"
ORG = "contoso"
BASE = "https://sandbox.mcp.visa.com"
MERCHANT = "Test Merchant"
USER = "user-1"
SESSION = "conv-1"
BUSINESS_REF = "ord-0123456789abcdef01234567"
TOKEN_NUMBER = "4895370012003478"
CRYPTOGRAM = "AceY+igABPs3jdwNaDg3MAACAAA="
VIC_BUNDLE = {
    "mle-key-id": "mle-kid-123",
    "vic-api-key": "vic-key-AAAA1111",
    "vic-api-key-ss": "vic-shared-secret-BBBB2222",
    "mle-server-cert": "mle-server-cert-DDDD4444",
    "mle-private-key": "mle-private-key-EEEE5555",
    "external-client-id": "client-1",
    "external-app-id": "app-1",
}
VTS_BUNDLE = {"vts-api-key": "vts-key-FFFF6666", "vts-api-key-ss": "vts-shared-secret-GGGG7777"}
CONSUMER_KEY = "consumer-key-CCCC3333"
#: Values that must never be written anywhere: credentials, the consumer-id key and the
#: issued network token and cryptogram.
SECRETS = (
    "vic-key-AAAA1111", "vic-shared-secret-BBBB2222", "mle-private-key-EEEE5555",
    "vts-key-FFFF6666", "vts-shared-secret-GGGG7777", CONSUMER_KEY, TOKEN_NUMBER, CRYPTOGRAM,
)
#: Every claim Visa's public token manager can put in a token (github.com/visa/ai at 1c544e5c).
TOOLKIT_CLAIMS = {
    "vdp_vic_apikey", "vdp_vic_apikey_ss", "vdp_vts_apikey", "vdp_vts_apikey_ss",
    "mle_server_cert_value", "mle_private_key_value", "mle_key_id", "external_client_id",
    "external_app_id", "authorization", "relationship_id", "iat", "exp", "iss", "aud", "jti",
}
TOOLS = [
    {"name": "get-transaction-credentials",
     "inputSchema": {"type": "object", "properties": {"instructionId": {"type": "string"}}}},
    {"name": "confirmations",
     "inputSchema": {"type": "object", "properties": {"confirmationData": {"type": "array"}}}},
    {"name": "initiate-purchase-instruction",
     "inputSchema": {"type": "object", "properties": {"mandates": {"type": "array"}}}},
    {"name": "enroll-card", "inputSchema": {"type": "object"}},
    {"name": "something-new", "inputSchema": {"type": "object"}},
]
PINS = {t["name"]: contract.fingerprint(t["inputSchema"]) for t in TOOLS if t["name"] in provider.PURCHASE_TOOLS}


# --------------------------------------------------------------------------------
# Keys, certificates and the wire
# --------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def keys() -> dict[str, rsa.RSAPrivateKey]:
    def make() -> rsa.RSAPrivateKey:
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    return {"signer": make(), "visa": make(), "cybs_sign": make(), "cybs_resp": make()}


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _cert(key: rsa.RSAPrivateKey, *, start_days: int = -1, days: int = 30) -> x509.Certificate:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sandbox.mcp.visa.com")])
    return (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(_utcnow() + dt.timedelta(days=start_days))
        .not_valid_after(_utcnow() + dt.timedelta(days=start_days + days))
        .sign(key, hashes.SHA256())
    )


def _b64int(value: int) -> str:
    return jose.b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _jwk(key: rsa.RSAPrivateKey, cert: x509.Certificate, *, kid: str = "visa-enc-1",
         numbers_from: rsa.RSAPrivateKey | None = None) -> dict:
    numbers = (numbers_from or key).public_key().public_numbers()
    return {
        "kty": "RSA", "use": "enc", "kid": kid, "n": _b64int(numbers.n), "e": _b64int(numbers.e),
        "x5c": [base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")],
    }


def _jwks(*published: dict, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == BASE + "/.well-known/jwks"
        return httpx.Response(status, json={"keys": list(published)})

    return httpx.MockTransport(handler)


def _encryption(keys: dict) -> jwks.EncryptionKey:
    return jwks._validate(_jwk(keys["visa"], _cert(keys["visa"])), pinned_sha256="", now=_utcnow())


def _vault(*, org: str = ORG, drop: tuple[str, ...] = (), vts: bool = False, consumer: bool = True) -> MemorySecretSource:
    items = dict(VIC_BUNDLE, **(VTS_BUNDLE if vts else {}))
    values = {f"visa-{org}-{name}": value for name, value in items.items() if name not in drop}
    if consumer:
        values[f"visa-{org}-consumer-key"] = CONSUMER_KEY
    return MemorySecretSource(values)


def _rpc(body: dict, result: dict | None = None, *, error: dict | None = None) -> dict:
    message: dict = {"jsonrpc": "2.0", "id": body["id"]}
    if error is not None:
        message["error"] = error
    else:
        message["result"] = result
    return message


def _tool_ok(body: dict, data: dict, *, sse: bool = False, is_error: bool = False) -> httpx.Response:
    result: dict = {"content": [{"type": "text", "text": json.dumps(data)}]}
    if is_error:
        result["isError"] = True
    if sse:
        frame = "event: message\ndata: " + json.dumps(_rpc(body, result)) + "\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frame.encode())
    return httpx.Response(200, json=_rpc(body, result))


def _raise(exc_type: type[Exception]):
    def handler(request: httpx.Request, body: dict) -> httpx.Response:
        raise exc_type("simulated", request=request)

    return handler


class FakeMcp:
    """Visa's MCP endpoint, as far as this code can observe it."""

    def __init__(self, *, session_id: str = "mcp-sess-1", protocol: str = "2025-06-18") -> None:
        self.session_id = session_id
        self.protocol = protocol
        self.tools = list(TOOLS)
        self.init_status = 200
        self.init_error: dict | None = None
        self.list_failures = 0
        self.delete_status = 200
        self.delete_error: type[Exception] | None = None
        #: An async handler for DELETE, for tests that hold the answer back.
        self.delete_hook = None
        self.handlers: dict = {}
        self.posts: list[tuple[dict, dict]] = []
        self.deletes: list[dict] = []

    def __call__(self, request: httpx.Request):
        assert str(request.url) == BASE + "/mcp", request.url
        headers = {k.lower(): v for k, v in request.headers.items()}
        if request.method == "DELETE":
            self.deletes.append(headers)
            if self.delete_hook is not None:
                return self.delete_hook(request)
            if self.delete_error is not None:
                raise self.delete_error("simulated", request=request)
            return httpx.Response(self.delete_status)
        body = json.loads(request.content)
        self.posts.append((headers, body))
        method = body.get("method")
        if method == "initialize":
            issued = {"mcp-session-id": self.session_id} if self.session_id else {}
            if self.init_status != 200:
                return httpx.Response(self.init_status, headers=issued)
            if self.init_error is not None:
                return httpx.Response(200, headers=issued, json=_rpc(body, error=self.init_error))
            return httpx.Response(200, headers=issued, json=_rpc(body, {
                "protocolVersion": self.protocol, "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-visa-mcp", "version": "0"},
            }))
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            if self.list_failures:
                self.list_failures -= 1
                return httpx.Response(503)
            return httpx.Response(200, json=_rpc(body, {"tools": self.tools}))
        if method == "tools/call":
            return self.handlers[body["params"]["name"]](request, body)
        return httpx.Response(400)

    def methods(self) -> list[str]:
        return [body.get("method") for _, body in self.posts]

    def calls(self, name: str) -> list[dict]:
        return [b for _, b in self.posts if b.get("method") == "tools/call" and b["params"]["name"] == name]


def _minted(*, ttl: int = 900, now: float | None = None) -> ptoken.MintedToken:
    issued = int(now if now is not None else time.time())
    return ptoken.MintedToken(
        token=SecretValue("opaque-bearer-token"), issued_at=issued, expires_at=issued + ttl,
        jti="jti-test", purpose=ptoken.VIC, kid="mle-kid-123",
    )


def _session(fake: FakeMcp, *, token: ptoken.MintedToken | None = None, clock=time.time,
             timeout_s: float = 5.0) -> mcp.McpSession:
    return mcp.McpSession(
        base_url=BASE, token=token or _minted(), owner=mcp.SessionOwner(TENANT, ORG, "app", SESSION),
        transport=httpx.MockTransport(fake), timeout_s=timeout_s, clock=clock,
    )


# --------------------------------------------------------------------------------
# Secrets
# --------------------------------------------------------------------------------

def test_a_secret_value_never_prints_and_never_pickles():
    secret = SecretValue("s3cr3t-value")
    for rendering in (repr(secret), str(secret), f"{secret}", "{}".format(secret), f"{secret!r}"):
        assert "s3cr3t" not in rendering
    assert secret.reveal() == "s3cr3t-value"
    assert secret == SecretValue("s3cr3t-value")
    assert secret != SecretValue("another-value")
    with pytest.raises(TypeError):
        pickle.dumps(secret)


# --------------------------------------------------------------------------------
# Tokens: the toolkit's shape, signed by us, sealed to Visa, scoped to a purpose
# --------------------------------------------------------------------------------

async def test_a_vic_token_is_the_toolkits_shape_signed_by_us_and_sealed_to_visa(keys):
    encryption = _encryption(keys)
    bundle = await ptoken.load_bundle(_vault(vts=True), ORG)
    minted = await ptoken.mint(
        bundle, jose.LocalSigner(keys["signer"]), encryption,
        base_url=BASE, purpose=ptoken.VIC, lifetime_s=900, now=1_900_000_000,
    )
    compact = minted.token.reveal()
    assert all(value not in compact for value in SECRETS)
    assert compact not in repr(minted)

    header, inner = jose.jwe_decrypt(compact, keys["visa"])
    assert header == {"alg": "RSA-OAEP-256", "enc": "A256GCM", "x5c": [encryption.x5c_leaf],
                      "kid": "mle-kid-123", "typ": "JWT"}
    signed_header, claims = jose.verify_jws_rs256(inner.decode("ascii"), keys["signer"].public_key())
    assert signed_header == {"alg": "RS256", "typ": "JWT"}
    assert set(claims) <= TOOLKIT_CLAIMS
    assert claims["vdp_vic_apikey"] == VIC_BUNDLE["vic-api-key"]
    assert claims["vdp_vic_apikey_ss"] == VIC_BUNDLE["vic-api-key-ss"]
    assert claims["mle_key_id"] == "mle-kid-123"
    assert (claims["iat"], claims["exp"]) == (1_900_000_000, 1_900_000_900)
    assert claims["iss"] == claims["aud"] == BASE
    assert claims["jti"] == minted.jti
    # A VIC token carries no VTS secret, whatever else the vault holds.
    assert "vdp_vts_apikey" not in claims and "vdp_vts_apikey_ss" not in claims
    assert (minted.kid, minted.purpose, minted.expires_at) == ("mle-kid-123", "vic", 1_900_000_900)


async def test_a_discovery_token_carries_the_key_id_and_no_api_secret(keys):
    bundle = await ptoken.load_bundle(_vault(vts=True), ORG)
    minted = await ptoken.mint(
        bundle, jose.LocalSigner(keys["signer"]), _encryption(keys),
        base_url=BASE, purpose=ptoken.DISCOVERY, lifetime_s=600,
    )
    _, inner = jose.jwe_decrypt(minted.token.reveal(), keys["visa"])
    _, claims = jose.verify_jws_rs256(inner.decode("ascii"), keys["signer"].public_key())
    assert set(claims) == {"mle_key_id", "iat", "exp", "iss", "aud", "jti"}


async def test_a_missing_credential_is_refused_by_name_and_never_padded(keys):
    signer, encryption = jose.LocalSigner(keys["signer"]), _encryption(keys)
    bundle = await ptoken.load_bundle(_vault(drop=("vic-api-key-ss",)), ORG)
    with pytest.raises(ptoken.TokenError) as refused:
        await ptoken.mint(bundle, signer, encryption, base_url=BASE, purpose=ptoken.VIC, lifetime_s=900)
    assert "vic-api-key-ss" in str(refused.value)
    assert all(value not in str(refused.value) for value in SECRETS)
    # No VTS items at all: a VTS token is refused, and discovery does not need them.
    with pytest.raises(ptoken.TokenError):
        await ptoken.mint(bundle, signer, encryption, base_url=BASE, purpose=ptoken.VTS, lifetime_s=900)
    await ptoken.mint(bundle, signer, encryption, base_url=BASE, purpose=ptoken.DISCOVERY, lifetime_s=900)


@pytest.mark.parametrize("lifetime", [0, 59, 60, 119, 3601, 86400])
async def test_a_token_lives_two_minutes_to_an_hour(keys, lifetime):
    bundle = await ptoken.load_bundle(_vault(), ORG)
    with pytest.raises(ptoken.TokenError):
        await ptoken.mint(bundle, jose.LocalSigner(keys["signer"]), _encryption(keys),
                          base_url=BASE, purpose=ptoken.VIC, lifetime_s=lifetime)


async def test_the_shortest_token_allowed_is_usable_when_it_is_issued(keys):
    """Codex's offline probe: a 60-second token was accepted by the settings and expired by
    the 60-second refresh margin the moment it was minted. The floor is now above the margin."""
    assert psettings.MIN_TOKEN_LIFETIME_S > psettings.TOKEN_REFRESH_MARGIN_S
    bundle = await ptoken.load_bundle(_vault(), ORG)
    minted = await ptoken.mint(bundle, jose.LocalSigner(keys["signer"]), _encryption(keys), base_url=BASE,
                               purpose=ptoken.VIC, lifetime_s=psettings.MIN_TOKEN_LIFETIME_S, now=1_900_000_000)
    assert not minted.expired(1_900_000_000)
    assert minted.expired(1_900_000_000 + psettings.MIN_TOKEN_LIFETIME_S - psettings.TOKEN_REFRESH_MARGIN_S)


async def test_a_token_counts_as_expired_from_the_refresh_margin(keys):
    bundle = await ptoken.load_bundle(_vault(), ORG)
    minted = await ptoken.mint(bundle, jose.LocalSigner(keys["signer"]), _encryption(keys),
                               base_url=BASE, purpose=ptoken.VIC, lifetime_s=900, now=1_900_000_000)
    assert not minted.expired(1_900_000_000 + 900 - 61)
    assert minted.expired(1_900_000_000 + 900 - 60)
    assert minted.expired(1_900_000_000 + 901)


# --------------------------------------------------------------------------------
# Visa's encryption key
# --------------------------------------------------------------------------------

async def test_visas_key_is_used_only_after_its_certificate_checks_out(keys):
    cert = _cert(keys["visa"])
    transport = _jwks(_jwk(keys["visa"], cert))
    key = await jwks.encryption_key(transport=transport, use_cache=False)
    assert key.kid == "visa-enc-1"
    assert key.cert_sha256 == hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    # The optional pin: the right certificate is accepted, any other refused.
    await jwks.encryption_key(transport=transport, pinned_sha256=key.cert_sha256, use_cache=False)
    with pytest.raises(jwks.JwksError, match="pin"):
        await jwks.encryption_key(transport=transport, pinned_sha256="0" * 64, use_cache=False)


@pytest.mark.parametrize("case", [
    "modulus_mismatch", "expired", "not_yet_valid", "small_key", "wrong_kid", "no_x5c", "http_500", "empty",
])
async def test_a_key_that_fails_a_check_is_never_used(keys, case):
    cert = _cert(keys["visa"])
    published = [_jwk(keys["visa"], cert)]
    expected_kid, status = "", 200
    if case == "modulus_mismatch":
        published = [_jwk(keys["visa"], cert, numbers_from=keys["signer"])]
    elif case == "expired":
        published = [_jwk(keys["visa"], _cert(keys["visa"], start_days=-40, days=30))]
    elif case == "not_yet_valid":
        published = [_jwk(keys["visa"], _cert(keys["visa"], start_days=5))]
    elif case == "small_key":
        small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        published = [_jwk(small, _cert(small))]
    elif case == "wrong_kid":
        expected_kid = "some-other-kid"
    elif case == "no_x5c":
        published = [{k: v for k, v in published[0].items() if k != "x5c"}]
    elif case == "http_500":
        status = 500
    elif case == "empty":
        published = []
    with pytest.raises(jwks.JwksError):
        await jwks.encryption_key(transport=_jwks(*published, status=status),
                                  expected_kid=expected_kid, use_cache=False)


async def test_only_visas_sandbox_origin_is_asked_for_a_key():
    with pytest.raises(jwks.JwksError):
        await jwks.encryption_key(base_url="https://example.com", use_cache=False)


# --------------------------------------------------------------------------------
# The MCP session: opened once, bearer on every request, DELETEd once
# --------------------------------------------------------------------------------

async def test_a_session_is_opened_used_and_deleted_with_the_bearer_on_every_request():
    fake = FakeMcp()
    fake.handlers["get-transaction-credentials"] = lambda request, body: _tool_ok(body, {"data": {"status": "ok"}})
    session = _session(fake)
    await session.open()
    assert (session.session_id, session.protocol_version) == ("mcp-sess-1", "2025-06-18")
    assert {t["name"] for t in await session.list_tools()} >= set(provider.PURCHASE_TOOLS)
    answer = await session.call_tool("get-transaction-credentials", {"instructionId": "i-1"}, mutating=True)
    assert answer.outcome() == "succeeded" and answer.payload() == {"data": {"status": "ok"}}

    closed = await session.close("completion")
    assert (closed.outcome, closed.reason, closed.http_status) == ("closed", "completion", 200)
    assert closed.remote_deletion_confirmed
    assert closed.session_ref == mcp.session_ref("mcp-sess-1") and "mcp-sess-1" not in closed.session_ref
    assert fake.methods() == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    every = [headers for headers, _ in fake.posts] + fake.deletes
    assert all(h["authorization"] == "Bearer opaque-bearer-token" for h in every)
    after_initialize = [h for h, body in fake.posts if body["method"] != "initialize"] + fake.deletes
    assert all(h.get("mcp-session-id") == "mcp-sess-1" for h in after_initialize)
    assert all(h.get("mcp-protocol-version") == "2025-06-18" for h in after_initialize)
    # Closing again is the same answer and no second DELETE.
    assert await session.close("shutdown") is closed
    assert len(fake.deletes) == 1


@pytest.mark.parametrize(("status", "outcome"), [
    (404, "already_gone"), (405, "close_unsupported"), (500, "close_unconfirmed"), (401, "close_unconfirmed"),
])
async def test_a_delete_that_is_not_acknowledged_is_recorded_as_such(status, outcome):
    fake = FakeMcp()
    fake.delete_status = status
    session = _session(fake)
    await session.open()
    closed = await session.close("completion")
    assert (closed.outcome, closed.http_status) == (outcome, status)
    assert not closed.remote_deletion_confirmed


async def test_a_delete_lost_in_transit_is_unconfirmed():
    fake = FakeMcp()
    fake.delete_error = httpx.ReadTimeout
    session = _session(fake)
    await session.open()
    closed = await session.close("completion")
    assert (closed.outcome, closed.http_status, closed.remote_deletion_confirmed) == ("close_unconfirmed", None, False)


async def test_a_server_that_issues_no_session_id_is_recorded_and_sent_no_delete():
    fake = FakeMcp(session_id="")
    session = _session(fake)
    await session.open()
    closed = await session.close("completion")
    assert closed.outcome == "no_session_id" and fake.deletes == []


async def test_a_failed_initialize_that_issued_a_session_still_deletes_it():
    fake = FakeMcp()
    fake.init_error = {"code": -32603, "message": "internal"}
    session = _session(fake)
    with pytest.raises(mcp.McpError):
        await session.open()
    assert fake.methods() == ["initialize"]
    assert len(fake.deletes) == 1 and session.close_result.reason == "initialize_failed"


async def test_initialize_is_attempted_exactly_once():
    fake = FakeMcp(session_id="")
    fake.init_status = 503
    with pytest.raises(mcp.McpError):
        await _session(fake).open()
    assert fake.methods() == ["initialize"] and fake.deletes == []


# Codex's offline transport probes (23 October), one test each: the DELETE is keyed on a
# session id the server issued, not on how far opening got, and a close that could not be
# confirmed is never later reported as "nothing was opened".

class _BodyNeverArrives(httpx.AsyncByteStream):
    def __init__(self, started: asyncio.Event) -> None:
        self.started = started

    async def __aiter__(self):
        self.started.set()
        await asyncio.Event().wait()
        yield b""


class _BodyLost(httpx.AsyncByteStream):
    async def __aiter__(self):
        raise httpx.ReadError("the body was lost in transit")
        yield b""


def _initialized(body: dict) -> httpx.Response:
    return httpx.Response(200, headers={"mcp-session-id": "issued-1"}, json=_rpc(body, {
        "protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "0"}}))


async def test_a_session_id_from_an_initialize_cancelled_after_its_headers_is_still_deleted():
    seen: list[str] = []
    started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            seen.append("DELETE")
            return httpx.Response(204)
        seen.append(json.loads(request.content)["method"])
        return httpx.Response(200, headers={"mcp-session-id": "issued-1", "content-type": "application/json"},
                              stream=_BodyNeverArrives(started))

    session = _session(handler)
    opening = asyncio.create_task(session.open())
    await asyncio.wait_for(started.wait(), 5)
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    closed = await session.close("open_failed")
    assert seen == ["initialize", "DELETE"]
    assert (closed.outcome, closed.reason, closed.remote_deletion_confirmed) == ("closed", "initialize_interrupted", True)


async def test_a_delete_whose_caller_was_cancelled_is_never_reported_as_not_opened():
    seen: list[str] = []
    started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            seen.append("DELETE")
            started.set()
            await asyncio.Event().wait()
        body = json.loads(request.content)
        seen.append(body["method"])
        return _initialized(body) if body["method"] == "initialize" else httpx.Response(202)

    session = _session(handler, timeout_s=0.5)
    await session.open()
    closing = asyncio.create_task(session.close("completion"))
    await asyncio.wait_for(started.wait(), 5)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    interim = session.close_result
    assert (interim.outcome, interim.cancelled, interim.remote_session_possible) == ("close_unconfirmed", True, True)
    # The second close waits for the same DELETE, within its bound; it sends no other.
    again = await session.close("second_cleanup")
    assert (again.outcome, again.remote_deletion_confirmed) == ("close_unconfirmed", False)
    assert seen.count("DELETE") == 1
    assert (await session.close("third")).outcome == "close_unconfirmed"


async def test_an_initialize_whose_body_was_lost_after_its_session_id_is_deleted_once():
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            seen.append("DELETE")
            return httpx.Response(204)
        body = json.loads(request.content)
        seen.append(body["method"])
        return httpx.Response(200, headers={"mcp-session-id": "issued-1", "content-type": "application/json"},
                              stream=_BodyLost())

    session = _session(handler)
    with pytest.raises(mcp.McpError):
        await session.open()
    closed = await session.close("completion")
    assert seen == ["initialize", "DELETE"]
    assert closed.outcome == "closed"


async def test_an_initialize_lost_before_any_session_id_is_unknown_not_unopened():
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        raise httpx.ReadError("lost after it was sent", request=request)

    session = _session(handler)
    with pytest.raises(mcp.McpError):
        await session.open()
    closed = await session.close("open_failed")
    assert seen == ["POST"]
    assert (closed.outcome, closed.remote_session_possible, closed.remote_deletion_confirmed) == (
        "open_unknown", True, False)
    assert (await session.close("again")).outcome == "open_unknown"


async def test_an_unsupported_protocol_version_is_closed_and_never_used():
    fake = FakeMcp(protocol="1999-01-01")
    with pytest.raises(mcp.McpError):
        await _session(fake).open()
    assert len(fake.deletes) == 1 and "tools/list" not in fake.methods()


async def test_an_expired_token_opens_nothing():
    fake = FakeMcp()
    session = _session(fake, token=_minted(ttl=30))
    with pytest.raises(mcp.McpError):
        await session.open()
    assert fake.posts == [] and fake.deletes == []
    assert (await session.close("completion")).outcome == "not_opened"


async def test_a_token_that_runs_out_mid_session_sends_nothing_more():
    now = [time.time()]
    fake = FakeMcp()
    fake.handlers["confirmations"] = lambda request, body: _tool_ok(body, {})
    session = _session(fake, clock=lambda: now[0])
    await session.open()
    now[0] += 900
    answer = await session.call_tool("confirmations", {}, mutating=True)
    assert (answer.delivery, answer.transport_error, answer.outcome()) == (mcp.NOT_SENT, "token_expired", "not_executed")
    assert fake.calls("confirmations") == [] and session.token_expired


async def test_a_401_is_not_executed_and_never_retried_even_for_a_read():
    fake = FakeMcp()
    fake.handlers["get-transaction-credentials"] = lambda request, body: httpx.Response(401)
    session = _session(fake)
    await session.open()
    answer = await session.call_tool("get-transaction-credentials", {}, mutating=False)
    assert answer.auth_rejected and answer.outcome() == "not_executed"
    assert len(fake.calls("get-transaction-credentials")) == 1


@pytest.mark.parametrize(("handler", "outcome"), [
    (lambda request, body: httpx.Response(503), "unknown"),
    (_raise(httpx.ReadTimeout), "unknown"),
    (_raise(httpx.RemoteProtocolError), "unknown"),
    (_raise(httpx.ConnectError), "not_executed"),
    (lambda request, body: httpx.Response(200, content=b"{not json", headers={"content-type": "application/json"}), "unknown"),
    (lambda request, body: httpx.Response(200, json=_rpc(body, error={"code": -32602, "message": "params"})), "not_executed"),
    (lambda request, body: httpx.Response(200, json=_rpc(body, error={"code": -32000, "message": "server"})), "unknown"),
    (lambda request, body: httpx.Response(200, json=_rpc(body, error={"code": -32603, "message": "internal"})), "unknown"),
    (lambda request, body: _tool_ok(body, {"error": "refused"}, is_error=True), "tool_error"),
    (lambda request, body: _tool_ok(body, {"data": {}}, sse=True), "succeeded"),
], ids=["5xx", "read-timeout", "protocol-error", "connect-error", "unreadable", "rpc-invalid-params",
        "rpc-server-error", "rpc-internal-error", "tool-error", "sse"])
async def test_a_mutating_call_is_sent_once_and_its_outcome_is_only_what_was_observed(handler, outcome):
    fake = FakeMcp()
    fake.handlers["get-transaction-credentials"] = handler
    session = _session(fake)
    await session.open()
    answer = await session.call_tool("get-transaction-credentials", {"a": 1}, mutating=True)
    assert answer.outcome() == outcome
    assert answer.releases_duplicate_protection == (outcome == "not_executed")
    assert len(fake.calls("get-transaction-credentials")) == 1
    await session.close("completion")


@pytest.mark.parametrize("status", [400, 403, 404, 408, 409, 422, 429])
async def test_an_http_refusal_that_does_not_prove_non_execution_is_unknown(status):
    """Codex's offline probe: every 4xx used to read as not executed, which releases the
    protection against a repeat. Only a 401 is refused before anything runs; a 409, 422 or
    429 may follow work the server already did, so the outcome stays unknown."""
    fake = FakeMcp()
    fake.handlers["get-transaction-credentials"] = lambda request, body: httpx.Response(status)
    session = _session(fake)
    await session.open()
    answer = await session.call_tool("get-transaction-credentials", {"a": 1}, mutating=True)
    assert (answer.outcome(), answer.releases_duplicate_protection) == ("unknown", False)
    assert len(fake.calls("get-transaction-credentials")) == 1
    await session.close("completion")


async def test_a_call_that_outlives_its_deadline_is_unknown_and_not_waited_on():
    async def hang(request: httpx.Request, body: dict) -> httpx.Response:
        await asyncio.sleep(5)
        return _tool_ok(body, {})

    fake = FakeMcp()
    fake.handlers["confirmations"] = hang
    session = _session(fake, timeout_s=0.2)
    await session.open()
    started = time.monotonic()
    answer = await session.call_tool("confirmations", {}, mutating=True)
    assert answer.outcome() == "unknown" and time.monotonic() - started < 2
    assert len(fake.calls("confirmations")) == 1


async def test_a_read_only_listing_is_retried_within_bounds():
    fake = FakeMcp()
    fake.list_failures = 1
    session = _session(fake)
    await session.open()
    assert await session.list_tools()
    assert fake.methods().count("tools/list") == 2


async def test_a_listing_that_keeps_failing_gives_up_after_its_bound():
    fake = FakeMcp()
    fake.list_failures = 10
    session = _session(fake)
    await session.open()
    with pytest.raises(mcp.McpError):
        await session.list_tools()
    assert fake.methods().count("tools/list") == 3


def test_only_visas_sandbox_origin_is_spoken_to():
    with pytest.raises(mcp.McpError):
        mcp.McpSession(base_url="https://mcp.visa.com", token=_minted(),
                       owner=mcp.SessionOwner(TENANT, ORG, "app", SESSION))


# --------------------------------------------------------------------------------
# Tool contracts
# --------------------------------------------------------------------------------

def test_a_tool_is_callable_only_when_listed_implemented_pinned_and_unchanged():
    statuses = contract.assess(TOOLS, pinned=PINS)
    for name in provider.PURCHASE_TOOLS:
        assert contract.require_callable(name, statuses).name == name

    def refusal(name: str, found: dict) -> str:
        with pytest.raises(contract.ContractError) as refused:
            contract.require_callable(name, found)
        return refused.value.code

    assert refusal("initiate-purchase-instruction", statuses) == "tool_not_pinned"
    assert refusal("enroll-card", statuses) == "tool_not_allowlisted"
    assert refusal("something-new", statuses) == "tool_not_allowlisted"
    assert statuses["something-new"].notes == ["listed but not allowlisted; never called"]
    drifted = [dict(t, inputSchema={"type": "object", "properties": {"other": {}}})
               if t["name"] == "confirmations" else t for t in TOOLS]
    assert refusal("confirmations", contract.assess(drifted, pinned=PINS)) == "tool_schema_changed"
    missing = [t for t in TOOLS if t["name"] != "confirmations"]
    assert refusal("confirmations", contract.assess(missing, pinned=PINS)) == "tool_not_listed"


def test_listed_implemented_entitled_and_exercised_are_separate_facts():
    status = contract.assess(TOOLS, pinned=PINS)["get-transaction-credentials"]
    assert (status.listed, status.implemented, status.pinned, status.schema_matches) == (True, True, True, True)
    # Visa lists every tool whether or not it is entitled, so a listing proves neither.
    assert status.entitled is None and status.exercised is False


def test_nothing_is_pinned_until_a_real_discovery_has_been_reviewed():
    assert contract.pins() == {}
    assert provider.CREDENTIAL_FORMAT_PINNED is False


# --------------------------------------------------------------------------------
# Who pays: tenant, organization, person and conversation
# --------------------------------------------------------------------------------

@pytest.fixture
def tenant_env(monkeypatch):
    monkeypatch.setenv("AC_AUTH_TENANT_ID", TENANT)
    monkeypatch.setenv("AC_VISA_ORG_ID", ORG)
    app_config.reset_settings()
    psettings.reset_payment_settings()


def _identity(*, user: str = USER, tenant: str = TENANT, verified: bool = True) -> identity.Identity:
    if not verified:
        return identity.Identity(user_id=user, method=identity.DEMO, verified=False)
    return identity.Identity(user_id=user, method=identity.BEARER, verified=True,
                             issuer=f"https://login.microsoftonline.com/{tenant}/v2.0")


def test_a_demo_identity_is_never_a_paying_customer(tenant_env):
    payer = principal.bind(_identity(verified=False), SESSION)
    assert (payer.refusal(), payer.tenant_id, payer.org_id) == ("payment_identity_not_verified", "", "")
    with pytest.raises(ValueError):
        principal.consumer_id(payer, SecretValue(CONSUMER_KEY))


def test_a_customer_from_another_directory_is_not_this_organizations_consumer(tenant_env):
    assert principal.bind(_identity(tenant=OTHER_TENANT), SESSION).refusal() == "payment_org_not_bound"


def test_a_verified_customer_in_this_directory_is_bound_to_this_organization(tenant_env):
    payer = principal.bind(_identity(), SESSION)
    assert (payer.tenant_id, payer.org_id, payer.refusal()) == (TENANT, ORG, "")
    assert principal.current() is payer


def test_a_platform_principal_takes_the_tenant_the_platform_authenticated_against(tenant_env):
    caller = identity.Identity(user_id=USER, method=identity.PLATFORM, verified=True, issuer="aad")
    assert principal.bind(caller, SESSION).org_id == ORG


@pytest.mark.parametrize("session", ["", "anon-1234abcd"])
def test_a_purchase_outside_a_bound_conversation_cannot_pay(tenant_env, session):
    assert principal.bind(_identity(), session).refusal() == "payment_session_unbound"


def test_the_consumer_id_is_stable_keyed_and_says_nothing_about_the_person(tenant_env):
    key = SecretValue(CONSUMER_KEY)
    first = principal.consumer_id(principal.bind(_identity(), SESSION), key)
    assert first == principal.consumer_id(principal.bind(_identity(), "conv-2"), key)
    assert first != principal.consumer_id(principal.bind(_identity(user="user-2"), SESSION), key)
    # Another organization's key makes the same person another consumer.
    assert first != principal.consumer_id(principal.bind(_identity(), SESSION), SecretValue("another-orgs-key"))
    assert first.startswith("cid-") and USER not in first and TENANT not in first


def test_a_record_belongs_only_to_the_same_tenant_org_app_person_and_conversation(tenant_env):
    payer = principal.bind(_identity(), SESSION)
    owner = payer.owner()
    assert principal.same_owner(owner, payer)
    for field_name, other in (("tenant", OTHER_TENANT), ("org", "fabrikam"), ("app", "another-app"),
                              ("user", "user-2"), ("session", "conv-2")):
        assert not principal.same_owner(dict(owner, **{field_name: other}), payer), field_name
    assert principal.same_owner(dict(owner, session="conv-2"), payer, same_session=False)
    assert not principal.same_owner(dict(owner, tenant=""), payer)
    assert not principal.same_owner(None, payer)


def test_the_principal_is_described_without_identifiers(tenant_env):
    described = json.dumps(principal.describe(principal.bind(_identity(), SESSION)))
    assert USER not in described and SESSION not in described and TENANT not in described


# --------------------------------------------------------------------------------
# Genuine assurance
# --------------------------------------------------------------------------------

def _evidence(payer: principal.PaymentPrincipal, **changes) -> assurance.AssuranceEvidence:
    fields = dict(
        evidence_id="ev-1", owner=payer.owner(), hold_id="cnf-1", amount="120.00", currency="USD",
        merchant_name=MERCHANT, enrollment_ref="vts-token-ref-1", received_at=time.time(),
        expires_at=time.time() + 300, source=assurance.SOURCE_VISA_PASSKEY,
        verification=[{"type": "passkey", "result": "as-returned-by-visa"}], intent=assurance.INTENT_CREATE,
    )
    fields.update(changes)
    return assurance.AssuranceEvidence(**fields)


def test_no_assurance_is_accepted_while_visas_ceremony_is_not_configured(tenant_env):
    # The public sample's constant assurance block, offered as if a ceremony had produced it.
    sample = {"assuranceData": [{"verificationType": "DEVICE", "verificationEntity": "10", "methodResults": {}}]}
    payer = principal.bind(_identity(), SESSION)
    with pytest.raises(assurance.AssuranceError) as refused:
        assurance.accept_ceremony(payer, hold={"id": "cnf-1"}, intent="create", result=sample)
    assert refused.value.code == "assurance_ceremony_not_configured"
    assert assurance.ceremony_configured() is False
    demo = principal.bind(_identity(verified=False), SESSION)
    with pytest.raises(assurance.AssuranceError) as refused:
        assurance.accept_ceremony(demo, hold={"id": "cnf-1"}, intent="create", result=sample)
    assert refused.value.code == "payment_identity_not_verified"
    for intent, instruction, code in [("approve", None, "assurance_wrong_intent"),
                                      ("cancel", None, "assurance_wrong_instruction"),
                                      ("cancel", {"instructionId": ""}, "assurance_wrong_instruction")]:
        with pytest.raises(assurance.AssuranceError) as refused:
            assurance.accept_ceremony(payer, hold={"id": "cnf-1"}, intent=intent, result=sample, instruction=instruction)
        assert refused.value.code == code


@pytest.mark.parametrize(("case", "code"), [
    ("missing", "payment_assurance_required"),
    ("model_output", "assurance_not_genuine"),
    ("empty", "assurance_not_genuine"),
    ("other_person", "assurance_wrong_owner"),
    ("other_conversation", "assurance_wrong_owner"),
    ("other_tenant", "assurance_wrong_owner"),
    ("no_intent", "assurance_wrong_intent"),
    ("cancel_intent", "assurance_wrong_intent"),
    ("names_an_instruction", "assurance_wrong_intent"),
    ("other_hold", "assurance_wrong_hold"),
    ("other_amount", "assurance_wrong_amount"),
    ("other_currency", "assurance_wrong_amount"),
    ("other_merchant", "assurance_wrong_merchant"),
    ("other_card", "assurance_wrong_card"),
    ("expired", "assurance_expired"),
    ("spent", "assurance_already_used"),
])
def test_assurance_is_bound_to_consumer_intent_hold_amount_merchant_card_and_time(tenant_env, case, code):
    payer = principal.bind(_identity(), SESSION)
    owner = payer.owner()
    changes = {
        "missing": None,
        "model_output": {"source": "model_output"},
        "empty": {"verification": []},
        "other_person": {"owner": dict(owner, user="user-2")},
        "other_conversation": {"owner": dict(owner, session="conv-9")},
        "other_tenant": {"owner": dict(owner, tenant=OTHER_TENANT)},
        "no_intent": {"intent": ""},
        "cancel_intent": {"intent": assurance.INTENT_CANCEL},
        "names_an_instruction": {"instruction_ref": "visa-instr-1"},
        "other_hold": {"hold_id": "cnf-2"},
        "other_amount": {"amount": "120.01"},
        "other_currency": {"currency": "EUR"},
        "other_merchant": {"merchant_name": "Elsewhere"},
        "other_card": {"enrollment_ref": "vts-token-ref-2"},
        "expired": {"expires_at": time.time() - 1},
        "spent": {"used_by": "visa-instr-0"},
    }[case]
    evidence = None if changes is None else _evidence(payer, **changes)
    with pytest.raises(assurance.AssuranceError) as refused:
        assurance.check_for_instruction(
            evidence, principal=payer, hold_id="cnf-1", amount="120.00", currency="USD",
            merchant_name=MERCHANT, enrollment_ref="vts-token-ref-1",
        )
    assert refused.value.code == code
    # The same checks pass for evidence that matches in every respect.
    assert assurance.check_for_instruction(
        _evidence(payer), principal=payer, hold_id="cnf-1", amount="120.00", currency="USD",
        merchant_name=MERCHANT, enrollment_ref="vts-token-ref-1",
    ).evidence_id == "ev-1"


def _instruction_doc(payer: principal.PaymentPrincipal, *, created: float) -> dict:
    return {"id": provider.instruction_doc_id("cnf-1"), "owner": payer.owner(), "holdId": "cnf-1",
            "enrollmentRef": "vts-token-ref-1", "instructionId": "visa-instr-1", "createdAt": created,
            "limits": {"amount": "120.00", "currency": "USD", "merchant": MERCHANT}}


def test_cancelling_needs_fresh_unspent_assurance_given_for_exactly_that_instruction(tenant_env):
    payer = principal.bind(_identity(), SESSION)
    created = time.time()
    instruction = _instruction_doc(payer, created=created)
    fresh = dict(received_at=created + 1, intent=assurance.INTENT_CANCEL, instruction_ref="visa-instr-1")

    def code(evidence, intent: str = assurance.INTENT_CANCEL) -> str:
        with pytest.raises(assurance.AssuranceError) as refused:
            assurance.check_fresh_for_change(evidence, principal=payer, instruction=instruction, intent=intent)
        return refused.value.code

    assert code(None) == "payment_assurance_required"
    assert code(_evidence(payer, **dict(fresh, intent=assurance.INTENT_CREATE))) == "assurance_wrong_intent"
    assert code(_evidence(payer, **fresh), intent=assurance.INTENT_CREATE) == "assurance_wrong_intent"
    assert code(_evidence(payer, **dict(fresh, instruction_ref=""))) == "assurance_wrong_instruction"
    assert code(_evidence(payer, **dict(fresh, instruction_ref="visa-instr-2"))) == "assurance_wrong_instruction"
    assert code(_evidence(payer, **dict(fresh, hold_id="cnf-2"))) == "assurance_wrong_hold"
    assert code(_evidence(payer, **dict(fresh, enrollment_ref="vts-token-ref-2"))) == "assurance_wrong_card"
    assert code(_evidence(payer, **dict(fresh, amount="99.00"))) == "assurance_wrong_amount"
    assert code(_evidence(payer, **dict(fresh, merchant_name="Elsewhere"))) == "assurance_wrong_merchant"
    assert code(_evidence(payer, **dict(fresh, received_at=created - 1))) == "assurance_not_fresh"
    assert code(_evidence(payer, **dict(fresh, used_by="visa-instr-1"))) == "assurance_not_fresh"
    assert code(_evidence(payer, **dict(fresh, owner=dict(payer.owner(), user="user-2")))) == "assurance_wrong_owner"
    assert assurance.check_fresh_for_change(_evidence(payer, **fresh), principal=payer, instruction=instruction)


# --------------------------------------------------------------------------------
# The ledger: one attempt in flight, unknown blocks, nothing replayed
# --------------------------------------------------------------------------------

PURCHASE = {"domain": "order", "amount": "120.00", "currency": "USD"}


@pytest.fixture
def payer(clean_store, tenant_env):
    telemetry.bind_session(SESSION, USER)
    store.set_current_user(USER)
    return principal.bind(_identity(), SESSION)


async def _claim(payer: principal.PaymentPrincipal) -> ledger.Claim:
    return await ledger.claim(business_ref=BUSINESS_REF, principal=payer, purchase=PURCHASE, provider="visa_sandbox")


async def test_one_purchase_has_one_attempt_in_flight(payer):
    results = await asyncio.gather(_claim(payer), _claim(payer), return_exceptions=True)
    claims = [r for r in results if isinstance(r, ledger.Claim)]
    refusals = [r for r in results if isinstance(r, ledger.NoReplay)]
    assert len(claims) == 1 and len(refusals) == 1
    assert refusals[0].code == "payment_outcome_unknown"


@pytest.mark.parametrize(("state", "code"), [
    (ledger.DISPATCHING, "payment_outcome_unknown"),
    (ledger.UNKNOWN, "payment_outcome_unknown"),
    (ledger.AUTHORIZED, "payment_already_authorized"),
])
async def test_an_unknown_or_paid_purchase_is_never_attempted_again(payer, state, code):
    claim = await _claim(payer)
    await ledger.settle(claim, state=state, exposure="POSSIBLE")
    with pytest.raises(ledger.NoReplay) as refused:
        await _claim(payer)
    assert refused.value.code == code
    queue = await ledger.unresolved(USER)
    assert [r["id"] for r in queue] == ([claim.doc["id"]] if state in ledger.BLOCKING else [])


async def test_a_purchase_proved_not_to_have_happened_reopens_with_its_history(payer):
    claim = await _claim(payer)
    await ledger.begin_step(claim, "issue_credentials", request_fingerprint="f1", client_reference="c1")
    await ledger.settle(claim, state=ledger.DECLINED, exposure="NOT_AUTHORIZED")
    again = await _claim(payer)
    assert (again.attempt, again.doc["state"], again.doc["steps"]) == (2, ledger.DISPATCHING, [])
    earlier = again.doc["history"][0]
    assert earlier["state"] == ledger.DECLINED and earlier["steps"][0]["op"] == "issue_credentials"


async def test_a_record_owned_by_another_directory_is_never_reused(payer, monkeypatch):
    claim = await _claim(payer)
    await ledger.settle(claim, state=ledger.DECLINED, exposure="NOT_AUTHORIZED")
    monkeypatch.setenv("AC_AUTH_TENANT_ID", OTHER_TENANT)
    app_config.reset_settings()
    # The same user id string, authenticated in another tenant.
    intruder = principal.bind(_identity(tenant=OTHER_TENANT), SESSION)
    with pytest.raises(ledger.NoReplay) as refused:
        await _claim(intruder)
    assert refused.value.code == "payment_ledger_owner_mismatch"


async def test_two_reopenings_cannot_both_win(payer, monkeypatch):
    claim = await _claim(payer)
    await ledger.settle(claim, state=ledger.DECLINED, exposure="NOT_AUTHORIZED")
    real_upsert = store.upsert

    async def lost_the_race(container, doc, *, if_match=""):
        if if_match:
            raise store.PreconditionFailed("changed since it was read")
        return await real_upsert(container, doc)

    monkeypatch.setattr(store, "upsert", lost_the_race)
    with pytest.raises(ledger.NoReplay) as refused:
        await _claim(payer)
    assert refused.value.code == "payment_in_progress"


async def test_an_authorization_is_never_downgraded_except_by_a_reversal(payer):
    claim = await _claim(payer)
    await ledger.settle(claim, state=ledger.AUTHORIZED, exposure="HELD", processorTransactionId="txn-1")
    for later in (ledger.FAILED_SAFE, ledger.NOT_SENT, ledger.UNKNOWN, ledger.DECLINED):
        await ledger.settle(claim, state=later, exposure="NONE")
        record = await ledger.read(BUSINESS_REF, USER)
        assert (record["state"], record["exposure"], record["downgradeRefused"]) == ("authorized", "HELD", later)
    await ledger.settle(claim, state=ledger.REVERSED, exposure="NONE")
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == ledger.REVERSED


@pytest.mark.parametrize("where", ["record", "history"])
@pytest.mark.parametrize("authorize", [
    {"state": "authorized", "exposure": "HELD"}, {"state": "dispatching"}, {"state": "unknown", "exposure": "POSSIBLE"},
    {"state": "pending_review", "exposure": "HELD"},
], ids=["authorized", "dispatching", "unknown", "held-for-review"])
async def test_a_record_whose_authorization_may_hold_money_never_reopens_whatever_its_state_says(payer, where, authorize):
    """A record an earlier build filed as ``failed_safe`` after its authorization was granted
    — Codex's provider probe — must not let another authorization through."""
    claim = await _claim(payer)
    step = {"op": "authorize", "requestFingerprint": "f", "clientReference": BUSINESS_REF + "-a1", **authorize}
    if where == "record":
        claim.doc["steps"] = [step]
    else:
        claim.doc["history"] = [{"state": ledger.FAILED_SAFE, "steps": [step]}]
    await ledger.settle(claim, state=ledger.FAILED_SAFE, exposure="NONE")
    with pytest.raises(ledger.NoReplay) as refused:
        await _claim(payer)
    assert refused.value.code == "payment_outcome_unknown"


async def test_single_use_evidence_is_spent_by_exactly_one_of_two_concurrent_callers(payer):
    owner = payer.owner()
    spent = await asyncio.gather(*[ledger.consume("assure-ev-1", user_id=USER, used_by=f"caller-{n}", owner=owner)
                                   for n in range(2)])
    assert sorted(spent) == [False, True]
    assert await ledger.consume("assure-ev-1", user_id=USER, used_by="later", owner=owner) is False


# --------------------------------------------------------------------------------
# The provider end to end, against fakes
# --------------------------------------------------------------------------------

class FakeProcessor:
    """The Cybersource sandbox, as far as this code can observe it."""

    def __init__(self) -> None:
        self.mode = "approve"
        self.search_hits: list[dict] = []
        #: Transaction Details records, by transaction id.
        self.transactions: dict[str, dict] = {}
        #: ``reversed``, ``declined``, ``timeout`` or ``unreachable``.
        self.reversal = "reversed"
        self.requests: list[dict] = []
        self.entered = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "apitest.cybersource.com"
        raw = request.content
        self.requests.append({
            "method": request.method, "path": request.url.path, "raw": raw,
            "headers": {k.lower(): v for k, v in request.headers.items()},
            "body": json.loads(raw) if raw else None,
        })
        if request.url.path == "/pts/v2/payments":
            if self.mode == "hang":
                self.entered.set()
                await asyncio.sleep(30)
            if self.mode == "timeout":
                raise httpx.ReadTimeout("simulated", request=request)
            if self.mode == "decline":
                return httpx.Response(201, json={
                    "id": "txn-2", "status": "DECLINED", "errorInformation": {"reason": "INSUFFICIENT_FUND"},
                    "processorInformation": {"responseCode": "51"},
                })
            if self.mode == "review":
                return httpx.Response(201, json={"id": "txn-1", "status": "AUTHORIZED_PENDING_REVIEW"})
            return httpx.Response(201, headers={"v-c-correlation-id": "corr-1"}, json={
                "id": "txn-1", "status": "AUTHORIZED",
                "orderInformation": {"amountDetails": {"authorizedAmount": "120.00", "currency": "USD"}},
                "processorInformation": {"responseCode": "00", "approvalCode": "831000",
                                         "networkTransactionId": "016153570198200"},
            })
        if request.url.path.endswith("/reversals"):
            if self.reversal == "timeout":
                raise httpx.ReadTimeout("simulated", request=request)
            if self.reversal == "unreachable":
                raise httpx.ConnectError("simulated", request=request)
            if self.reversal == "declined":
                return httpx.Response(201, json={"id": "rev-1", "status": "DECLINED"})
            return httpx.Response(201, json={"id": "rev-1", "status": "REVERSED"})
        if request.url.path == "/tss/v2/searches":
            return httpx.Response(201, json={"_embedded": {"transactionSummaries": self.search_hits}})
        if request.url.path.startswith("/tss/v2/transactions/"):
            found = self.transactions.get(request.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        return httpx.Response(404)


class Rail:
    """A Visa sandbox provider wired to fakes. Everything Visa-controlled is stood in for here."""

    def __init__(self, keys: dict, **overrides) -> None:
        self.keys = keys
        self.mcp = FakeMcp()
        self.processor = FakeProcessor()
        self.offset = 0.0
        self.issue = lambda request, body: _tool_ok(
            body, {"data": {"instructionId": "visa-instr-1", "status": "ISSUED"}, "correlationId": "visa-corr-1"})
        self.mcp.handlers["get-transaction-credentials"] = lambda request, body: self.issue(request, body)
        self.mcp.handlers["confirmations"] = lambda request, body: _tool_ok(body, {"data": {"status": "RECEIVED"}})
        options = dict(
            secrets=_vault(), signer=jose.LocalSigner(keys["signer"]),
            mcp_transport=httpx.MockTransport(self.mcp),
            processor_transport=httpx.MockTransport(self.processor),
            jwks_transport=_jwks(_jwk(keys["visa"], _cert(keys["visa"]))),
            processor_credentials=self._credentials, credential_parser=self._parse,
            contract_pins=lambda: PINS, ceremony=lambda: True, credential_format_pinned=True,
            clock=lambda: time.time() + self.offset,
        )
        options.update(overrides)
        self.provider = provider.VisaSandboxProvider(**options)

    async def _credentials(self) -> processor.Credentials:
        return processor.Credentials(
            merchant_id="testmerchant", host="apitest.cybersource.com",
            signing_key=self.keys["cybs_sign"], signing_kid="sig-serial-1",
            response_key=self.keys["cybs_resp"], response_kid="resp-serial-1",
        )

    @staticmethod
    def _parse(payload) -> processor.NetworkCredential:
        # Stands in for the answer format of get-transaction-credentials, which has not been
        # observed. Production code refuses to read it (credential_format_unpinned).
        assert isinstance(payload, dict)
        return processor.NetworkCredential(
            number=SecretValue(TOKEN_NUMBER), expiration_month="12", expiration_year="2031",
            cryptogram=SecretValue(CRYPTOGRAM),
        )

    def bind(self, *, user: str = USER, session: str = SESSION, tenant: str = TENANT,
             verified: bool = True, context_session: str | None = None) -> principal.PaymentPrincipal:
        telemetry.bind_session(context_session or session, user)
        store.set_current_user(user)
        return principal.bind(_identity(user=user, tenant=tenant, verified=verified), session)

    async def instruct(self, payer: principal.PaymentPrincipal, *, hold: str = "cnf-1", amount: str = "120.00",
                       merchant: str = MERCHANT, expires_in: float = 600.0, session: str | None = None,
                       state: str = "active") -> dict:
        """The instruction Visa would create after the consumer's own passkey ceremony."""
        owner = payer.owner() if session is None else dict(payer.owner(), session=session)
        doc = {
            "id": provider.instruction_doc_id(hold), "userId": payer.user_id, "kind": "instruction",
            "owner": owner, "holdId": hold, "consumerRef": "cid-test", "enrollmentRef": "vts-token-ref-1",
            "instructionId": "visa-instr-1", "state": state, "createdAt": time.time(),
            "limits": {"amount": amount, "currency": "USD", "merchant": merchant,
                       "expiresAt": time.time() + expires_in},
        }
        await store.upsert("payments", doc)
        return doc

    def sent(self) -> tuple[int, int]:
        return len(self.mcp.posts) + len(self.mcp.deletes), len(self.processor.requests)


def _purchase(hold: str = "cnf-1", amount: str = "120.00") -> provider.Purchase:
    return provider.Purchase(domain="order", business_ref=BUSINESS_REF, hold_id=hold,
                             amount=amount, currency="USD", description="1 item(s)")


@pytest.fixture
def rail(keys, clean_store, tenant_env, monkeypatch) -> Rail:
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    monkeypatch.setenv("AC_PAYMENT_MERCHANT_NAME", MERCHANT)
    psettings.reset_payment_settings()
    return Rail(keys)


async def _stored(user: str = USER) -> list[dict]:
    return await store.query("payments", user, limit=500)


def _telemetry_text() -> str:
    root = Path(os.environ["AC_TELEMETRY_DIR"])
    if not root.exists():
        return ""
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in root.rglob("*") if p.is_file())


def _bearer_claims(rail: Rail, headers: dict) -> dict:
    _, inner = jose.jwe_decrypt(headers["authorization"].removeprefix("Bearer "), rail.keys["visa"])
    return jose.verify_jws_rs256(inner.decode("ascii"), rail.keys["signer"].public_key())[1]


async def test_an_approved_purchase_is_issued_authorized_reported_and_its_session_deleted(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    purchase = _purchase()
    await rail.provider.preflight(purchase)
    outcome = await rail.provider.execute(purchase)

    assert (outcome.status, outcome.exposure, outcome.committed, outcome.simulated) == ("authorized", "HELD", True, False)
    refs = outcome.references
    assert (refs["processorTransactionId"], refs["report"]) == ("txn-1", "reported")
    assert refs["transactionReference"] == BUSINESS_REF + "-a1"

    # Visa: one session, each purchase tool once, then DELETE.
    assert rail.mcp.methods() == ["initialize", "notifications/initialized", "tools/list", "tools/call", "tools/call"]
    (issue,), (report,) = rail.mcp.calls("get-transaction-credentials"), rail.mcp.calls("confirmations")
    assert len(rail.mcp.deletes) == 1
    asked = issue["params"]["arguments"]
    assert (asked["instructionId"], asked["tokenId"]) == ("visa-instr-1", "vts-token-ref-1")
    txn = asked["transactionData"][0]
    assert txn["transactionAmount"] == {"transactionCurrencyCode": "USD", "transactionAmount": "120.00"}
    assert (txn["merchantName"], txn["transactionReferenceId"]) == (MERCHANT, refs["transactionReference"])

    # The bearer: minted for this session for VIC, sealed to Visa's key and signed by ours.
    claims = _bearer_claims(rail, rail.mcp.posts[0][0])
    assert claims["vdp_vic_apikey"] == VIC_BUNDLE["vic-api-key"] and claims["exp"] - claims["iat"] == 900
    assert CONSUMER_KEY not in json.dumps(claims)

    # Cybersource: one authorization, capture off, carrying the issued network token.
    (auth,) = rail.processor.requests
    assert (auth["method"], auth["path"]) == ("POST", "/pts/v2/payments")
    body = auth["body"]
    assert body["processingInformation"]["capture"] is False
    card = body["paymentInformation"]["tokenizedCard"]
    assert (card["number"], card["cryptogram"], card["type"], card["transactionType"]) == (TOKEN_NUMBER, CRYPTOGRAM, "001", "1")
    assert body["clientReferenceInformation"]["code"] == refs["transactionReference"] == BUSINESS_REF + "-a1"
    assert body["orderInformation"]["amountDetails"] == {"totalAmount": "120.00", "currency": "USD"}
    jwt_header, jwt_claims = jose.verify_jws_rs256(
        auth["headers"]["authorization"].removeprefix("Bearer "), rail.keys["cybs_sign"].public_key())
    assert jwt_header["kid"] == "sig-serial-1"
    assert jwt_claims["digest"] == base64.b64encode(hashlib.sha256(auth["raw"]).digest()).decode("ascii")
    assert (jwt_claims["request-host"], jwt_claims["request-resource-path"]) == ("apitest.cybersource.com", "/pts/v2/payments")

    # Reported to Visa exactly as the processor answered.
    confirmation = report["params"]["arguments"]["confirmationData"][0]
    paid = confirmation["paymentConfirmationData"]
    assert (paid["transactionStatus"], paid["responseCode"], paid["authorizationCode"]) == ("APPROVED", "00", "831000")
    assert confirmation["transactionReferenceId"] == txn["transactionReferenceId"]

    # The ledger: every step written before it was sent, in order.
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"], record["attempt"], record["report"]) == ("authorized", "HELD", 1, "reported")
    assert record["processorTransactionId"] == "txn-1"
    assert [(s["op"], s["state"]) for s in record["steps"]] == [
        ("issue_credentials", "succeeded"), ("authorize", "authorized"), ("report", "succeeded")]
    assert all(s["requestFingerprint"] and s["startedAt"] <= s["endedAt"] for s in record["steps"])
    instruction = await store.read("payments", provider.instruction_doc_id("cnf-1"), USER)
    assert (instruction["state"], instruction["usedBy"]) == ("used", BUSINESS_REF)
    closes = [d for d in await _stored() if d.get("kind") == "mcp_session"]
    assert [(c["closeOutcome"], c["closeReason"], c["remoteDeletionConfirmed"]) for c in closes] == [
        ("closed", "completion", True)]

    # Nothing that could pay or authenticate was written down anywhere.
    bearer = rail.mcp.posts[0][0]["authorization"].removeprefix("Bearer ")
    written = json.dumps(await _stored(), default=str) + _telemetry_text()
    for value in SECRETS + (bearer,):
        assert value not in written


async def test_a_declined_purchase_is_reported_as_declined_and_holds_nothing(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "decline"
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure, outcome.committed) == ("declined", "NOT_AUTHORIZED", False)
    paid = rail.mcp.calls("confirmations")[0]["params"]["arguments"]["confirmationData"][0]["paymentConfirmationData"]
    assert (paid["transactionStatus"], paid["responseCode"]) == ("DECLINED", "51")
    assert "authorizationCode" not in paid
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["report"]) == ("declined", "reported")
    assert len(rail.mcp.deletes) == 1


async def test_a_lost_authorization_is_unknown_and_nothing_is_ever_sent_for_it_again(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure, outcome.committed) == ("unknown", "POSSIBLE", False)
    assert rail.mcp.calls("confirmations") == []
    assert len(rail.mcp.deletes) == 1
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["state"] == "unknown" and record["steps"][-1]["op"] == "authorize"
    before = rail.sent()

    # A new approval for the same purchase is refused before it is spent, and nothing is sent.
    await rail.instruct(payer, hold="cnf-2")
    with pytest.raises(provider.PaymentRefusal) as refused:
        await rail.provider.preflight(_purchase(hold="cnf-2"))
    assert refused.value.code == "payment_outcome_unknown"
    again = await rail.provider.execute(_purchase(hold="cnf-2"))
    assert (again.status, again.code) == ("not_sent", "payment_outcome_unknown")
    assert rail.sent() == before
    assert [r["id"] for r in await ledger.unresolved(USER)] == [record["id"]]


def _fail_when(monkeypatch, target, name: str, when) -> None:
    """Make ``target.name`` raise whenever ``when`` says so for its arguments."""
    real = getattr(target, name)

    async def failing(*args, **kwargs):
        if when(*args, **kwargs):
            raise RuntimeError(f"injected failure in {name}")
        return await real(*args, **kwargs)

    monkeypatch.setattr(target, name, failing)


AFTER_AUTHORIZATION = [
    "processor_close_raises", "authorize_answer_not_recorded", "money_state_not_recorded", "report_step_not_recorded",
    "report_lost", "report_tool_error", "report_not_executed", "report_state_not_recorded", "report_raises",
    "close_raises", "delete_lost", "audit_not_recorded", "telemetry_fails",
]


@pytest.mark.parametrize("failure", AFTER_AUTHORIZATION)
async def test_a_granted_authorization_survives_whatever_fails_after_it(rail, monkeypatch, failure):
    """Codex's provider probe (P1): a failure after the processor granted the authorization
    — before, during or after reporting, writing the record, auditing or cleanup — filed it
    as ``failed_safe``/``NONE`` and let the purchase be attempted again. The money is held:
    the outcome stays ``authorized``/``HELD`` with its processor reference, the order is
    written, and no second authorization can follow."""
    payer = rail.bind()
    await rail.instruct(payer)
    report = "reported"
    if failure == "processor_close_raises":
        _fail_when(monkeypatch, processor.SandboxClient, "aclose", lambda *_, **__: True)
    elif failure == "authorize_answer_not_recorded":
        _fail_when(monkeypatch, ledger, "end_step", lambda claim, index, **_: claim.doc["steps"][index]["op"] == "authorize")
    elif failure == "money_state_not_recorded":
        _fail_when(monkeypatch, ledger, "settle", lambda claim, *, state, exposure, **_: state == ledger.AUTHORIZED)
    elif failure == "report_step_not_recorded":
        _fail_when(monkeypatch, ledger, "begin_step", lambda claim, op, **_: op == "report")
        report = "not_reported"
    elif failure == "report_lost":
        rail.mcp.handlers["confirmations"] = _raise(httpx.ReadTimeout)
        report = "report_unknown"
    elif failure == "report_tool_error":
        rail.mcp.handlers["confirmations"] = lambda request, body: _tool_ok(body, {"error": "x"}, is_error=True)
        report = "report_tool_error"
    elif failure == "report_not_executed":
        rail.mcp.handlers["confirmations"] = lambda request, body: httpx.Response(401)
        report = "not_reported"
    elif failure == "report_state_not_recorded":
        _fail_when(monkeypatch, ledger, "record_report", lambda *_, **__: True)
    elif failure == "report_raises":
        _fail_when(monkeypatch, provider.VisaSandboxProvider, "_report", lambda *_, **__: True)
        report = None
    elif failure == "close_raises":
        _fail_when(monkeypatch, mcp.McpSession, "close", lambda *_, **__: True)
    elif failure == "delete_lost":
        rail.mcp.delete_error = httpx.ReadTimeout
    elif failure == "audit_not_recorded":
        _fail_when(monkeypatch, ledger, "save_record", lambda doc: doc.get("kind") == "mcp_session")
    elif failure == "telemetry_fails":
        def broken(*_, **__):
            raise RuntimeError("telemetry is down")
        monkeypatch.setattr(telemetry, "guardrail_event", broken)

    outcome = await rail.provider.execute(_purchase())

    assert (outcome.status, outcome.exposure, outcome.committed) == ("authorized", "HELD", True)
    assert outcome.references["processorTransactionId"] == "txn-1"
    assert outcome.references.get("report") == report
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]
    with pytest.raises(ledger.NoReplay) as refused:
        await _claim(payer)
    assert refused.value.code in ("payment_already_authorized", "payment_outcome_unknown")
    if failure in ("report_step_not_recorded",):
        assert rail.mcp.calls("confirmations") == []


async def test_a_payment_left_to_finish_behind_a_cancelled_caller_is_recorded_reported_and_closed(rail):
    """The code review's scenario at the provider: the caller is cancelled while the outcome
    report is in flight, after the processor authorized. Run through ``run_to_completion``,
    as checkout and booking run it, the attempt finishes behind the caller: the authorization
    is recorded, reported once, and its session DELETEd."""
    payer = rail.bind()
    await rail.instruct(payer)
    reporting, release = asyncio.Event(), asyncio.Event()

    async def held_report(request: httpx.Request, body: dict) -> httpx.Response:
        reporting.set()
        await release.wait()
        return _tool_ok(body, {"data": {"status": "RECEIVED"}})

    rail.mcp.handlers["confirmations"] = held_report
    caller = asyncio.ensure_future(provider.run_to_completion(rail.provider.execute(_purchase())))
    await asyncio.wait_for(reporting.wait(), 5)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    for _ in range(500):
        if [d for d in await _stored() if d.get("kind") == "mcp_session"]:
            break
        await asyncio.sleep(0.01)
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"], record["report"]) == ("authorized", "HELD", "reported")
    assert record["processorTransactionId"] == "txn-1"
    assert len(rail.mcp.calls("confirmations")) == 1 and len(rail.mcp.deletes) == 1
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


async def test_shutdown_lets_a_payment_left_behind_a_cancelled_turn_finish_first(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    reporting, release = asyncio.Event(), asyncio.Event()

    async def held_report(request: httpx.Request, body: dict) -> httpx.Response:
        reporting.set()
        await release.wait()
        return _tool_ok(body, {"data": {"status": "RECEIVED"}})

    rail.mcp.handlers["confirmations"] = held_report
    provider.set_provider(rail.provider)
    caller = asyncio.ensure_future(provider.run_to_completion(rail.provider.execute(_purchase())))
    await asyncio.wait_for(reporting.wait(), 5)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    asyncio.get_running_loop().call_later(0.2, release.set)
    closed = await provider.shutdown()
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["report"]) == ("authorized", "reported")
    # The attempt closed its own session before shutdown went looking for open ones.
    assert closed == [] and len(rail.mcp.deletes) == 1
    assert not [t for t in provider._running if not t.done()]


@pytest.mark.parametrize(("state", "steps", "expected"), [
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "authorized", "HELD")],
     (ledger.AUTHORIZED, "HELD")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "authorized", "HELD"),
                          ("report", "not_executed", "")], (ledger.AUTHORIZED, "HELD")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "authorized", "HELD"),
                          ("report", "unknown", "")], (ledger.AUTHORIZED, "HELD")),
    (ledger.AUTHORIZED, [("issue_credentials", "succeeded", ""), ("authorize", "authorized", "HELD"),
                         ("report", "dispatching", "")], (ledger.AUTHORIZED, "HELD")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "pending_review", "HELD")],
     (ledger.UNKNOWN, "HELD")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "dispatching", "")],
     (ledger.UNKNOWN, "POSSIBLE")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "rejected", "NOT_AUTHORIZED")],
     (ledger.DECLINED, "NOT_AUTHORIZED")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", ""), ("authorize", "not_sent", "NONE")],
     (ledger.FAILED_SAFE, "NONE")),
    (ledger.DISPATCHING, [("issue_credentials", "tool_error", "")], (ledger.UNKNOWN, "NONE")),
    (ledger.DISPATCHING, [("issue_credentials", "dispatching", "")], (ledger.UNKNOWN, "NONE")),
    (ledger.DISPATCHING, [("issue_credentials", "not_executed", "")], (ledger.NOT_SENT, "NONE")),
    (ledger.DISPATCHING, [], (ledger.NOT_SENT, "NONE")),
    (ledger.DISPATCHING, [("issue_credentials", "succeeded", "")], (ledger.FAILED_SAFE, "NONE")),
], ids=["authorized-before-report", "authorized-report-not-executed", "authorized-report-unknown",
        "authorized-settled", "held-for-review", "authorization-unanswered", "authorization-refused",
        "authorization-not-sent", "credential-tool-error", "credential-unanswered", "credential-not-executed",
        "nothing-sent", "credential-issued-unused"])
def test_an_interrupted_attempt_is_read_from_what_its_steps_prove(state, steps, expected):
    doc = {"state": state, "steps": [{"op": op, "state": s, **({"exposure": e} if e else {})} for op, s, e in steps]}
    assert provider.VisaSandboxProvider._state_after_error(ledger.Claim(doc)) == expected


async def test_a_credential_request_with_no_answer_is_unknown_and_never_used_or_repeated(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.issue = _raise(httpx.ReadTimeout)
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure, outcome.code) == ("unknown", "NONE", "credential_outcome_unknown")
    assert rail.processor.requests == []
    assert len(rail.mcp.calls("get-transaction-credentials")) == 1
    instruction = await store.read("payments", provider.instruction_doc_id("cnf-1"), USER)
    assert instruction["state"] == "in_doubt"
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "unknown"


async def test_a_credential_request_refused_at_authentication_was_not_executed(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.issue = lambda request, body: httpx.Response(401)
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.code) == ("not_sent", "credential_not_issued")
    assert rail.processor.requests == []
    assert (await store.read("payments", provider.instruction_doc_id("cnf-1"), USER))["state"] == "active"
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "not_sent"


@pytest.mark.parametrize(("answer", "code"), [
    (lambda request, body: _tool_ok(body, {"error": "not entitled"}, is_error=True), "credential_tool_error"),
    (lambda request, body: httpx.Response(400), "credential_outcome_unknown"),
    (lambda request, body: httpx.Response(403), "credential_outcome_unknown"),
    (lambda request, body: httpx.Response(404), "credential_outcome_unknown"),
    (lambda request, body: httpx.Response(408), "credential_outcome_unknown"),
    (lambda request, body: httpx.Response(409), "credential_outcome_unknown"),
    (lambda request, body: httpx.Response(422), "credential_outcome_unknown"),
    (lambda request, body: httpx.Response(429), "credential_outcome_unknown"),
], ids=["tool-error", "400", "403", "404", "408", "409", "422", "429"])
async def test_a_credential_answer_that_does_not_prove_non_execution_is_never_replayed_or_reopened(rail, answer, code):
    """Codex's provider probe: a tool error read as ``failed`` and a generic 4xx as not
    executed, and both let the purchase be attempted again. Either may follow a credential
    that was issued, so both are unknown: nothing is authorized, and nothing is sent again."""
    payer = rail.bind()
    await rail.instruct(payer)
    rail.issue = answer
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure, outcome.code, outcome.committed) == ("unknown", "NONE", code, False)
    assert rail.processor.requests == []
    assert len(rail.mcp.calls("get-transaction-credentials")) == 1
    assert (await store.read("payments", provider.instruction_doc_id("cnf-1"), USER))["state"] == "in_doubt"
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == ledger.UNKNOWN
    before = rail.sent()

    # Zero reopen: a fresh approval and instruction for the same purchase sends nothing.
    await rail.instruct(payer, hold="cnf-2")
    again = await rail.provider.execute(_purchase(hold="cnf-2"))
    assert (again.status, again.code) == ("not_sent", "payment_outcome_unknown")
    with pytest.raises(ledger.NoReplay):
        await _claim(payer)
    assert rail.sent() == before


async def test_an_issued_credential_in_an_unreviewed_format_is_never_used(keys, rail):
    unreviewed = Rail(keys, credential_parser=None)
    payer = unreviewed.bind()
    await unreviewed.instruct(payer)
    outcome = await unreviewed.provider.execute(_purchase())
    assert (outcome.status, outcome.code) == ("failed_safe", "credential_format_unpinned")
    assert unreviewed.processor.requests == []
    assert len(unreviewed.mcp.deletes) == 1


async def test_a_changed_tool_schema_stops_the_purchase_before_anything_is_issued(keys, rail):
    drifted = Rail(keys, contract_pins=lambda: dict(PINS, confirmations="0" * 64))
    payer = drifted.bind()
    await drifted.instruct(payer)
    outcome = await drifted.provider.execute(_purchase())
    assert (outcome.status, outcome.code) == ("not_sent", "tool_schema_changed")
    assert drifted.mcp.calls("get-transaction-credentials") == [] and len(drifted.mcp.deletes) == 1
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "not_sent"


async def test_a_purchase_cancelled_mid_authorization_deletes_its_session_and_stays_unknown(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "hang"
    attempt = asyncio.create_task(rail.provider.execute(_purchase()))
    await asyncio.wait_for(rail.processor.entered.wait(), 5)
    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    assert len(rail.mcp.deletes) == 1
    closes = [d for d in await _stored() if d.get("kind") == "mcp_session"]
    assert [c["closeReason"] for c in closes] == ["cancellation"]
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["state"] == ledger.DISPATCHING
    assert (record["steps"][-1]["op"], record["steps"][-1]["state"]) == ("authorize", ledger.DISPATCHING)
    with pytest.raises(ledger.NoReplay) as refused:
        await _claim(payer)
    assert refused.value.code == "payment_outcome_unknown"


async def test_a_session_left_open_is_deleted_at_shutdown(rail):
    payer = rail.bind()
    session = await rail.provider._open_session(payer, purpose=ptoken.VIC)
    provider.set_provider(rail.provider)
    closed = await provider.shutdown()
    assert [(c.outcome, c.reason) for c in closed] == [("closed", "shutdown")]
    assert len(rail.mcp.deletes) == 1 and session.state == "closed"
    closes = [d for d in await _stored() if d.get("kind") == "mcp_session"]
    assert [(c["userId"], c["closeOutcome"]) for c in closes] == [(USER, "closed")]


async def test_a_close_whose_caller_was_cancelled_is_awaited_at_shutdown_and_never_resent(rail):
    payer = rail.bind()
    session = await rail.provider._open_session(payer, purpose=ptoken.VIC)
    release = asyncio.Event()
    started = asyncio.Event()

    async def held_back(request: httpx.Request) -> httpx.Response:
        started.set()
        await release.wait()
        return httpx.Response(200)

    rail.mcp.delete_hook = held_back
    closing = asyncio.create_task(rail.provider._close(session, payer, "completion"))
    await asyncio.wait_for(started.wait(), 5)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    interim = [d for d in await _stored() if d.get("kind") == "mcp_session"]
    assert [(c["closeOutcome"], c["closeCancelled"], c["remoteSessionPossible"]) for c in interim] == [
        ("close_unconfirmed", True, True)]
    assert "payment_session_closed" not in _telemetry_text()

    provider.set_provider(rail.provider)
    release.set()
    closed = await provider.shutdown()
    assert [(c.outcome, c.reason) for c in closed] == [("closed", "completion")]
    assert len(rail.mcp.deletes) == 1
    final = [d for d in await _stored() if d.get("kind") == "mcp_session"]
    assert [(c["userId"], c["closeOutcome"], c["remoteDeletionConfirmed"]) for c in final] == [(USER, "closed", True)]


@pytest.mark.parametrize(("delete", "event"), [
    (200, "payment_session_closed"), (404, "payment_session_close_unconfirmed"),
    (405, "payment_session_close_unconfirmed"), (500, "payment_session_close_unconfirmed"),
    (httpx.ReadTimeout, "payment_session_close_unconfirmed"),
])
async def test_the_session_is_said_to_be_closed_only_when_visa_acknowledged_the_delete(rail, delete, event):
    payer = rail.bind()
    await rail.instruct(payer)
    if isinstance(delete, int):
        rail.mcp.delete_status = delete
    else:
        rail.mcp.delete_error = delete
    outcome = await rail.provider.execute(_purchase())
    assert outcome.status == "authorized"
    written = _telemetry_text()
    assert event in written
    if event != "payment_session_closed":
        assert "payment_session_closed" not in written
    (close,) = [d for d in await _stored() if d.get("kind") == "mcp_session"]
    assert close["remoteDeletionConfirmed"] is (event == "payment_session_closed")


async def test_a_session_whose_token_ran_out_is_closed_as_expired(rail):
    payer = rail.bind()
    session = await rail.provider._open_session(payer, purpose=ptoken.VIC)
    rail.offset = 2000.0
    closed = await rail.provider._close(session, payer, "completion")
    assert closed.reason == "expiry" and len(rail.mcp.deletes) == 1


async def test_discovery_uses_a_token_with_no_api_secret_and_reports_separate_facts(rail):
    found = await rail.provider.discover(conversation="discovery-test")
    assert set(_bearer_claims(rail, rail.mcp.posts[0][0])) == {"mle_key_id", "iat", "exp", "iss", "aud", "jti"}
    tools = found["tools"]
    assert tools["get-transaction-credentials"]["listed"] and tools["get-transaction-credentials"]["schema_matches"]
    assert tools["enroll-card"]["implemented"] is False and tools["something-new"]["notes"]
    assert all(t["exercised"] is False and t["entitled"] is None for t in tools.values())
    assert found["close"]["outcome"] == "closed" and len(rail.mcp.deletes) == 1
    assert rail.mcp.methods() == ["initialize", "notifications/initialized", "tools/list"]


async def _failing_processor_credentials() -> processor.Credentials:
    raise processor.CredentialError("missing vault secrets: cybersource-sandbox-env")


@pytest.mark.parametrize(("case", "code"), [
    ("demo_identity", "payment_identity_not_verified"),
    ("other_tenant", "payment_org_not_bound"),
    ("other_conversation", "payment_session_mismatch"),
    ("unbound", "payment_identity_not_bound"),
    ("no_secret_source", "payment_prerequisite_missing"),
    ("no_signer", "payment_prerequisite_missing"),
    ("missing_vic_item", "payment_prerequisite_missing"),
    ("no_consumer_key", "payment_prerequisite_missing"),
    ("schemas_unpinned", "payment_contract_not_pinned"),
    ("format_unpinned", "payment_contract_not_pinned"),
    ("no_ceremony", "payment_assurance_required"),
    ("no_instruction", "payment_assurance_required"),
    ("instruction_other_conversation", "payment_assurance_required"),
    ("instruction_other_amount", "payment_assurance_required"),
    ("instruction_other_merchant", "payment_assurance_required"),
    ("instruction_expired", "payment_assurance_required"),
    ("instruction_spent", "payment_assurance_required"),
    ("processor_unavailable", "payment_processor_unavailable"),
])
async def test_preflight_refuses_by_name_before_anything_is_sent(keys, rail, case, code):
    overrides = {
        "no_secret_source": {"secrets": None},
        "no_signer": {"signer": None},
        "missing_vic_item": {"secrets": _vault(drop=("vic-api-key-ss",))},
        "no_consumer_key": {"secrets": _vault(consumer=False)},
        "schemas_unpinned": {"contract_pins": lambda: {}},
        "format_unpinned": {"credential_format_pinned": False},
        "no_ceremony": {"ceremony": lambda: False},
        "processor_unavailable": {"processor_credentials": _failing_processor_credentials},
    }.get(case, {})
    subject = Rail(keys, **overrides) if overrides else rail
    payer = subject.bind(
        verified=case != "demo_identity",
        tenant=OTHER_TENANT if case == "other_tenant" else TENANT,
        context_session="conv-2" if case == "other_conversation" else None,
    )
    instruction = {
        "instruction_other_conversation": {"session": "conv-9"},
        "instruction_other_amount": {"amount": "119.99"},
        "instruction_other_merchant": {"merchant": "Elsewhere"},
        "instruction_expired": {"expires_in": -1.0},
        "instruction_spent": {"state": "used"},
    }.get(case, {})
    if case != "no_instruction":
        await subject.instruct(payer, **instruction)
    if case == "unbound":
        principal.reset()
    with pytest.raises(provider.PaymentRefusal) as refused:
        await subject.provider.preflight(_purchase())
    assert refused.value.code == code
    assert subject.sent() == (0, 0)
    text = str(refused.value) + json.dumps(refused.value.extra)
    assert all(value not in text for value in SECRETS)
    if case == "missing_vic_item":
        assert refused.value.extra["missing"] == ["vic-api-key-ss"]
    if case == "no_consumer_key":
        assert refused.value.extra["missing"] == ["consumer-key"]


ATTEMPT_REF = BUSINESS_REF + "-a1"


def _our_authorization(**changes) -> dict:
    """A Transaction Search/Details record that is exactly this attempt's authorization."""
    record = {
        "id": "txn-a", "merchantId": "testmerchant", "status": "TRANSMITTED",
        "clientReferenceInformation": {"code": ATTEMPT_REF},
        "applicationInformation": {"reasonCode": "100", "applications": [
            {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK"}]},
        "orderInformation": {"amountDetails": {"totalAmount": "120.00", "currency": "USD", "authorizedAmount": "120.00"}},
    }
    record.update(changes)
    return record


#: Codex's offline fixture: a reason-code-100 record that is somebody else's EUR refund.
UNRELATED_EUR_REFUND = {
    "id": "txn-r", "merchantId": "testmerchant", "clientReferenceInformation": {"code": "different-reference"},
    "applicationInformation": {"reasonCode": "100", "applications": [{"name": "ics_credit", "rCode": "1"}]},
    "orderInformation": {"amountDetails": {"totalAmount": "1.00", "currency": "EUR"}},
}


@pytest.mark.parametrize(("hits", "reason"), [
    ([], "no_exact_match"),
    ([UNRELATED_EUR_REFUND], "no_exact_match"),
    ([{"id": "txn-a", "applicationInformation": {"reasonCode": "100"}}], "no_exact_match"),
    ([_our_authorization(merchantId="someone-else")], "no_exact_match"),
    ([_our_authorization(clientReferenceInformation={"code": BUSINESS_REF})], "no_exact_match"),
    ([_our_authorization(orderInformation={"amountDetails": {"totalAmount": "120.01", "currency": "USD"}})], "no_exact_match"),
    ([_our_authorization(orderInformation={"amountDetails": {"totalAmount": "120.00", "currency": "EUR"}})], "no_exact_match"),
    ([_our_authorization(orderInformation={"amountDetails": {"totalAmount": "120.00", "currency": "USD",
                                                              "authorizedAmount": "60.00"}})], "no_exact_match"),
    ([_our_authorization(applicationInformation={"applications": [
        {"name": "ics_auth", "rCode": "1"}, {"name": "ics_auth_reversal", "rCode": "1"}]})], "no_exact_match"),
    ([_our_authorization(applicationInformation={"applications": [{"name": "ics_auth", "rCode": "0", "reasonCode": "481"}]})],
     "no_exact_match"),
    ([_our_authorization(status="VOIDED")], "no_exact_match"),
    ([_our_authorization(), _our_authorization(id="txn-b")], "multiple_matches"),
], ids=["none", "unrelated-eur-refund", "reason-code-only", "other-merchant", "business-ref-not-attempt-ref",
        "other-amount", "other-currency", "partial", "reversed", "declined", "voided", "two-matches"])
async def test_a_lost_authorization_stays_unresolved_unless_exactly_one_record_matches_it(rail, hits, reason):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    before = len(rail.processor.requests)
    rail.processor.search_hits = hits
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, reason)
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"]) == ("unknown", "POSSIBLE")
    assert record["reconciliation"][-1]["reference"] == ATTEMPT_REF
    # Read-only: it searched, by this attempt's exact reference, and sent nothing else.
    searched = rail.processor.requests[before:]
    assert {(r["method"], r["path"]) for r in searched} == {("POST", "/tss/v2/searches")}
    assert all(r["body"]["query"] == f"clientReferenceInformation.code:{ATTEMPT_REF}" for r in searched)
    with pytest.raises(ledger.NoReplay):
        await _claim(payer)


async def test_a_lost_authorization_settles_on_exactly_one_record_that_matches_in_every_respect(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    rail.processor.search_hits = [UNRELATED_EUR_REFUND, _our_authorization()]
    settled = await rail.provider.reconcile(BUSINESS_REF)
    assert settled == {"reconciled": True, "state": "authorized", "transactionId": "txn-a", "source": "search"}
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"], record["processorTransactionId"]) == ("authorized", "HELD", "txn-a")
    # Known now, and so owed to Visa: it was never reported while it was unknown.
    assert record["report"] == "pending"
    assert [r["id"] for r in await ledger.unreported(USER)] == [record["id"]]
    note = record["reconciliation"][-1]
    assert (note["settled"], note["candidates"], note["matches"]) == (True, 2, 1)
    assert note["rejected"][0]["transactionId"] == "txn-r" and "reference" in note["rejected"][0]["mismatches"]
    assert (await rail.provider.reconcile(BUSINESS_REF))["reason"] == "not_unknown"


async def test_a_known_transaction_is_retrieved_rather_than_searched_for(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "review"
    held = await rail.provider.execute(_purchase())
    assert (held.status, held.exposure, held.references["processorTransactionId"]) == ("unknown", "HELD", "txn-1")
    before = len(rail.processor.requests)

    # The retrieved record is still under review, not an authorization that succeeded.
    rail.processor.transactions["txn-1"] = _our_authorization(id="txn-1", applicationInformation={
        "applications": [{"name": "ics_auth", "rCode": "-1", "reasonCode": "480"}]})
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, "no_exact_match")
    assert looked["rejected"][0]["mismatches"] == ["authorization_not_successful"]

    rail.processor.transactions["txn-1"] = _our_authorization(id="txn-1")
    assert (await rail.provider.reconcile(BUSINESS_REF))["source"] == "retrieve"
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "authorized"
    assert {(r["method"], r["path"]) for r in rail.processor.requests[before:]} == {("GET", "/tss/v2/transactions/txn-1")}


async def test_a_stored_transaction_id_that_is_not_one_is_searched_for_and_never_put_in_a_path(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    record = await ledger.read(BUSINESS_REF, USER)
    record["steps"][-1]["processorTransactionId"] = "../tss/v2/searches"
    await store.upsert("payments", {k: v for k, v in record.items() if not k.startswith("_")})
    before = len(rail.processor.requests)
    rail.processor.search_hits = [_our_authorization()]
    assert (await rail.provider.reconcile(BUSINESS_REF))["source"] == "search"
    assert {(r["method"], r["path"]) for r in rail.processor.requests[before:]} == {("POST", "/tss/v2/searches")}


async def test_an_unknown_credential_with_no_authorization_is_never_settled_from_processor_records(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.issue = _raise(httpx.ReadTimeout)
    await rail.provider.execute(_purchase())
    rail.processor.search_hits = [_our_authorization()]
    assert (await rail.provider.reconcile(BUSINESS_REF))["reason"] == "no_authorization_attempted"
    assert rail.processor.requests == []


# --------------------------------------------------------------------------------
# Lifecycle: an owned reversal, settled only on the processor's word
# --------------------------------------------------------------------------------

async def test_an_authorization_is_reversed_once_and_only_on_the_processors_word(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    assert (await rail.provider.execute(_purchase())).status == "authorized"
    before = len(rail.processor.requests)
    released = await rail.provider.reverse(BUSINESS_REF)
    assert released == {"reversed": True, "state": "reversed", "report": "not_implemented"}
    (sent,) = rail.processor.requests[before:]
    assert (sent["method"], sent["path"]) == ("POST", "/pts/v2/payments/txn-1/reversals")
    assert sent["body"]["clientReferenceInformation"]["code"] == ATTEMPT_REF
    assert sent["body"]["reversalInformation"]["amountDetails"]["totalAmount"] == "120.00"
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"], record["reversalReport"]) == ("reversed", "NONE", "not_implemented")
    assert (await rail.provider.reverse(BUSINESS_REF))["reason"] == "not_authorized"
    # Only now may the purchase be attempted again.
    assert (await _claim(payer)).attempt == 2


@pytest.mark.parametrize(("answer", "reason", "then"), [
    ("timeout", "reversal_unresolved", "reversal_outcome_unknown"),
    ("declined", "reversal_unresolved", "reversal_outcome_unknown"),
    ("unreachable", "reversal_not_sent", "reversed"),
])
async def test_a_reversal_without_the_processors_word_leaves_the_money_held(rail, answer, reason, then):
    payer = rail.bind()
    await rail.instruct(payer)
    await rail.provider.execute(_purchase())
    rail.processor.reversal = answer
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": reason}
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"]) == ("authorized", "HELD")
    with pytest.raises(ledger.NoReplay):
        await _claim(payer)
    sent = len(rail.processor.requests)
    rail.processor.reversal = "reversed"
    again = await rail.provider.reverse(BUSINESS_REF)
    if then == "reversed":
        # Proved never sent, so one more try is allowed, and the processor's answer settles it.
        assert again["reversed"] is True and len(rail.processor.requests) == sent + 1
    else:
        assert again == {"reversed": False, "reason": then} and len(rail.processor.requests) == sent


# --------------------------------------------------------------------------------
# Instructions: created and cancelled once, from evidence spent before anything is sent
# --------------------------------------------------------------------------------

CANCEL_TOOL = {"name": "cancel-purchase-instruction",
               "inputSchema": {"type": "object", "properties": {"instructionId": {"type": "string"}}}}
ALL_PINS = {t["name"]: contract.fingerprint(t["inputSchema"]) for t in TOOLS + [CANCEL_TOOL]
            if t["name"] in provider.PURCHASE_TOOLS + provider.INSTRUCTION_TOOLS + provider.CANCEL_TOOLS}


def _instruction_rail(keys) -> Rail:
    subject = Rail(keys, contract_pins=lambda: ALL_PINS)
    subject.mcp.tools.append(CANCEL_TOOL)
    subject.mcp.handlers["initiate-purchase-instruction"] = lambda request, body: _tool_ok(
        body, {"data": {"instructionId": "visa-instr-9"}})
    subject.mcp.handlers["cancel-purchase-instruction"] = lambda request, body: _tool_ok(
        body, {"data": {"status": "CANCELLED"}})
    return subject


async def _enrol(subject: Rail, payer: principal.PaymentPrincipal) -> None:
    consumer = await subject.provider._consumer(payer)
    await store.upsert("payments", {"id": provider.enrollment_doc_id(consumer), "userId": payer.user_id,
                                    "kind": "enrollment", "owner": payer.owner(), "enrollmentRef": "vts-token-ref-1"})


def _hold(hold: str = "cnf-1") -> dict:
    return {"id": hold, "userId": USER, "sessionId": SESSION, "totalUsd": 120.0, "expiresAt": time.time() + 600}


async def test_an_instruction_is_created_once_from_evidence_spent_before_it_is_sent(keys, rail):
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await _enrol(subject, payer)
    evidence = _evidence(payer)
    results = await asyncio.gather(*[subject.provider.create_instruction(hold=_hold(), evidence=evidence)
                                     for _ in range(2)], return_exceptions=True)
    created = [r for r in results if isinstance(r, dict)]
    refused = [r for r in results if isinstance(r, assurance.AssuranceError)]
    assert len(created) == 1 and (created[0]["state"], created[0]["instructionId"]) == ("active", "visa-instr-9")
    assert [r.code for r in refused] == ["assurance_already_used"]
    (sent,) = subject.mcp.calls("initiate-purchase-instruction")
    asked = sent["params"]["arguments"]
    assert asked["assuranceData"] == evidence.verification and asked["tokenId"] == "vts-token-ref-1"
    assert asked["mandates"][0]["declineThreshold"] == {"amount": "120.00", "currencyCode": "USD"}
    spent = [d for d in await _stored() if d.get("kind") == "spent"]
    assert [(d["record"], d["usedBy"]) for d in spent] == [("assure-ev-1", provider.instruction_doc_id("cnf-1"))]


@pytest.mark.parametrize(("answer", "state"), [
    (lambda request, body: _tool_ok(body, {"error": "x"}, is_error=True), "unknown"),
    (lambda request, body: httpx.Response(409), "unknown"),
    (lambda request, body: httpx.Response(422), "unknown"),
    (_raise(httpx.ReadTimeout), "unknown"),
    (lambda request, body: _tool_ok(body, {"data": {}}), "unknown"),
    (lambda request, body: httpx.Response(401), "not_sent"),
], ids=["tool-error", "409", "422", "lost", "no-instruction-id", "401"])
async def test_an_instruction_is_active_only_on_proof_and_its_hold_never_gets_a_second(keys, rail,
                                                                                       answer, state):
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await _enrol(subject, payer)
    subject.mcp.handlers["initiate-purchase-instruction"] = answer
    doc = await subject.provider.create_instruction(hold=_hold(), evidence=_evidence(payer))
    assert doc["state"] == state
    with pytest.raises(ledger.NoReplay) as refused:
        await subject.provider.create_instruction(hold=_hold(), evidence=_evidence(payer, evidence_id="ev-2"))
    assert refused.value.code == "instruction_exists"
    assert len(subject.mcp.calls("initiate-purchase-instruction")) == 1
    assert await subject.provider._instruction(payer, _purchase()) is None


def _cancel_evidence(payer: principal.PaymentPrincipal, evidence_id: str = "ev-c1") -> assurance.AssuranceEvidence:
    return _evidence(payer, evidence_id=evidence_id, intent=assurance.INTENT_CANCEL, instruction_ref="visa-instr-1",
                     received_at=time.time() + 1, expires_at=time.time() + 300)


async def test_two_cancellations_of_one_instruction_cannot_both_be_sent(keys, rail):
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await subject.instruct(payer)
    results = await asyncio.gather(
        subject.provider.cancel_instruction(hold_id="cnf-1", evidence=_cancel_evidence(payer, "ev-c1")),
        subject.provider.cancel_instruction(hold_id="cnf-1", evidence=_cancel_evidence(payer, "ev-c2")),
        return_exceptions=True)
    done = [r for r in results if isinstance(r, dict)]
    refused = [r for r in results if isinstance(r, ledger.NoReplay)]
    assert len(done) == 1 and done[0]["state"] == "cancelled"
    assert len(refused) == 1 and refused[0].code in ("instruction_changed", "instruction_not_active")
    assert len(subject.mcp.calls("cancel-purchase-instruction")) == 1


@pytest.mark.parametrize(("answer", "state"), [
    (lambda request, body: _tool_ok(body, {"data": {"status": "CANCELLED"}}), "cancelled"),
    (lambda request, body: _tool_ok(body, {"error": "x"}, is_error=True), "cancel_unknown"),
    (lambda request, body: httpx.Response(422), "cancel_unknown"),
    (_raise(httpx.ReadTimeout), "cancel_unknown"),
    (lambda request, body: httpx.Response(401), "active"),
], ids=["cancelled", "tool-error", "422", "lost", "401"])
async def test_a_cancellation_is_settled_only_by_what_its_answer_proves(keys, rail, answer, state):
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await subject.instruct(payer)
    subject.mcp.handlers["cancel-purchase-instruction"] = answer
    evidence = _cancel_evidence(payer)
    doc = await subject.provider.cancel_instruction(hold_id="cnf-1", evidence=evidence)
    assert doc["state"] == state
    assert (await subject.provider._instruction(payer, _purchase()) is not None) == (state == "active")
    # The evidence is spent whatever the answer; the same evidence cannot be offered again.
    if state == "active":
        with pytest.raises(assurance.AssuranceError) as refused:
            await subject.provider.cancel_instruction(hold_id="cnf-1", evidence=evidence)
        assert refused.value.code == "assurance_already_used"
    assert len(subject.mcp.calls("cancel-purchase-instruction")) == 1


async def test_the_assurance_intake_refuses_by_name_and_stores_nothing(rail):
    provider.set_provider(rail.provider)
    payer = rail.bind()
    await store.upsert("confirmations", _hold())
    await store.upsert("confirmations", dict(_hold("cnf-2"), sessionId="conv-9"))
    await store.upsert("confirmations", dict(_hold("cnf-3"), expiresAt=time.time() - 1))
    sample = {"assuranceData": [{"verificationType": "DEVICE", "verificationEntity": "10"}]}

    async def intake(hold_id: str = "cnf-1", intent: str = "create", result: dict = sample) -> str:
        answer = await provider.intake_assurance(hold_id=hold_id, intent=intent, result=result)
        assert answer["accepted"] is False
        return answer["code"]

    # A live hold of this caller's, in this conversation: refused only because Visa's
    # ceremony cannot be verified by this deployment.
    assert await intake() == "assurance_ceremony_not_configured"
    assert await intake(hold_id="cnf-9") == "hold_not_found"
    assert await intake(hold_id="cnf-2") == "hold_not_found"
    assert await intake(hold_id="cnf-3") == "hold_expired"
    assert await intake(intent="approve") == "assurance_wrong_intent"
    assert await intake(intent="cancel") == "assurance_wrong_instruction"
    assert await intake(result={"blob": "x" * 20_000}) == "assurance_result_too_large"
    rail.bind(verified=False)
    assert await intake() == "payment_identity_not_verified"
    provider.set_provider(provider.SimulatedProvider())
    assert await intake() == "payment_rail_not_visa"
    assert [d for d in await _stored() if d.get("kind") in ("assurance", "spent", "instruction")] == []
    assert rail.sent() == (0, 0)


async def test_the_intake_hands_verified_evidence_to_the_instruction_it_was_given_for(keys, rail,
                                                                                    monkeypatch):
    """Stands in for the verifier that does not exist yet, to show what the boundary does
    with evidence once one does: it is bound to the server's hold and spent on one request."""
    subject = _instruction_rail(keys)
    provider.set_provider(subject.provider)
    payer = subject.bind()
    await _enrol(subject, payer)
    await store.upsert("confirmations", _hold())
    seen: dict = {}

    def verified(principal_, *, hold, intent, result, instruction=None, now=None):
        seen.update(hold=hold["id"], amount=hold["totalUsd"], intent=intent)
        return _evidence(payer)

    monkeypatch.setattr(assurance, "accept_ceremony", verified)
    answer = await provider.intake_assurance(hold_id="cnf-1", intent="create", result={"from": "visa"})
    assert answer == {"accepted": True, "intent": "create", "instruction": {"state": "active"}}
    assert seen == {"hold": "cnf-1", "amount": 120.0, "intent": "create"}
    again = await provider.intake_assurance(hold_id="cnf-1", intent="create", result={"from": "visa"})
    assert (again["accepted"], again["code"]) == (False, "assurance_already_used")
    assert len(subject.mcp.calls("initiate-purchase-instruction")) == 1


# --------------------------------------------------------------------------------
# The processor leg's own rules
# --------------------------------------------------------------------------------

def _credentials(keys: dict, *, host: str = "apitest.cybersource.com") -> processor.Credentials:
    return processor.Credentials(
        merchant_id="testmerchant", host=host, signing_key=keys["cybs_sign"], signing_kid="sig-serial-1",
        response_key=keys["cybs_resp"], response_kid="resp-serial-1",
    )


def test_the_processor_client_speaks_only_to_the_sandbox(keys):
    for host, path in (("api.cybersource.com", "/pts/v2/payments"),
                       ("apitest.cybersource.com", "/pts/../v2/payments"),
                       ("apitest.cybersource.com", "https://example.com/pts")):
        with pytest.raises(processor.DestinationError):
            processor._sandbox_url(host, path)
    with pytest.raises(ValueError):
        processor.SandboxClient(_credentials(keys, host="api.cybersource.com"))


A = processor.ANSWERED


@pytest.mark.parametrize(("delivery", "status", "body", "state", "exposure"), [
    (A, 201, {"status": "AUTHORIZED", "id": "t"}, "AUTHORIZED", "HELD"),
    (A, 201, {"status": "DECLINED", "errorInformation": {"reason": "INSUFFICIENT_FUND"}}, "DECLINED", "NOT_AUTHORIZED"),
    (A, 201, {"status": "DECLINED", "errorInformation": {"reason": "CV_FAILED"}}, "DECLINED", "POSSIBLE"),
    (A, 201, {"status": "PARTIAL_AUTHORIZED"}, "REVERSAL_PENDING", "HELD"),
    (A, 400, {"reason": "INVALID_DATA"}, "REJECTED", "NOT_AUTHORIZED"),
    (A, 400, {"reason": "SYSTEM_ERROR"}, "REJECTED", "POSSIBLE"),
    (A, 502, None, "UNKNOWN", "POSSIBLE"),
    (processor.NOT_SENT, None, None, "NOT_SENT", "NONE"),
    (processor.SENT_UNKNOWN, None, None, "UNKNOWN", "POSSIBLE"),
])
def test_only_an_answer_that_proves_it_settles_an_authorization(delivery, status, body, state, exposure):
    result = processor.classify_authorization(processor.ProviderAnswer("authorize", delivery, status, body))
    assert (result.state, result.exposure) == (state, exposure)


async def test_an_authorization_never_captures():
    with pytest.raises(ValueError):
        await processor.authorize(None, {"processingInformation": {"capture": True}})


def test_processor_credentials_and_network_tokens_never_print(keys):
    text = repr(_credentials(keys)) + json.dumps(_credentials(keys).describe())
    assert "sig-serial-1" not in text and "resp-serial-1" not in text and "testmerchant" not in json.dumps(
        _credentials(keys).describe())
    credential = processor.NetworkCredential(SecretValue(TOKEN_NUMBER), "12", "2031", SecretValue(CRYPTOGRAM))
    assert TOKEN_NUMBER not in repr(credential) and CRYPTOGRAM not in repr(credential)
    assert credential.masked() == "token ending 3478"


def test_the_credential_file_is_parsed_strictly_and_its_errors_name_no_values():
    with pytest.raises(processor.CredentialError) as refused:
        processor.parse_env_text("CYBERSOURCE_MERCHANT_ID=abc\nSOMETHING_ELSE=topsecret\n")
    assert "topsecret" not in str(refused.value) and "SOMETHING_ELSE" not in str(refused.value)
    with pytest.raises(processor.CredentialError, match="repeated"):
        processor.parse_env_text("CYBERSOURCE_MERCHANT_ID=a\nCYBERSOURCE_MERCHANT_ID=b\n")


@pytest.mark.parametrize(("stored", "error"), [
    # What `az keyvault secret set --encoding base64` stores: wrapped every 76 characters.
    (base64.encodebytes(b"\x30\x82" * 200).decode("ascii"), "could not be opened"),
    (base64.b64encode(b"\x30\x82" * 200).decode("ascii"), "could not be opened"),
    ("@@not-base64@@", "not base64"),
])
async def test_vault_p12_secrets_are_read_as_stored_and_anything_else_is_refused(stored, error):
    env = "\n".join([
        "CYBERSOURCE_MERCHANT_ID=testmerchant", "CYBERSOURCE_P12_PASSWORD=x",
        "CYBERSOURCE_RESPONSE_P12_PASSWORD=x", "CYBERSOURCE_RESPONSE_MLE_KEY_ID=k",
        "CYBERSOURCE_KEY_ALIAS=a", "CYBERSOURCE_RUN_ENVIRONMENT=apitest.cybersource.com",
    ])
    source = MemorySecretSource({"cybersource-sandbox-env": env, "cybersource-signing-p12": stored,
                                 "cybersource-response-mle-p12": stored})
    with pytest.raises(processor.CredentialError, match=error):
        await processor.load_vault(source)


# --------------------------------------------------------------------------------
# Selection and readiness
# --------------------------------------------------------------------------------

async def test_the_default_rail_is_simulated_moves_no_money_and_writes_no_ledger(clean_store, monkeypatch):
    monkeypatch.delenv("AC_PAYMENT_PROVIDER", raising=False)
    provider.reset_provider()
    chosen = provider.get_provider()
    assert isinstance(chosen, provider.SimulatedProvider) and chosen.simulated
    await chosen.preflight(_purchase())
    outcome = await chosen.execute(_purchase())
    assert (outcome.status, outcome.committed, outcome.simulated, outcome.references) == ("simulated", True, True, {})
    assert await store.query("payments", USER, limit=10) == []
    summary = readiness.summary()
    assert (summary["provider"], summary["simulated"]) == ("simulated", True)
    assert summary["visa_sandbox"]["implemented"] is True and summary["visa_sandbox"]["ready"] is False
    assert {"signer_registration", "consumer_authentication", "tool_schemas_pinned"} <= set(
        summary["visa_sandbox"]["blocked_by"])


def test_unfinished_engineering_is_listed_as_engineering_not_as_something_visa_owes():
    owners = {p["name"]: (p["owner"], p["state"]) for p in readiness.summary()["visa_sandbox"]["prerequisites"]}
    for name in ("credential_reader", "ceremony_intake", "reversal_reporting"):
        assert owners[name] == ("engineering", "missing"), name
    assert owners["consumer_authentication"] == ("visa", "missing")
    assert owners["tool_schemas_pinned"][0] == "engineering"


async def test_an_unrecognised_provider_refuses_every_purchase(monkeypatch):
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_production")
    provider.reset_provider()
    chosen = provider.get_provider()
    assert isinstance(chosen, provider.RefusingProvider)
    with pytest.raises(provider.PaymentRefusal) as refused:
        await chosen.preflight(_purchase())
    assert refused.value.code == "payment_provider_misconfigured"
    assert readiness.summary()["visa_sandbox"]["settings_problems"]


def test_selecting_the_visa_sandbox_selects_it_and_reports_what_blocks_it(monkeypatch):
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_sandbox")
    monkeypatch.setenv("AC_PAYMENT_KEY_VAULT_URL", "https://kv-hidden-name-123.vault.azure.net/")
    monkeypatch.setenv("AC_VISA_ORG_ID", ORG)
    monkeypatch.setenv("AC_VISA_SIGNER_KEY_NAME", "visa-contoso-mcp-signer")
    provider.reset_provider()
    assert isinstance(provider.get_provider(), provider.VisaSandboxProvider)
    summary = readiness.summary()
    assert summary["visa_sandbox"]["selected"] is True and summary["simulated"] is False
    text = json.dumps(summary)
    assert "kv-hidden-name-123" not in text and "visa-contoso-mcp-signer" not in text


def _states(summary: dict) -> dict[str, str]:
    return {p["name"]: p["state"] for p in summary["visa_sandbox"]["prerequisites"]}


def test_what_the_deployment_saw_replaces_what_its_configuration_claims(monkeypatch):
    vault_url = "https://ac-seen-kv.vault.azure.net/"
    monkeypatch.setenv("AC_PAYMENT_KEY_VAULT_URL", vault_url)
    monkeypatch.setenv("AC_VISA_ORG_ID", ORG)
    monkeypatch.setenv("AC_VISA_SIGNER_KEY_NAME", "visa-contoso-mcp-signer")
    psettings.reset_payment_settings()
    readiness.reset_observed()
    try:
        unseen = readiness.summary()
        assert _states(unseen)["processor_credentials"] == "not_checked"
        assert unseen["visa_sandbox"]["observed_at"] is None

        readiness._observed = {
            "vault_url": vault_url, "observed_at": "2026-10-23T06:00:00+00:00",
            "vault": {"reachable": True, "visa_bundle_missing_for_vic": ["mle-key-id"],
                      "processor_secrets_present": ["a", "b", "c"]},
            "signer": {"present": True}, "visa_jwks": {"valid": True}, "processor": {"loads": True},
        }
        seen = readiness.summary()
        states = _states(seen)
        assert (states["key_vault"], states["signer_key"], states["processor_credentials"]) == ("ok", "ok", "ok")
        assert (states["visa_project_credentials"], states["visa_encryption_key"]) == ("missing", "ok")
        assert seen["visa_sandbox"]["observed_at"] == "2026-10-23T06:00:00+00:00"

        # Present by name is not enough: the credentials have to load here.
        readiness._observed["processor"] = {"loads": False, "error": "the signing certificate does not match its key"}
        assert _states(readiness.summary())["processor_credentials"] == "invalid"
        del readiness._observed["processor"]
        assert _states(readiness.summary())["processor_credentials"] == "missing"

        readiness._observed["vault"] = {"reachable": False}
        assert _states(readiness.summary())["key_vault"] == "unreachable"

        # An observation of a vault the settings no longer name says nothing about this one.
        monkeypatch.setenv("AC_PAYMENT_KEY_VAULT_URL", "https://ac-other-kv.vault.azure.net/")
        psettings.reset_payment_settings()
        assert readiness.summary()["visa_sandbox"]["observed_at"] is None
    finally:
        readiness.reset_observed()


async def test_an_observation_keeps_names_and_outcomes_and_survives_a_failing_probe(monkeypatch):
    async def probe_ok(**_):
        return {"summary": {"provider": "simulated"}, "vault": {"reachable": False, "error": "listing returned 403"}}

    async def probe_raises(**_):
        raise RuntimeError("boom")

    try:
        monkeypatch.setattr(readiness, "probe", probe_ok)
        observed = await readiness.observe()
        assert "summary" not in observed and observed["observed_at"] and observed["vault"]["reachable"] is False
        monkeypatch.setattr(readiness, "probe", probe_raises)
        failed = await readiness.observe()
        assert failed["error"] == "RuntimeError" and failed["observed_at"]
    finally:
        readiness.reset_observed()


@pytest.mark.parametrize(("name", "value"), [
    ("AC_VISA_MCP_BASE_URL", "https://mcp.visa.com"),
    ("AC_PAYMENT_KEY_VAULT_URL", "https://example.com/"),
    ("AC_VISA_ORG_ID", "Contoso Ltd"),
    ("AC_VISA_SIGNER_KEY_NAME", "has spaces"),
    ("AC_VISA_TOKEN_LIFETIME_S", "7200"),
    ("AC_VISA_TOKEN_LIFETIME_S", "60"),
    ("AC_VISA_TOKEN_LIFETIME_S", "119"),
    ("AC_PAYMENT_CALL_TIMEOUT_S", "0"),
    ("AC_VISA_JWKS_CERT_SHA256", "not-a-digest"),
    ("AC_PAYMENT_MERCHANT_COUNTRY", "USA"),
])
def test_a_setting_that_cannot_be_what_it_claims_is_reported_by_name(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    psettings.reset_payment_settings()
    problems = psettings.payment_settings().problems()
    assert any(name in problem for problem in problems), problems
    if len(value) > 4:
        assert all(value not in problem for problem in problems)


def test_the_payments_package_is_identical_in_both_applications():
    app_dir = PACKAGE_DIR.parents[2]
    other = "travel" if app_dir.name.startswith("shopping") else "shopping"
    sibling = app_dir.parent / f"{other}-concierge" / "src" / f"{other}_concierge" / "payments"
    if not sibling.is_dir():
        pytest.skip("the other application is not checked out beside this one")

    def files(root: Path) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file() and p.suffix in (".py", ".json")}

    mine, theirs = files(PACKAGE_DIR), files(sibling)
    assert sorted(mine) == sorted(theirs)
    assert [name for name in mine if mine[name] != theirs[name]] == []
