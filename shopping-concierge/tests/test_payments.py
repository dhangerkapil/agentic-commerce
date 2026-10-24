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
    fence,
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
#: This application's purchase domain: where the record a payment pays for is kept (an order
#: in Shopping, a booking in Travel). A reversal reads it there before releasing anything.
DOMAIN = "order" if "orders" in store.CONTAINERS else "booking"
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
    assert assurance.ceremony_configured() is False and assurance.ceremony_verifier_written() is False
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
        #: The status Transaction Search answers with; anything but 201 carries no results.
        self.search_status = 201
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
            if self.search_status != 201:
                return httpx.Response(self.search_status)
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
    return provider.Purchase(domain=DOMAIN, business_ref=BUSINESS_REF, hold_id=hold,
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
    # Nothing new is sent, and the refusal carries the earlier attempt's outcome rather than
    # a blank "not sent": that attempt may still hold money.
    assert (again.status, again.exposure, again.code, again.new_attempt, again.committed) == (
        "unknown", "POSSIBLE", "payment_outcome_unknown", False, False)
    assert again.references["newAttempt"] == "not_sent" and again.references["attempt"] == "1"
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

    # Zero reopen: a fresh approval and instruction for the same purchase sends nothing, and
    # the refusal says the earlier attempt is unresolved rather than that nothing was sent.
    await rail.instruct(payer, hold="cnf-2")
    again = await rail.provider.execute(_purchase(hold="cnf-2"))
    assert (again.status, again.exposure, again.code, again.new_attempt) == (
        "unknown", "NONE", "payment_outcome_unknown", False)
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
    # The search finds it; its own Details record, read by id, is what it settles on.
    rail.processor.transactions["txn-a"] = _our_authorization()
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


async def test_a_known_transaction_is_retrieved_and_its_lifecycle_searched(rail):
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
    # The known id is retrieved, and the exact reference is always searched as well, so a
    # reversal or capture beside it would be seen. Read-only either way.
    assert {(r["method"], r["path"]) for r in rail.processor.requests[before:]} == {
        ("GET", "/tss/v2/transactions/txn-1"), ("POST", "/tss/v2/searches")}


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
    rail.processor.transactions["txn-a"] = _our_authorization()
    assert (await rail.provider.reconcile(BUSINESS_REF))["source"] == "search"
    # The stored value never reaches a path; the search's own valid id is what is read.
    assert {(r["method"], r["path"]) for r in rail.processor.requests[before:]} == {
        ("POST", "/tss/v2/searches"), ("GET", "/tss/v2/transactions/txn-a")}
    assert (await ledger.read(BUSINESS_REF, USER))["reconciliation"][-1]["storedTransactionInvalid"] is True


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
    """The release this build can make: an attempt made under the claim-first protocol — stamped
    by the write that created it, as every attempt this build makes is — whose order or booking
    no writer has claimed (its writer stopped after the payment). Any writer of it must take a
    claim on this record first, which the reversal's own conditional step excludes; one that
    tries afterwards is refused (``test_a_reversal_that_lands_before_the_order_is_claimed…``)."""
    payer = rail.bind()
    await rail.instruct(payer)
    assert (await rail.provider.execute(_purchase())).status == "authorized"
    made = await ledger.read(BUSINESS_REF, USER)
    assert ledger.unfenced_writers(made) == "" and "finalization" not in made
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
    return {"id": hold, "userId": USER, "sessionId": SESSION, "totalUsd": 120.0, "expiresAt": time.time() + 600,
            "status": "pending"}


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


async def test_the_intake_finds_a_hold_by_its_page_reference_only_among_the_callers_own(rail):
    """The 00:29Z review's hold reference. A page names its own approval by a one-way digest of
    the hold's id, never the id, which is the bearer token the approval is redeemed with. The
    intake looks for it only among this caller's holds in this conversation, then checks it
    exactly as it checks an id: the reference grants nothing on its own."""
    provider.set_provider(rail.provider)
    rail.bind()
    await store.upsert("confirmations", _hold())
    await store.upsert("confirmations", dict(_hold("cnf-2"), sessionId="conv-9"))
    await store.upsert("confirmations", dict(_hold("cnf-3"), expiresAt=time.time() - 1))
    await store.upsert("confirmations", dict(_hold("cnf-4"), userId="someone-else"))
    reference = provider.hold_reference("cnf-1")
    assert reference.startswith(provider.HOLD_REFERENCE_PREFIX) and "cnf-1" not in reference
    assert reference == provider.hold_reference("cnf-1") != provider.hold_reference("cnf-2")
    sample = {"assuranceData": [{"verificationType": "DEVICE", "verificationEntity": "10"}]}

    async def intake(hold_id: str, intent: str = "create") -> str:
        answer = await provider.intake_assurance(hold_id=hold_id, intent=intent, result=sample)
        assert answer["accepted"] is False
        return answer["code"]

    # Found, and then refused exactly as the id is: only Visa's ceremony cannot be verified.
    assert await intake(reference) == "assurance_ceremony_not_configured"
    assert await intake(reference, intent="cancel") == "assurance_wrong_instruction"
    # Another conversation's, an expired one, another person's, and one that names nothing.
    assert await intake(provider.hold_reference("cnf-2")) == "hold_not_found"
    assert await intake(provider.hold_reference("cnf-3")) == "hold_expired"
    assert await intake(provider.hold_reference("cnf-4")) == "hold_not_found"
    assert await intake(provider.HOLD_REFERENCE_PREFIX + "0" * 32) == "hold_not_found"
    # Only the hold the card shows for its purchase: a later quote on the same cart replaces
    # it even where the sweep that retires it failed; a hold on another cart does not.
    now = time.time()
    await store.upsert("confirmations", dict(_hold("cnf-5"), cartId="cart-a", createdAt=now - 30))
    await store.upsert("confirmations", dict(_hold("cnf-6"), cartId="cart-a", createdAt=now - 20))
    await store.upsert("confirmations", dict(_hold("cnf-7"), cartId="cart-b", createdAt=now - 10))
    assert await intake(provider.hold_reference("cnf-5")) == "hold_not_found"
    assert await intake(provider.hold_reference("cnf-6")) == "assurance_ceremony_not_configured"
    assert await intake(provider.hold_reference("cnf-7")) == "assurance_ceremony_not_configured"
    # A malformed issue time on a row of the caller's own neither raises nor names it newer.
    await store.upsert("confirmations", dict(_hold("cnf-8"), cartId="cart-c", createdAt="not-a-time"))
    assert await intake(provider.hold_reference("cnf-8")) == "assurance_ceremony_not_configured"
    assert [d for d in await _stored() if d.get("kind") in ("assurance", "spent", "instruction")] == []
    assert rail.sent() == (0, 0)


def _record(hold: str, purchase: str = "cart-a", *, at: float, status: str = "pending",
            session: str = SESSION, user: str = USER, expires: float | None = None) -> dict:
    """A hold, or — with another status — a closed record, for one purchase."""
    return {"id": hold, "userId": user, "sessionId": session, "cartId": purchase, "createdAt": at,
            "expiresAt": at + 600 if expires is None else expires, "status": status, "totalUsd": 120.0}


def test_the_newest_record_for_a_purchase_decides_whether_an_approval_is_waiting():
    """The 02:26Z review: a re-quote's sweep failed, leaving the first quote in the store, and
    withdrawing the re-quote deleted it — so the first quote, the newest *open* hold left,
    came back. The newest *record* decides: a later quote replaces an earlier one, and a
    withdrawal, a decline or a newer expired quote closes every earlier hold for the purchase."""
    now = time.time()
    first, second = _record("cnf-1", at=now - 30), _record("cnf-2", at=now - 20)
    assert provider.current_hold([second, first], "cart-a", now=now) is second
    assert provider.hold_is_current(second, [second, first]) and not provider.hold_is_current(first, [second, first])
    # The re-quote was withdrawn: deleted, with the withdrawal recorded as the newest record.
    withdrawn = _record("wdr-1", at=now - 10, status="closed")
    assert provider.current_hold([withdrawn, first], "cart-a", now=now) is None
    assert not provider.hold_is_current(first, [withdrawn, first])
    # Declined, or a newer quote that expired unused: closed the same way.
    assert provider.current_hold([dict(second, status="declined"), first], "cart-a", now=now) is None
    assert provider.current_hold([dict(second, expiresAt=now - 1), first], "cart-a", now=now) is None
    # A quote after the withdrawal is the one waiting.
    third = _record("cnf-3", at=now - 5)
    assert provider.current_hold([third, withdrawn, first], "cart-a", now=now) is third
    # Another purchase's, conversation's or person's record is not this purchase's.
    rows = [_record("wdr-2", "cart-b", at=now - 1, status="closed"),
            _record("wdr-3", at=now - 1, status="closed", session="conv-9"),
            _record("wdr-4", at=now - 1, status="closed", user="someone-else"), third, withdrawn, first]
    assert provider.current_hold(rows, "cart-a", user_id=USER, session_id=SESSION, now=now) is third
    assert provider.hold_is_current(third, rows, user_id=USER, session_id=SESSION)
    assert provider.current_hold(rows, "cart-b", user_id=USER, session_id=SESSION, now=now) is None
    # At one moment a closed record outranks an open hold; two open holds are both current.
    assert provider.current_hold([_record("cnf-5", at=now), _record("wdr-5", at=now, status="closed")],
                                 "cart-a") is None
    twin = _record("cnf-6", at=now)
    assert provider.hold_is_current(twin, [twin, _record("cnf-7", at=now)])
    # Expiry is the caller's to check: without ``now``, an expired current hold is returned.
    lapsed = _record("cnf-8", "cart-c", at=now - 700, expires=now - 100)
    assert provider.current_hold([lapsed], "cart-c") is lapsed
    assert provider.current_hold([lapsed], "cart-c", now=now) is None
    # A hold older than every record read — one no approval card could show — is not current.
    assert not provider.hold_is_current(first, [third, withdrawn])


async def test_the_intake_refuses_a_hold_its_purchase_has_moved_past(rail):
    """The 02:26Z review, at the intake: a hold left in the store after a re-quote that was then
    withdrawn names nothing — by its id or by its reference — and neither does a declined
    hold. Another cart's, and another conversation's withdrawal, change nothing here."""
    provider.set_provider(rail.provider)
    rail.bind()
    now = time.time()
    await store.upsert("confirmations", dict(_hold("cnf-1"), cartId="cart-a", createdAt=now - 30))
    await store.upsert("confirmations", dict(_hold("cnf-x"), cartId="cart-x", createdAt=now - 25))
    await store.upsert("confirmations", dict(_hold("cnf-y"), cartId="cart-y", createdAt=now - 20))
    sample = {"assuranceData": [{"verificationType": "DEVICE", "verificationEntity": "10"}]}

    async def intake(hold_id: str) -> str:
        answer = await provider.intake_assurance(hold_id=hold_id, intent="create", result=sample)
        assert answer["accepted"] is False
        return answer["code"]

    assert await intake(provider.hold_reference("cnf-1")) == "assurance_ceremony_not_configured"
    await store.upsert("confirmations", _record("wdr-a", at=now - 10, status="closed"))
    assert await intake("cnf-1") == "hold_not_found"
    assert await intake(provider.hold_reference("cnf-1")) == "hold_not_found"
    await store.upsert("confirmations", dict(_hold("cnf-d"), cartId="cart-d", createdAt=now - 5, status="declined"))
    assert await intake("cnf-d") == "hold_not_found"
    assert await intake(provider.hold_reference("cnf-d")) == "hold_not_found"
    await store.upsert("confirmations", _record("wdr-y", "cart-y", at=now - 1, status="closed", session="conv-9"))
    for untouched in ("cnf-x", "cnf-y"):
        assert await intake(provider.hold_reference(untouched)) == "assurance_ceremony_not_configured"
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
# An instruction is used by exactly one of a purchase and a cancellation
# --------------------------------------------------------------------------------

def _gate_first(monkeypatch, target, name: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first call to ``target.name`` until released."""
    entered, release = asyncio.Event(), asyncio.Event()
    real = getattr(target, name)
    count = 0

    async def gated(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            entered.set()
            await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(target, name, gated)
    return entered, release


def _gate_transition(monkeypatch, state: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first conditional write that moves a record to ``state``, after its read."""
    entered, release = asyncio.Event(), asyncio.Event()
    real = ledger.transition

    async def gated(doc, **changes):
        if changes.get("state") == state and not release.is_set():
            entered.set()
            await release.wait()
        return await real(doc, **changes)

    monkeypatch.setattr(ledger, "transition", gated)
    return entered, release


async def _stored_instruction(hold: str = "cnf-1") -> dict:
    return await store.read("payments", provider.instruction_doc_id(hold), USER) or {}


async def test_a_cancellation_that_finishes_first_leaves_the_purchase_nothing_to_send(keys, rail, monkeypatch):
    """Codex's reproduction: the purchase read the instruction active, a cancellation finished
    while its session was opening, and the purchase then issued, authorized and overwrote
    ``cancelled`` with ``used``. Now it takes the instruction only by a conditional write,
    finds nothing to take, and sends nothing: no credential, no processor call."""
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await subject.instruct(payer)
    entered, release = _gate_first(monkeypatch, subject.provider, "_open_session")
    pending = asyncio.create_task(subject.provider.execute(_purchase()))
    await asyncio.wait_for(entered.wait(), 5)
    cancelled = await subject.provider.cancel_instruction(hold_id="cnf-1", evidence=_cancel_evidence(payer))
    assert cancelled["state"] == "cancelled"
    release.set()
    outcome = await pending
    assert (outcome.status, outcome.exposure, outcome.committed, outcome.code) == (
        "not_sent", "NONE", False, "instruction_not_available")
    assert subject.mcp.calls("get-transaction-credentials") == [] and subject.processor.requests == []
    instruction = await _stored_instruction()
    assert instruction["state"] == "cancelled" and not instruction.get("usedBy")
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == ledger.NOT_SENT


async def test_a_purchase_that_took_the_instruction_first_makes_a_cancellation_refuse(keys, rail, monkeypatch):
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await subject.instruct(payer)
    entered, release = _gate_first(monkeypatch, subject.provider, "_issue_authorize_report")
    pending = asyncio.create_task(subject.provider.execute(_purchase()))
    await asyncio.wait_for(entered.wait(), 5)
    assert (await _stored_instruction())["state"] == "in_use"
    with pytest.raises(ledger.NoReplay) as refused:
        await subject.provider.cancel_instruction(hold_id="cnf-1", evidence=_cancel_evidence(payer))
    assert refused.value.code == "instruction_not_active"
    release.set()
    outcome = await pending
    assert (outcome.status, outcome.committed) == ("authorized", True)
    assert subject.mcp.calls("cancel-purchase-instruction") == []
    instruction = await _stored_instruction()
    assert (instruction["state"], instruction["usedBy"]) == ("used", BUSINESS_REF)


@pytest.mark.parametrize("first", ["cancellation", "purchase"])
async def test_when_both_read_the_instruction_active_only_the_first_write_is_used(keys, rail, monkeypatch, first):
    """Both orders of the two conditional writes, each held after its read: whichever lands
    first wins, the other is refused before it sends anything, and neither final state is
    overwritten by the loser."""
    subject = _instruction_rail(keys)
    payer = subject.bind()
    await subject.instruct(payer)
    entered, release = _gate_transition(monkeypatch, "in_use" if first == "cancellation" else "cancelling")
    if first == "cancellation":
        pending = asyncio.create_task(subject.provider.execute(_purchase()))
        await asyncio.wait_for(entered.wait(), 5)
        cancelled = await subject.provider.cancel_instruction(hold_id="cnf-1", evidence=_cancel_evidence(payer))
        assert cancelled["state"] == "cancelled"
        release.set()
        outcome = await pending
        assert (outcome.status, outcome.code, outcome.committed) == ("not_sent", "instruction_changed", False)
        assert subject.mcp.calls("get-transaction-credentials") == [] and subject.processor.requests == []
        assert len(subject.mcp.calls("cancel-purchase-instruction")) == 1
        final = "cancelled"
    else:
        pending = asyncio.create_task(
            subject.provider.cancel_instruction(hold_id="cnf-1", evidence=_cancel_evidence(payer)))
        await asyncio.wait_for(entered.wait(), 5)
        outcome = await subject.provider.execute(_purchase())
        assert (outcome.status, outcome.committed) == ("authorized", True)
        release.set()
        with pytest.raises(ledger.NoReplay) as refused:
            await pending
        assert refused.value.code == "instruction_changed"
        assert subject.mcp.calls("cancel-purchase-instruction") == []
        final = "used"
    assert (await _stored_instruction())["state"] == final


@pytest.mark.parametrize("state", ["in_use", "in_doubt", "used", "cancelling", "cancel_unknown", "cancelled"])
async def test_an_instruction_that_is_not_active_is_never_used_by_a_purchase(rail, state):
    payer = rail.bind()
    await rail.instruct(payer, state=state)
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure, outcome.committed) == ("not_sent", "NONE", False)
    assert rail.sent() == (0, 0)
    assert (await _stored_instruction())["state"] == state


async def test_an_instruction_taken_for_an_attempt_that_never_sent_is_let_go(rail, monkeypatch):
    payer = rail.bind()
    await rail.instruct(payer)
    _fail_when(monkeypatch, ledger, "begin_step", lambda claim, op, **_: op == "issue_credentials")
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure) == ("not_sent", "NONE")
    assert rail.mcp.calls("get-transaction-credentials") == []
    assert (await _stored_instruction())["state"] == "active"


# --------------------------------------------------------------------------------
# A refused repeat carries the earlier attempt's money, never a blank "nothing held"
# --------------------------------------------------------------------------------

async def test_a_repeat_after_an_authorization_says_it_is_held_and_sends_nothing(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    assert (await rail.provider.execute(_purchase())).status == "authorized"
    before = rail.sent()
    await rail.instruct(payer, hold="cnf-2")
    again = await rail.provider.execute(_purchase(hold="cnf-2"))
    assert (again.status, again.exposure, again.committed, again.new_attempt, again.may_hold_money) == (
        "authorized", "HELD", False, False, True)
    assert again.code == "payment_already_authorized"
    assert (again.references["processorTransactionId"], again.references["transactionReference"]) == (
        "txn-1", BUSINESS_REF + "-a1")
    assert rail.sent() == before
    assert (await _stored_instruction("cnf-2"))["state"] == "active"


@pytest.mark.parametrize(("record", "expected"), [
    ({"state": "dispatching", "exposure": "NONE", "steps": []}, ("unknown", "POSSIBLE")),
    ({"state": "unknown", "exposure": "HELD",
      "steps": [{"op": "authorize", "state": "unknown", "exposure": "HELD", "processorTransactionId": "txn-9",
                 "clientReference": BUSINESS_REF + "-a1"}]}, ("unknown", "HELD")),
    # Left by an earlier, defective build: an authorization filed as failed_safe.
    ({"state": "failed_safe", "exposure": "NONE",
      "steps": [{"op": "authorize", "state": "authorized", "processorTransactionId": "txn-9",
                 "clientReference": BUSINESS_REF + "-a1"}]}, ("unknown", "HELD")),
], ids=["dispatching", "held-for-review", "legacy-failed-safe"])
async def test_a_repeat_against_an_unresolved_record_keeps_what_it_may_hold(rail, record, expected):
    payer = rail.bind()
    await rail.instruct(payer)
    await store.upsert("payments", {
        "id": ledger.purchase_doc_id(BUSINESS_REF), "userId": USER, "kind": "purchase", "businessRef": BUSINESS_REF,
        "provider": "visa_sandbox", "owner": payer.owner(), "purchase": _purchase().summary(), "attempt": 1,
        "history": [], **record,
    })
    again = await rail.provider.execute(_purchase())
    assert (again.status, again.exposure, again.new_attempt, again.committed) == (*expected, False, False)
    assert again.references["newAttempt"] == "not_sent"
    assert rail.sent() == (0, 0)


async def test_a_repeat_against_someone_elses_record_describes_none_of_their_money(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    await store.upsert("payments", {
        "id": ledger.purchase_doc_id(BUSINESS_REF), "userId": USER, "kind": "purchase", "businessRef": BUSINESS_REF,
        "provider": "visa_sandbox", "owner": dict(payer.owner(), app="another-application"),
        "purchase": _purchase().summary(), "attempt": 1, "history": [], "state": "authorized", "exposure": "HELD",
        "processorTransactionId": "txn-theirs", "steps": [],
    })
    again = await rail.provider.execute(_purchase())
    assert (again.status, again.exposure, again.code) == ("not_sent", "NONE", "payment_ledger_owner_mismatch")
    assert "processorTransactionId" not in again.references and "attempt" not in again.references
    assert rail.sent() == (0, 0)


async def test_a_repeat_whose_record_cannot_be_read_is_unknown_never_none(rail, monkeypatch):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    # The claim reads the record and refuses; the read that would describe it then fails.
    reads = {"n": 0}

    def second_read(*_, **__) -> bool:
        reads["n"] += 1
        return reads["n"] == 2

    _fail_when(monkeypatch, ledger, "read", second_read)
    again = await rail.provider.execute(_purchase())
    assert (again.status, again.exposure, again.new_attempt, again.code) == (
        "unknown", "POSSIBLE", False, "payment_outcome_unknown")
    assert reads["n"] == 2


# --------------------------------------------------------------------------------
# Reconciliation settles only on consistent lifecycle evidence
# --------------------------------------------------------------------------------

def _related(**changes) -> dict:
    """A later record about the same attempt — by default a successful reversal of it."""
    record = _our_authorization(id="txn-rev", status="REVERSED", applicationInformation={
        "applications": [{"name": "ics_auth_reversal", "rCode": "1", "reasonCode": "100"}]})
    record.update(changes)
    return record


@pytest.mark.parametrize(("hits", "reason"), [
    # Codex's fixture: the exact authorization and a successful same-attempt reversal of it.
    ([_our_authorization(), _related(originalTransactionId="txn-a")], "related_lifecycle_record"),
    ([_our_authorization(), _related(status="VOIDED", applicationInformation={
        "applications": [{"name": "ics_void", "rCode": "1"}]})], "related_lifecycle_record"),
    ([_our_authorization(), _related(status="TRANSMITTED", applicationInformation={
        "applications": [{"name": "ics_credit", "rCode": "1"}]})], "related_lifecycle_record"),
    ([_our_authorization(), _related(status="PENDING", applicationInformation={
        "applications": [{"name": "ics_bill", "rCode": "1"}]})], "related_lifecycle_record"),
    # Under another reference, but naming the authorization: still about it.
    ([_our_authorization(), _related(clientReferenceInformation={"code": "operator-1"},
                                     _links={"relatedTransactions": [{"href": "/tss/v2/transactions/txn-a"}]})],
     "related_lifecycle_record"),
    # Same reference, nothing undoing it, and not an authorization that succeeded: ambiguity.
    ([_our_authorization(), _our_authorization(id="txn-b", applicationInformation={
        "applications": [{"name": "ics_auth", "rCode": "0", "reasonCode": "481"}]})], "ambiguous_related_records"),
], ids=["reversal", "void", "refund", "capture", "reversal-by-link", "second-declined-auth"])
async def test_a_related_lifecycle_record_or_ambiguity_prevents_settling_as_authorized(rail, hits, reason):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    rail.processor.search_hits = hits
    rail.processor.transactions["txn-a"] = _our_authorization()
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, reason)
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"]) == ("unknown", "POSSIBLE")
    assert record["reconciliation"][-1]["reason"] == reason
    assert all(r["method"] in ("GET", "POST") and "reversals" not in r["path"] for r in rail.processor.requests[1:])


async def test_a_retrieved_record_must_name_the_transaction_that_was_asked_for(rail):
    # Codex's fixture: the retrieve for txn-1 answers with a different transaction.
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "review"
    await rail.provider.execute(_purchase())
    rail.processor.transactions["txn-1"] = _our_authorization(id="different-transaction")
    rail.processor.search_hits = [_our_authorization(id="txn-1")]
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, "retrieved_id_mismatch")
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "unknown"


async def test_a_known_transaction_is_never_settled_from_some_other_record(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "review"
    await rail.provider.execute(_purchase())
    # txn-1 cannot be read; the search offers a different, otherwise perfect, authorization.
    rail.processor.search_hits = [_our_authorization(id="txn-other")]
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, "known_transaction_not_matched")


@pytest.mark.parametrize(("details", "reason"), [
    (None, "lifecycle_not_checked"),
    (_our_authorization(id="txn-z"), "retrieved_id_mismatch"),
    (_our_authorization(orderInformation={"amountDetails": {"totalAmount": "12.00", "currency": "USD"}}),
     "details_do_not_match"),
    (_our_authorization(_links={"relatedTransactions": [{"href": "https://apitest.cybersource.com/tss/v2/transactions/txn-c",
                                                         "method": "GET"}]}), "linked_related_transactions"),
    (_our_authorization(_links={"relatedTransactions": [{"method": "GET"}]}), "linked_related_transactions"),
], ids=["details-unreadable", "details-other-id", "details-other-amount", "details-link-a-capture", "details-unreadable-link"])
async def test_a_search_match_settles_only_on_its_own_details_record(rail, details, reason):
    """The search finds the attempt's one exact authorization; its Transaction Details record,
    read by id, must agree and link to nothing else before it is settled."""
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    rail.processor.search_hits = [_our_authorization()]
    if details is not None:
        rail.processor.transactions["txn-a"] = details
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, reason)
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "unknown"


async def test_a_search_that_does_not_answer_settles_nothing(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "review"
    await rail.provider.execute(_purchase())
    rail.processor.transactions["txn-1"] = _our_authorization(id="txn-1")
    rail.processor.search_status = 503
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"]) == (False, "lifecycle_not_checked")
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "unknown"


def test_linked_transactions_reads_only_the_related_links():
    own = {"id": "txn-a", "_links": {"self": {"href": "/tss/v2/transactions/txn-a"},
                                     "relatedTransactions": [{"href": "/tss/v2/transactions/txn-a"},
                                                             {"href": "/tss/v2/transactions/txn-c/"},
                                                             {"href": "/tss/v2/transactions/not an id"}]}}
    assert processor.linked_transactions(own) == ["txn-c", "unreadable"]
    assert processor.linked_transactions({"id": "txn-a", "_links": {"relatedTransactions": []}}) == []
    assert processor.linked_transactions({"id": "txn-a"}) == []
    assert processor.linked_transactions("not a record") == []


# --------------------------------------------------------------------------------
# Owed reports: by hand, once, and only when provably never sent
# --------------------------------------------------------------------------------

async def _authorized_owing(rail, monkeypatch, report: str) -> principal.PaymentPrincipal:
    """An authorized purchase whose report to Visa stands at ``report``, reached the way it is.

    ``pending``: the write that would have taken the report failed, so it was never taken.
    ``reporting``: it was taken, and the actor stopped before recording a step (here, its
    report call raised before anything was recorded) — provably never sent."""
    payer = rail.bind()
    await rail.instruct(payer)
    received = rail.mcp.handlers["confirmations"]
    failing = {"on": True}
    if report == "pending":
        _fail_when(monkeypatch, ledger, "commit",
                   lambda claim, change, **_: failing["on"] and claim.doc.get("report") == "pending")
    elif report == "reporting":
        _fail_when(monkeypatch, provider.VisaSandboxProvider, "_report", lambda *_, **__: failing["on"])
    elif report == "not_reported":
        rail.mcp.handlers["confirmations"] = lambda request, body: httpx.Response(401)
    elif report == "report_unknown":
        rail.mcp.handlers["confirmations"] = _raise(httpx.ReadTimeout)
    elif report == "report_tool_error":
        rail.mcp.handlers["confirmations"] = lambda request, body: _tool_ok(body, {"error": "x"}, is_error=True)
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.exposure) == ("authorized", "HELD")
    assert (await ledger.read(BUSINESS_REF, USER))["report"] == report
    failing["on"] = False
    rail.mcp.handlers["confirmations"] = received
    return payer


@pytest.mark.parametrize("report", ["pending", "reporting", "not_reported"])
async def test_an_owed_report_that_never_left_is_delivered_once_by_hand(rail, monkeypatch, report):
    await _authorized_owing(rail, monkeypatch, report)
    first = [c["params"]["arguments"] for c in rail.mcp.calls("confirmations")]
    delivered = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert delivered == {"delivered": True, "report": "reported", "attempt": 1, "remaining": 0}
    calls = [c["params"]["arguments"] for c in rail.mcp.calls("confirmations")]
    assert len(calls) == len(first) + 1
    sent = calls[-1]
    # Built from the allowlisted inputs kept with the money: the same confirmation as the
    # one that never left, and never a credential.
    if first:
        assert sent["confirmationData"] == first[0]["confirmationData"]
    assert sent["confirmationData"][0]["paymentConfirmationData"]["transactionStatus"] == "APPROVED"
    text = json.dumps(sent)
    assert TOKEN_NUMBER not in text and CRYPTOGRAM not in text
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["report"] == "reported" and set(record["reportInputs"]) <= ledger.REPORT_INPUT_FIELDS
    assert (record["state"], record["exposure"]) == ("authorized", "HELD")
    # Once: a delivered report is not deliverable again, and nothing more is sent.
    again = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (again["delivered"], again["reason"]) == (False, "report_not_deliverable")
    assert len(rail.mcp.calls("confirmations")) == len(first) + 1
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments"]


@pytest.mark.parametrize("report", ["report_unknown", "report_tool_error"])
async def test_a_report_that_may_have_reached_visa_is_never_sent_again(rail, monkeypatch, report):
    await _authorized_owing(rail, monkeypatch, report)
    before = rail.sent()
    refused = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (refused["delivered"], refused["reason"]) == (False, "report_not_deliverable")
    assert rail.sent() == before
    assert (await ledger.read(BUSINESS_REF, USER))["report"] == report


async def test_a_report_whose_step_may_have_left_is_refused_even_if_marked_owed(rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "report_unknown")
    record = await ledger.read(BUSINESS_REF, USER)
    record["report"] = "pending"
    await store.upsert("payments", {k: v for k, v in record.items() if not k.startswith("_")})
    before = rail.sent()
    refused = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (refused["delivered"], refused["reason"]) == (False, "report_may_have_been_sent")
    assert rail.sent() == before


async def test_two_deliveries_of_one_owed_report_send_it_once(rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "pending")
    results = await asyncio.gather(rail.provider.deliver_owed_report(BUSINESS_REF),
                                   rail.provider.deliver_owed_report(BUSINESS_REF))
    assert sorted(r["delivered"] for r in results) == [False, True]
    assert {r.get("reason") for r in results if not r["delivered"]} <= {"report_in_progress", "report_not_deliverable"}
    assert len(rail.mcp.calls("confirmations")) == 1


async def test_an_owed_report_is_not_sent_while_visas_report_schema_is_unpinned(keys, rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "pending")
    # The same Visa endpoint, reached by a build that has not pinned the report schema.
    unpinned = Rail(keys, contract_pins=lambda: {k: v for k, v in PINS.items() if k != "confirmations"},
                    mcp_transport=httpx.MockTransport(rail.mcp))
    refused = await unpinned.provider.deliver_owed_report(BUSINESS_REF)
    assert refused["delivered"] is False and refused["reason"] != "report_not_deliverable"
    assert rail.mcp.calls("confirmations") == []
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["report"] == "pending" and record["reportFailure"] == refused["reason"]
    # Given back exactly: deliverable later, once the schema is pinned.
    assert (await rail.provider.deliver_owed_report(BUSINESS_REF))["delivered"] is True


async def test_an_owed_report_is_delivered_only_for_its_own_customer(rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "pending")
    rail.bind(user="someone-else")
    refused = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (refused["delivered"], refused["reason"]) == (False, "not_found")
    assert rail.mcp.calls("confirmations") == []


async def test_an_owed_report_without_its_inputs_is_not_rebuilt_from_guesses(rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "pending")
    record = await ledger.read(BUSINESS_REF, USER)
    record["reportInputs"] = {**record["reportInputs"], "cardNumber": TOKEN_NUMBER}
    await store.upsert("payments", {k: v for k, v in record.items() if not k.startswith("_")})
    refused = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (refused["delivered"], refused["reason"]) == (False, "report_inputs_missing")
    assert rail.mcp.calls("confirmations") == []


async def test_a_reconciled_authorization_owes_a_report_built_from_what_it_can_name(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    rail.processor.search_hits = [_our_authorization()]
    rail.processor.transactions["txn-a"] = _our_authorization()
    assert (await rail.provider.reconcile(BUSINESS_REF))["reconciled"] is True
    inputs = (await ledger.read(BUSINESS_REF, USER))["reportInputs"]
    # The processor's own codes were never received, so they are absent, not invented.
    assert "responseCode" not in inputs and "authorizationCode" not in inputs
    assert (inputs["transactionReferenceId"], inputs["instructionId"]) == (ATTEMPT_REF, "visa-instr-1")
    assert (await rail.provider.deliver_owed_report(BUSINESS_REF))["delivered"] is True


async def _declined_unreported(rail) -> principal.PaymentPrincipal:
    """A declined attempt whose report never left: Visa's confirmations refused it unexecuted."""
    payer = rail.bind()
    await rail.instruct(payer)
    received = rail.mcp.handlers["confirmations"]
    rail.processor.mode = "decline"
    rail.mcp.handlers["confirmations"] = lambda request, body: httpx.Response(401)
    declined = await rail.provider.execute(_purchase())
    assert (declined.status, declined.exposure, declined.references["report"]) == (
        "declined", "NOT_AUTHORIZED", "not_reported")
    rail.processor.mode = "approve"
    rail.mcp.handlers["confirmations"] = received
    return payer


async def test_a_retry_after_a_decline_keeps_the_report_visa_is_still_owed_for_it(rail):
    """The code review's probe: a decline whose report never left, then a retry that is
    authorized. The retry moved the declined attempt into ``history``, which nothing that
    tracks or delivers reports read, so Visa would never have been told about the decline.
    It is carried, keyed by attempt, still tracked, and delivered once."""
    payer = await _declined_unreported(rail)
    await rail.instruct(payer, hold="cnf-2")
    retried = await rail.provider.execute(_purchase(hold="cnf-2"))
    assert (retried.status, retried.references["report"]) == ("authorized", "reported")
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["attempt"], record["report"]) == (2, "reported")
    (carried,) = record["earlierReports"]
    assert (carried["attempt"], carried["state"], carried["report"]) == (1, "declined", "not_reported")
    assert carried["reportInputs"]["transactionReferenceId"] == BUSINESS_REF + "-a1"
    assert all("earlierReports" not in entry for entry in record["history"])
    assert [r["id"] for r in await ledger.unreported(USER)] == [record["id"]]

    reports = len(rail.mcp.calls("confirmations"))
    delivered = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert delivered == {"delivered": True, "report": "reported", "attempt": 1, "remaining": 0}
    assert len(rail.mcp.calls("confirmations")) == reports + 1
    sent = rail.mcp.calls("confirmations")[-1]["params"]["arguments"]["confirmationData"][0]
    assert sent["transactionReferenceId"] == BUSINESS_REF + "-a1"
    assert sent["paymentConfirmationData"]["transactionStatus"] == "DECLINED"
    record = await ledger.read(BUSINESS_REF, USER)
    # Recorded with the attempt it reports; the current attempt's own report is untouched.
    assert record["earlierReports"][0]["report"] == "reported" and record["report"] == "reported"
    assert [s["state"] for s in record["earlierReports"][0]["steps"]] == ["not_executed", "succeeded"]
    assert [s["op"] for s in record["steps"]].count("report") == 1
    assert await ledger.unreported(USER) == []
    again = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (again["delivered"], again["reason"]) == (False, "report_not_deliverable")
    assert len(rail.mcp.calls("confirmations")) == reports + 1
    assert [r["path"] for r in rail.processor.requests] == ["/pts/v2/payments", "/pts/v2/payments"]


async def test_a_delivery_overtaken_by_a_retry_sends_nothing_and_its_report_stays_deliverable(rail, monkeypatch):
    """A retry landing while a delivery is opening its session, before it takes the report.
    The retry's write moves the record's version, so the delivery's acquisition — conditional
    on the version it read — fails, it sends nothing, and it cannot write over the new
    attempt's report. The report is carried as not reported, and a later delivery sends it,
    once."""
    payer = await _declined_unreported(rail)
    entered, release = _gate_first(monkeypatch, rail.provider, "_open_session")
    pending = asyncio.create_task(rail.provider.deliver_owed_report(BUSINESS_REF))
    await asyncio.wait_for(entered.wait(), 5)
    assert (await ledger.read(BUSINESS_REF, USER))["report"] == "not_reported"
    await rail.instruct(payer, hold="cnf-2")
    retried = await rail.provider.execute(_purchase(hold="cnf-2"))
    assert (retried.status, retried.references["report"]) == ("authorized", "reported")
    reports = len(rail.mcp.calls("confirmations"))
    release.set()
    overtaken = await pending
    assert (overtaken["delivered"], overtaken["report"], overtaken["attempt"]) == (False, "not_reported", 1)
    assert len(rail.mcp.calls("confirmations")) == reports
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["attempt"], record["report"]) == (2, "reported")
    assert record["earlierReports"][0]["report"] == "not_reported"
    delivered = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (delivered["delivered"], delivered["attempt"]) == (True, 1)
    assert len(rail.mcp.calls("confirmations")) == reports + 1


def _settled_record(payer, **fields) -> dict:
    """A purchase record for attempt 1, settled as ``fields`` say, for the ledger itself."""
    return {
        "id": ledger.purchase_doc_id(BUSINESS_REF), "userId": USER, "kind": "purchase", "businessRef": BUSINESS_REF,
        "provider": "visa_sandbox", "owner": payer.owner(), "purchase": dict(PURCHASE), "attempt": 1, "history": [],
        "state": "declined", "exposure": "NOT_AUTHORIZED",
        "steps": [{"op": "authorize", "state": "declined", "exposure": "NOT_AUTHORIZED"}], **fields,
    }


@pytest.mark.parametrize(("report", "steps", "carried"), [
    ("pending", [], "pending"),
    ("not_reported", ["not_executed"], "not_reported"),
    ("reporting", [], "not_reported"),
    ("reporting", ["not_executed"], "not_reported"),
    ("reporting", ["dispatching"], "report_unknown"),
    ("report_unknown", ["unknown"], "report_unknown"),
    ("report_tool_error", ["tool_error"], "report_tool_error"),
    ("reported", ["succeeded"], None),
    ("not_applicable", [], None),
], ids=["pending", "not-reported", "claimed-nothing-recorded", "claimed-after-a-refused-try",
        "claimed-step-recorded", "unknown", "tool-error", "reported", "none-owed"])
async def test_a_reopen_carries_exactly_the_reports_still_owed_or_uncertain(payer, report, steps, carried):
    await store.upsert("payments", _settled_record(payer, report=report, reportInputs={"orderId": BUSINESS_REF},
                                                   steps=[{"op": "authorize", "state": "declined",
                                                           "exposure": "NOT_AUTHORIZED"},
                                                          *({"op": "report", "state": s} for s in steps)]))
    claim = await _claim(payer)
    assert claim.attempt == 2 and "report" not in claim.doc and "reportInputs" not in claim.doc
    if carried is None:
        assert "earlierReports" not in claim.doc
        assert await ledger.unreported(USER) == []
        return
    (entry,) = claim.doc["earlierReports"]
    assert (entry["attempt"], entry["state"], entry["report"]) == (1, "declined", carried)
    assert [s["state"] for s in entry["steps"]] == steps and entry["reportInputs"] == {"orderId": BUSINESS_REF}
    assert [r["id"] for r in await ledger.unreported(USER)] == [claim.doc["id"]]


async def test_a_carried_report_survives_every_later_retry(payer):
    await store.upsert("payments", _settled_record(payer, report="not_reported"))
    second = await _claim(payer)
    await ledger.settle(second, state=ledger.DECLINED, exposure="NOT_AUTHORIZED", report="reported")
    third = await _claim(payer)
    assert third.attempt == 3
    assert [(e["attempt"], e["report"]) for e in third.doc["earlierReports"]] == [(1, "not_reported")]
    assert len(third.doc["history"]) == 2 and all("earlierReports" not in h for h in third.doc["history"])


async def test_no_report_is_delivered_while_an_attempt_is_in_flight_on_the_record(rail):
    payer = await _declined_unreported(rail)
    await _claim(payer)
    before = rail.sent()
    refused = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (refused["delivered"], refused["reason"], refused["attempt"]) == (False, "attempt_in_progress", 2)
    assert rail.sent() == before
    assert (await ledger.read(BUSINESS_REF, USER))["earlierReports"][0]["report"] == "not_reported"


# --------------------------------------------------------------------------------
# Report status: what a purchase's owner may see of the reports it owes Visa
# --------------------------------------------------------------------------------

_PROJECTION_KEYS = {"report", "reports", "reports_owed", "reports_in_progress", "reports_uncertain",
                    "reports_blocked", "reports_total", "reports_omitted", "report_reason", "reversal_report"}
_ENTRY_KEYS = {"attempt", "current", "status", "reason"}


@pytest.mark.parametrize(("report", "status", "deliverable"), [
    ("pending", "pending", True),
    ("not_reported", "pending", True),
    ("report_unknown", "uncertain", False),
    ("report_tool_error", "uncertain", False),
], ids=["never-taken", "given-back", "unknown", "tool-error"])
async def test_report_status_is_the_decision_a_delivery_makes(rail, monkeypatch, report, status, deliverable):
    """The 22:34Z review: the page could not see that an ordinary authorized purchase still
    owed Visa its report. The status is the eligibility a delivery decides by — read
    earlier, and decided again on the exact version that delivery writes."""
    await _authorized_owing(rail, monkeypatch, report)
    shown = provider.report_status(await ledger.read(BUSINESS_REF, USER))
    assert (shown["report"], shown["reports_owed"]) == (status, 1 if deliverable else 0)
    (entry,) = shown["reports"]
    assert (entry["attempt"], entry["current"], entry["status"]) == (1, True, status)
    before = len(rail.mcp.calls("confirmations"))
    delivered = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert delivered["delivered"] is deliverable
    assert len(rail.mcp.calls("confirmations")) == before + (1 if deliverable else 0)
    after = provider.report_status(await ledger.read(BUSINESS_REF, USER))
    assert after["report"] == ("reported" if deliverable else status) and after["reports_owed"] == 0


async def test_a_report_taken_by_an_unfinished_delivery_is_shown_in_progress_not_offered(rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "reporting")
    record = await ledger.read(BUSINESS_REF, USER)
    taken = float(record["reportAcquisition"]["at"])
    assert provider.report_status(record, now=taken + 1)["report"] == "in_progress"
    (entry,) = provider.report_status(record, now=taken + 1)["reports"]
    assert entry["reason"] == "report_in_progress"
    # Its actor is presumed gone once longer than any report call has passed; taking it was
    # safe all along, because a delivery sends only after recording its step.
    stale = provider.report_status(record, now=taken + provider.REPORT_IN_PROGRESS_S + 1)
    assert (stale["report"], stale["reports_owed"]) == ("pending", 1)


async def test_report_status_lists_an_earlier_attempts_report_apart_from_the_current_one(rail):
    payer = await _declined_unreported(rail)
    await rail.instruct(payer, hold="cnf-2")
    assert (await rail.provider.execute(_purchase(hold="cnf-2"))).status == "authorized"
    shown = provider.report_status(await ledger.read(BUSINESS_REF, USER))
    assert shown["reports"] == [{"attempt": 1, "current": False, "status": "pending"},
                                {"attempt": 2, "current": True, "status": "reported"}]
    assert (shown["report"], shown["reports_owed"]) == ("pending", 1)
    assert (await rail.provider.deliver_owed_report(BUSINESS_REF))["attempt"] == 1
    shown = provider.report_status(await ledger.read(BUSINESS_REF, USER))
    assert [e["status"] for e in shown["reports"]] == ["reported", "reported"]
    assert (shown["report"], shown["reports_owed"]) == ("reported", 0)


async def test_report_status_never_shows_what_a_report_is_built_from(rail, monkeypatch):
    await _authorized_owing(rail, monkeypatch, "pending")
    record = await ledger.read(BUSINESS_REF, USER)
    shown = provider.report_status(record)
    assert set(shown) <= _PROJECTION_KEYS
    assert all(set(e) <= _ENTRY_KEYS for e in shown["reports"])
    text = json.dumps(shown)
    secrets = [v for v in record["reportInputs"].values() if len(str(v)) > 3]
    secrets += [record["processorTransactionId"], TOKEN_NUMBER, CRYPTOGRAM, record["owner"]["user"]]
    assert secrets and not [s for s in secrets if str(s) in text]


async def test_report_status_names_why_an_owed_report_cannot_be_sent_now(rail):
    payer = await _declined_unreported(rail)
    await _claim(payer)
    shown = provider.report_status(await ledger.read(BUSINESS_REF, USER))
    assert (shown["report"], shown["report_reason"], shown["reports_owed"]) == ("blocked", "attempt_in_progress", 0)
    assert shown["reports"][0] == {"attempt": 1, "current": False, "status": "blocked", "reason": "attempt_in_progress"}


@pytest.mark.parametrize(("fields", "status", "reason"), [
    ({"report": "pending", "reportInputs": {"orderId": BUSINESS_REF}}, "blocked", "report_inputs_missing"),
    ({"report": "pending", "state": "unknown", "exposure": "POSSIBLE"}, "blocked", "outcome_not_reportable"),
    ({"report": "reporting", "steps": [{"op": "report", "state": "dispatching"}]}, "uncertain",
     "report_may_have_been_sent"),
    ({"report": "something_new"}, "uncertain", "report_state_unrecognised"),
    ({"report": "not_applicable"}, "none", ""),
    ({}, "none", ""),
], ids=["inputs-missing", "outcome-unknown", "step-may-have-left", "unrecognised", "not-owed", "never-set"])
async def test_report_status_never_offers_a_report_a_delivery_would_refuse(payer, fields, status, reason):
    shown = provider.report_status(_settled_record(payer, **fields))
    (entry,) = shown["reports"]
    assert (shown["report"], entry["status"], entry.get("reason", ""), shown["reports_owed"]) == (status, status, reason, 0)


async def test_a_reversal_report_is_named_apart_from_the_outcome_reports(payer):
    reversed_ = _settled_record(payer, state="reversed", exposure="NONE", report="reported",
                                reversalReport="not_implemented")
    shown = provider.report_status(reversed_)
    assert (shown["report"], shown["reports_owed"], shown["reversal_report"]) == ("reported", 0, "not_implemented")
    await store.upsert("payments", reversed_)
    # A later attempt does not make the earlier reversal's report owed by anyone else.
    claim = await _claim(payer)
    assert provider.report_status(claim.doc)["reversal_report"] == "not_implemented"
    assert provider.report_status(_settled_record(payer, report="reported")).get("reversal_report") is None


def test_report_status_is_empty_for_anything_that_is_not_a_purchase_record():
    assert provider.report_status(None) == {} and provider.report_status({"kind": "spent"}) == {}


def _history(payer, statuses: dict[int, tuple[str, list]], *, current: int) -> dict:
    """A purchase record whose earlier attempts' carried reports stand as ``statuses`` say
    (attempt → (report word, report steps)); every other earlier attempt was reported."""
    doc = _settled_record(payer, report="pending",
                          reportInputs={k: "offline-" + k for k in provider.VisaSandboxProvider._REPORT_REQUIRED})
    doc["attempt"] = current
    doc["earlierReports"] = [
        {**_settled_record(payer, report=statuses.get(a, ("reported", []))[0],
                           steps=statuses.get(a, ("reported", []))[1]), "attempt": a}
        for a in range(1, current)
    ]
    return doc


def test_a_bounded_report_list_keeps_an_uncertain_earlier_attempt_in_view(payer):
    """The 00:29Z review: with twelve attempts, the list kept the first nine and the current
    one, so attempt 10 — which may have reached Visa — vanished beside a current report that
    can be sent. Unresolved attempts are listed before settled ones, and every status is
    counted over all attempts, with what the list leaves out said."""
    shown = provider.report_status(_history(payer, {10: ("report_unknown", [{"op": "report", "state": "unknown"}])},
                                            current=12))
    assert (shown["report"], shown["reports_owed"], shown["reports_uncertain"]) == ("pending", 1, 1)
    assert (shown["reports_total"], shown["reports_omitted"]) == (12, 2)
    listed = [(e["attempt"], e["status"]) for e in shown["reports"]]
    assert len(listed) == provider.REPORT_LIST_LIMIT and (10, "uncertain") in listed and listed[-1] == (12, "pending")
    assert listed == sorted(listed), "listed in attempt order"
    # Only settled attempts are left out, and they are counted, not described as settled.
    left_out = set(range(1, 13)) - {a for a, _ in listed}
    assert all(a not in (10, 12) for a in left_out) and len(left_out) == shown["reports_omitted"]


def test_report_status_counts_every_unresolved_attempt_the_list_cannot_hold(payer):
    unknown = ("report_unknown", [{"op": "report", "state": "unknown"}])
    shown = provider.report_status(_history(payer, {a: unknown for a in range(1, 16)}, current=16))
    assert (shown["report"], shown["reports_owed"], shown["reports_uncertain"]) == ("pending", 1, 15)
    assert (shown["reports_total"], shown["reports_omitted"]) == (16, 6)
    listed = [(e["attempt"], e["status"]) for e in shown["reports"]]
    assert listed == [(a, "uncertain") for a in range(1, 10)] + [(16, "pending")]


def test_report_status_lists_everything_when_the_history_fits(payer):
    shown = provider.report_status(_history(payer, {2: ("pending", [])}, current=3))
    assert [(e["attempt"], e["status"]) for e in shown["reports"]] == [(1, "reported"), (2, "blocked"), (3, "pending")]
    assert (shown["reports_total"], shown["reports_omitted"], shown["reports_blocked"]) == (3, 0, 1)


@pytest.mark.parametrize("fields", [
    {"attempt": "x"},
    {"report": "pending", "steps": ["not a step"]},
    {"earlierReports": [{"attempt": "y", "report": "pending"}]},
], ids=["attempt", "step", "earlier-attempt"])
async def test_report_status_claims_nothing_for_a_record_it_cannot_read(payer, fields):
    """A malformed record says nothing about its reports — and a page reading a receipt
    still gets the receipt, rather than an error from its report status."""
    assert provider.report_status(_settled_record(payer, **fields)) == {}


# --------------------------------------------------------------------------------
# One report acquisition, held at the exact version its own write produced
# --------------------------------------------------------------------------------

def _task() -> str:
    task = asyncio.current_task()
    return task.get_name() if task else ""


def _hold_write_response(monkeypatch, when) -> tuple[asyncio.Event, asyncio.Event]:
    """Let the first purchase-record write that ``when`` picks land, then hold back its answer.

    The write is in the store; only its response is late — the window in which another
    actor's write lands before this one's writer goes on."""
    written, release = asyncio.Event(), asyncio.Event()
    real = store.upsert
    fired = {"done": False}

    async def held(container, doc, **kwargs):
        stored = await real(container, doc, **kwargs)
        if not fired["done"] and container == "payments" and doc.get("kind") == "purchase" and when(doc):
            fired["done"] = True
            written.set()
            await release.wait()
        return stored

    monkeypatch.setattr(store, "upsert", held)
    return written, release


@pytest.mark.parametrize("late", ["inline_settled", "inline_acquired", "manual_acquired"])
async def test_one_report_is_sent_once_whichever_write_answer_is_late(rail, monkeypatch, late):
    """The review's inline/manual race and its mirror images. One actor's write lands and its
    answer is held back while another actor writes. The late actor then holds only the
    version its own write produced — never a later one read back — so its next write fails
    and it sends nothing: one report call, one succeeded step."""
    if late == "manual_acquired":
        await _authorized_owing(rail, monkeypatch, "pending")
        written, release = _hold_write_response(
            monkeypatch, lambda doc: doc.get("report") == "reporting" and _task() == "late")
        pending = asyncio.create_task(rail.provider.deliver_owed_report(BUSINESS_REF), name="late")
        await asyncio.wait_for(written.wait(), 5)
        other = await rail.provider.deliver_owed_report(BUSINESS_REF)
        assert other["delivered"] is True
        release.set()
        assert await pending == {"delivered": False, "reason": "report_in_progress", "report": "pending", "attempt": 1}
    else:
        payer = rail.bind()
        await rail.instruct(payer)
        state = "pending" if late == "inline_settled" else "reporting"
        written, release = _hold_write_response(monkeypatch, lambda doc: doc.get("report") == state and _task() == "late")
        pending = asyncio.create_task(rail.provider.execute(_purchase()), name="late")
        await asyncio.wait_for(written.wait(), 5)
        other = await rail.provider.deliver_owed_report(BUSINESS_REF)
        assert other["delivered"] is True
        release.set()
        outcome = await pending
        assert (outcome.status, outcome.exposure, outcome.references["report"]) == (
            "authorized", "HELD", "report_in_progress")
    assert len(rail.mcp.calls("confirmations")) == 1
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["report"] == "reported" and (record["state"], record["exposure"]) == ("authorized", "HELD")
    assert [s["state"] for s in record["steps"] if s["op"] == "report"] == ["succeeded"]


async def test_a_late_delivery_never_adopts_the_attempt_that_reopened_its_purchase(rail, monkeypatch):
    """The review's historical case: a delivery's write takes attempt 1's report and its answer
    is held back; the purchase is retried, and attempt 2 authorizes and reports. The late
    delivery holds only attempt 1's version, so it sends nothing into attempt 2's record; the
    report it had taken is carried as never sent, and the next delivery sends it, once."""
    payer = await _declined_unreported(rail)
    before = len(rail.mcp.calls("confirmations"))
    written, release = _hold_write_response(
        monkeypatch, lambda doc: doc.get("report") == "reporting" and _task() == "late")
    pending = asyncio.create_task(rail.provider.deliver_owed_report(BUSINESS_REF), name="late")
    await asyncio.wait_for(written.wait(), 5)
    await rail.instruct(payer, hold="cnf-2")
    assert (await rail.provider.execute(_purchase(hold="cnf-2"))).status == "authorized"
    release.set()
    late = await pending
    assert (late["delivered"], late["reason"], late["attempt"]) == (False, "report_in_progress", 1)
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["earlierReports"][0]["report"] == "not_reported"
    assert [s["state"] for s in record["steps"] if s["op"] == "report"] == ["succeeded"]
    final = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (final["delivered"], final["attempt"]) == (True, 1)
    sent = [c["params"]["arguments"]["confirmationData"][0]["transactionReferenceId"]
            for c in rail.mcp.calls("confirmations")[before:]]
    assert (sent.count(BUSINESS_REF + "-a1"), sent.count(BUSINESS_REF + "-a2")) == (1, 1)
    assert (await rail.provider.deliver_owed_report(BUSINESS_REF))["delivered"] is False


async def test_a_report_given_back_late_never_writes_into_an_attempt_under_way(rail, monkeypatch):
    """The code review's interleaving: a delivery took a carried report (attempt 1's), and its
    answer was held back while a retry reopened the purchase as attempt 3. The delivery's step
    write and its give-back both failed on its version; it then read the record again and
    wrote the give-back onto attempt 3's version, so attempt 3's next write failed: it
    answered "nothing sent" while its record stayed in flight for good. Nothing is written
    onto an attempt under way now. The report stays taken by nobody's step, and a later
    delivery sends it once."""
    payer = await _declined_unreported(rail)
    await rail.instruct(payer, hold="cnf-2")
    rail.processor.mode = "decline"
    assert (await rail.provider.execute(_purchase(hold="cnf-2"))).status == "declined"
    rail.processor.mode = "approve"
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["attempt"] == 2
    assert [(e["attempt"], e["report"]) for e in record["earlierReports"]] == [(1, "not_reported")]
    await rail.instruct(payer, hold="cnf-3")
    before = len(rail.mcp.calls("confirmations"))
    real = store.upsert
    acquired, answer, reopened, go = asyncio.Event(), asyncio.Event(), asyncio.Event(), asyncio.Event()
    landed = {"late": 0}

    async def interleave(container, doc, **kwargs):
        purchase = container == "payments" and doc.get("kind") == "purchase"
        if purchase and _task() == "attempt3" and reopened.is_set() and not go.is_set():
            await go.wait()  # attempt 3's first write after its reopen waits for the delivery to finish
        stored = await real(container, doc, **kwargs)
        if purchase and _task() == "attempt3" and int(doc.get("attempt") or 0) == 3:
            reopened.set()
        if purchase and _task() == "late":
            landed["late"] += 1
            if landed["late"] == 1:  # the delivery's acquisition: in the store, its answer held back
                acquired.set()
                await answer.wait()
        return stored

    monkeypatch.setattr(store, "upsert", interleave)
    late = asyncio.create_task(rail.provider.deliver_owed_report(BUSINESS_REF), name="late")
    await asyncio.wait_for(acquired.wait(), 5)
    attempt3 = asyncio.create_task(rail.provider.execute(_purchase(hold="cnf-3")), name="attempt3")
    await asyncio.wait_for(reopened.wait(), 5)
    answer.set()
    given_back = await asyncio.wait_for(late, 5)
    assert (given_back["delivered"], given_back["reason"], given_back["attempt"]) == (False, "report_in_progress", 1)
    assert landed["late"] == 1, "nothing but the acquisition may land from the late delivery"
    go.set()
    outcome = await asyncio.wait_for(attempt3, 5)
    assert (outcome.status, outcome.exposure, outcome.new_attempt) == ("authorized", "HELD", True)
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["attempt"]) == ("authorized", 3)
    carried = record["earlierReports"][0]
    assert (carried["attempt"], carried["report"]) == (1, "reporting")
    # Only attempt 1's own report step, refused unexecuted (the 401); the late delivery's never landed.
    assert [s["state"] for s in carried.get("steps") or [] if s.get("op") == "report"] == ["not_executed"]
    delivered = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert (delivered["delivered"], delivered["attempt"]) == (True, 1)
    sent = [c["params"]["arguments"]["confirmationData"][0]["transactionReferenceId"]
            for c in rail.mcp.calls("confirmations")[before:]]
    assert (sent.count(BUSINESS_REF + "-a1"), sent.count(BUSINESS_REF + "-a3")) == (1, 1)
    assert (await rail.provider.deliver_owed_report(BUSINESS_REF))["delivered"] is False


@pytest.mark.parametrize("landed", [False, True], ids=["write-never-landed", "write-landed-answer-lost"])
async def test_a_report_whose_step_was_not_recorded_is_proved_unsent_and_stays_deliverable(rail, monkeypatch, landed):
    """The review's P2: a failed step write left an unsent ``dispatching`` step in memory, and a
    later write published it, so the report was refused as possibly sent although no report
    call was ever made. A failed write now publishes nothing; a step write that landed but
    whose answer was lost is closed, by the actor's own client reference, as never sent."""
    payer = rail.bind()
    await rail.instruct(payer)
    real = store.upsert
    injected = {"n": 0}

    async def fails_on_report_step(container, doc, **kwargs):
        if not injected["n"] and container == "payments" and any(s.get("op") == "report" for s in doc.get("steps") or []):
            injected["n"] += 1
            if landed:
                await real(container, doc, **kwargs)
            raise RuntimeError("offline: the report-step write " + ("landed; its answer was lost" if landed else
                                                                    "never reached the store"))
        return await real(container, doc, **kwargs)

    monkeypatch.setattr(store, "upsert", fails_on_report_step)
    outcome = await rail.provider.execute(_purchase())
    assert (outcome.status, outcome.references["report"], injected["n"]) == ("authorized", "not_reported", 1)
    assert rail.mcp.calls("confirmations") == []
    record = await ledger.read(BUSINESS_REF, USER)
    assert record["report"] == "not_reported"
    steps = [(s["state"], s.get("proof")) for s in record["steps"] if s["op"] == "report"]
    assert steps == ([("not_executed", "never_sent")] if landed else [])
    delivered = await rail.provider.deliver_owed_report(BUSINESS_REF)
    assert delivered["delivered"] is True and len(rail.mcp.calls("confirmations")) == 1


@pytest.mark.parametrize("fails", ["first_read_of_existing_record", "create", "read_back_of_new_record"])
async def test_a_purchase_record_that_cannot_be_claimed_or_read_is_unknown_and_nothing_is_sent(rail, monkeypatch, fails):
    """The review's last P2: a failure at the claim's first read escaped as an exception. It
    now answers unknown, possibly held — no new dispatch, and nothing about any record that
    could not be read, so nothing of another owner's is described."""
    payer = rail.bind()
    await rail.instruct(payer)
    hold = "cnf-1"
    if fails == "first_read_of_existing_record":
        rail.processor.mode = "timeout"
        await rail.provider.execute(_purchase())
        hold = "cnf-2"
        await rail.instruct(payer, hold=hold)
    if fails == "create":
        _fail_when(monkeypatch, store, "create", lambda container, doc: container == "payments"
                   and doc.get("kind") == "purchase")
    else:
        _fail_when(monkeypatch, store, "read", lambda container, item_id, *_, **__: container == "payments"
                   and str(item_id).startswith("pay-"))
    before = rail.sent()
    outcome = await rail.provider.execute(_purchase(hold=hold))
    assert (outcome.status, outcome.exposure, outcome.code, outcome.new_attempt, outcome.committed) == (
        "unknown", "POSSIBLE", "payment_record_unavailable", False, False)
    assert set(outcome.references) == {"ledger", "newAttempt"}
    assert rail.sent() == before


async def test_a_writer_holds_the_version_its_write_produced_never_a_later_one(payer, monkeypatch):
    """The root of the review's report races: the answer to a write was replaced by reading
    the record again, which can return a later version another actor wrote — and the first
    writer then went on with authority it no longer held."""
    claim = await _claim(payer)
    real = store.upsert
    foreign: dict = {}

    async def another_writes_right_after(container, doc, **kwargs):
        stored = await real(container, doc, **kwargs)
        if container == "payments" and doc.get("note") == "mine" and not foreign:
            later = {k: v for k, v in stored.items() if not k.startswith("_")}
            foreign["doc"] = await real(container, {**later, "note": "theirs", "writeId": "another-actor"})
        return stored

    monkeypatch.setattr(store, "upsert", another_writes_right_after)
    mine = await ledger.transition(claim.doc, note="mine")
    assert mine["note"] == "mine" and mine["_etag"] != foreign["doc"]["_etag"]
    with pytest.raises(store.PreconditionFailed):
        await ledger.transition(mine, note="mine again")
    assert (await ledger.read(BUSINESS_REF, USER))["note"] == "theirs"


# --------------------------------------------------------------------------------
# Writing the paid order and releasing its authorization exclude each other
# --------------------------------------------------------------------------------

async def _authorized(rail) -> principal.PaymentPrincipal:
    payer = rail.bind()
    await rail.instruct(payer)
    purchase = provider.Purchase(domain=DOMAIN, business_ref=BUSINESS_REF, hold_id="cnf-1", amount="120.00",
                                 currency="USD", description="1 item(s)",
                                 recovery={"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1"})
    assert (await rail.provider.execute(purchase)).status == "authorized"
    return payer


def _count_credentials(rail, monkeypatch) -> list[int]:
    """Every read of the processor's credentials from here on, appended to the list returned."""
    reads: list[int] = []
    real = rail.provider._processor_credentials

    async def counted():
        reads.append(1)
        return await real()

    monkeypatch.setattr(rail.provider, "_processor_credentials", counted)
    return reads


@pytest.mark.parametrize(("ending", "reason"), [
    (None, "order_being_recorded"), ("uncertain", "order_being_recorded"), ("recorded", "order_recorded"),
], ids=["claimed", "uncertain", "recorded"])
async def test_an_authorization_whose_order_may_be_written_is_never_reversed(rail, ending, reason):
    await _authorized(rail)
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    assert claim["state"] == "claimed"
    if ending:
        assert (await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome=ending))["state"] == ending
    before = len(rail.processor.requests)
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": reason}
    assert len(rail.processor.requests) == before
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "authorized"


@pytest.mark.parametrize("proof", [None, {"kind": "fenced_key", "id": BUSINESS_REF}, {"kind": ""}],
                         ids=["none", "unproduced-kind", "empty-kind"])
async def test_an_absent_without_a_proof_this_build_produces_gives_nothing_back(rail, monkeypatch, proof):
    """The 05:07Z review: a claim given back on an ``absent`` asserted by hand — no mechanism
    produced it — let the reversal go ahead, although the writer that asserted it may still be
    inserting. This build produces no release proof, so ``absent`` is recorded as ``uncertain``
    — with or without a ``proof`` naming a kind nothing here produces — and the money stays held."""
    await _authorized(rail)
    credentials = _count_credentials(rail, monkeypatch)
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    ended = await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="absent", proof=proof)
    assert ended == {"state": "uncertain", "reason": "release_unproven"}
    held = (await ledger.read(BUSINESS_REF, USER))["finalization"]
    assert (held["state"], held["absentKept"], "releaseProof" in held) == ("uncertain", "release_unproven", False)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "authorized"


async def test_a_claim_an_earlier_build_gave_back_without_proof_is_not_relied_on(rail, monkeypatch):
    """A release written without a proof — by a build from before proofs were required — says
    only what its writer saw. The reversal refuses it before reading credentials or sending."""
    await _authorized(rail)
    credentials = _count_credentials(rail, monkeypatch)
    record = await ledger.read(BUSINESS_REF, USER)
    released = {"state": "released", "attempt": 1, "token": "an-earlier-writer", "by": "checkout"}
    await store.upsert("payments", {**{k: v for k, v in record.items() if not k.startswith("_")},
                                    "finalization": released})
    before = await ledger.read(BUSINESS_REF, USER)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "release_unproven"}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]


@pytest.mark.parametrize("state", ["", "abandoned", None])
async def test_a_claim_in_a_state_this_build_does_not_know_keeps_the_money_held(rail, monkeypatch, state):
    """A claim for this attempt that is neither held, written, uncertain nor given back with a
    proof — written by some other build, or damaged — is taken as one that may still be writing."""
    await _authorized(rail)
    credentials = _count_credentials(rail, monkeypatch)
    record = await ledger.read(BUSINESS_REF, USER)
    claim = {"attempt": 1, "token": "another-build", "by": "checkout"}
    if state is not None:
        claim["state"] = state
    await store.upsert("payments", {**{k: v for k, v in record.items() if not k.startswith("_")},
                                    "finalization": claim})
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and credentials == []


async def _plant_fence(*, attempt: int = 1, token: str, owner: str = USER, ttl: int = fence.NEVER_EXPIRES,
                       **changes) -> dict:
    """A fence at the purchase's key, created insert-if-absent the way the producer would. Nothing
    in this build creates one; ``changes`` alter its provenance for the cases that must fail."""
    container = provider.BUSINESS_RECORDS[DOMAIN]
    doc = fence.fence_document(container=container, purchase=BUSINESS_REF, owner=owner, attempt=attempt,
                               token=token, created_at=time.time())
    doc["ttl"] = ttl
    doc[fence.FENCE].update(changes)
    assert await store.create(container, doc)
    return await store.read(container, BUSINESS_REF, owner)


async def _fenced_release(rail, monkeypatch) -> dict:
    """This attempt's claim, given back on a fence created under its token, with the release gate
    opened for this test only. Returns the proof kept with the release."""
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
    proof = fence.release_proof(await _plant_fence(token=claim["token"]))
    ended = await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="absent", proof=proof)
    assert ended == {"state": "released"}
    return proof


async def test_a_release_proof_is_kept_checked_again_and_never_lifts_the_legacy_refusal(rail, monkeypatch):
    """The verifying half of a release, exercised on a fence created the way the producer would,
    with the gate opened for this test only: nothing in this build creates a fence or opens it,
    and nothing here is released. A release keeps its proof; the reversal checks it again —
    against the fence read back now, not the record's word — and a release proven that way does
    not lift the refusal for a purchase from before writers claimed.

    It used to use a kind registered for the test. Since the 06:08Z review a kind is never enough
    on its own, so the proof here is a real fence's (``fence.release_proof``)."""
    await _authorized(rail)
    proof = await _fenced_release(rail, monkeypatch)
    held = (await ledger.read(BUSINESS_REF, USER))["finalization"]
    assert (held["state"], held["releaseProof"]) == ("released", proof)
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset())
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "release_unproven"}
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    record = await ledger.read(BUSINESS_REF, USER)
    await store.upsert("payments", {k: v for k, v in record.items()
                                    if not k.startswith("_") and k != ledger.WRITER_FENCE})
    # Past the proof — the fence is there as it says — and refused by the legacy guard.
    assert await rail.provider.reverse(BUSINESS_REF) == {
        "reversed": False, "reason": "legacy_writer_unfenced", "unfenced": "current_attempt"}
    assert rail.sent() == sent and credentials == []


@pytest.mark.parametrize("case", [
    "kind alone", "no fence", "another token", "another attempt", "another owner", "another container",
    "another version", "a fence that may expire", "a fence that cannot be read", "a malformed fence",
])
async def test_a_release_proof_whose_fence_is_not_there_as_it_says_gives_nothing_back(rail, monkeypatch, case):
    """The 06:08Z review: a proof accepted by its kind alone is an assertion, not a proof. With the
    gate opened for this test only, a claim is given back only on the very fence its proof names —
    this container, key and owner, this attempt and this claim's token, at that version, never
    expiring, and readable now. Each case here falls short, and nothing is given back. A fence that
    cannot be read decides nothing either way: the claim is left as it was, still its holder's, for a
    later call to read the fence again (round 13; it was ended uncertain before)."""
    await _authorized(rail)
    monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND, "stand-in"}))
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
    token = claim["token"]
    container = provider.BUSINESS_RECORDS[DOMAIN]
    proof: dict | None = None
    if case == "kind alone":
        proof = {**fence.release_proof(await _plant_fence(token=token)), "kind": "stand-in"}
    elif case == "no fence":
        proof = {"kind": fence.PROOF_KIND, "container": container, "id": BUSINESS_REF, "owner": USER,
                 "attempt": 1, "token": token, "etag": '"000000000001"'}
    elif case == "another token":
        proof = fence.release_proof(await _plant_fence(token="another-claim"))
    elif case == "another attempt":
        proof = fence.release_proof(await _plant_fence(token=token, attempt=2))
    elif case == "another owner":
        proof = fence.release_proof(await _plant_fence(token=token, owner="user-2"))
    elif case == "another container":
        proof = {**fence.release_proof(await _plant_fence(token=token)),
                 "container": "bookings" if container == "orders" else "orders"}
    elif case == "another version":
        proof = {**fence.release_proof(await _plant_fence(token=token)), "etag": '"ffffffffffff"'}
    elif case == "a fence that may expire":
        proof = fence.release_proof(await _plant_fence(token=token, ttl=3600))
    elif case == "a fence that cannot be read":
        proof = fence.release_proof(await _plant_fence(token=token))
        real_read = store.read

        async def unreadable(name, item_id, user_id=None):
            if name == container:
                raise RuntimeError("offline injected store outage")
            return await real_read(name, item_id, user_id)

        monkeypatch.setattr(store, "read", unreadable)
    else:
        row = await _plant_fence(token=token)
        await store.upsert(container, {**{k: v for k, v in row.items() if not k.startswith("_")},
                                       fence.FENCE: {"container": container, "purchase": BUSINESS_REF}})
        malformed = await store.read(container, BUSINESS_REF, USER)
        proof = {"kind": fence.PROOF_KIND, "container": container, "id": BUSINESS_REF, "owner": USER,
                 "attempt": 1, "token": token, "etag": malformed["_etag"]}
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    ended = await rail.provider.finish_finalization(BUSINESS_REF, token, outcome="absent", proof=proof)
    held = (await ledger.read(BUSINESS_REF, USER))["finalization"]
    if case == "a fence that cannot be read":
        assert ended == {"state": "unchanged", "reason": "fence_unreadable"}
        assert (held["state"], held["token"], "absentKept" in held, "releaseProof" in held) == (
            "inserting", token, False, False)
    else:
        assert ended == {"state": "uncertain", "reason": "release_unproven"}
        assert (held["state"], held["absentKept"], "releaseProof" in held) == ("uncertain", "release_unproven", False)
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "authorized"


@pytest.mark.parametrize("change", ["deleted", "rewritten", "replaced by another claim's fence", "unreadable"])
async def test_a_release_is_relied_on_only_while_its_fence_stands_as_it_was(rail, monkeypatch, change):
    """A proof is checked again by the reversal, against the fence read back then: one that has
    gone, changed version, been replaced or cannot be read no longer shows the key is closed, and
    the money stays held with nothing read or sent."""
    await _authorized(rail)
    await _fenced_release(rail, monkeypatch)
    container = provider.BUSINESS_RECORDS[DOMAIN]
    row = await store.read(container, BUSINESS_REF, USER)
    if change == "deleted":
        assert await store.delete(container, BUSINESS_REF, USER)
    elif change == "rewritten":
        await store.upsert(container, {k: v for k, v in row.items() if not k.startswith("_")})
    elif change == "replaced by another claim's fence":
        await store.delete(container, BUSINESS_REF, USER)
        await _plant_fence(token="another-claim")
    else:
        real_read = store.read

        async def unreadable(name, item_id, user_id=None):
            if name == container:
                raise RuntimeError("offline injected store outage")
            return await real_read(name, item_id, user_id)

        monkeypatch.setattr(store, "read", unreadable)
    before = await ledger.read(BUSINESS_REF, USER)
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "release_unproven"}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]


async def test_a_fence_gone_between_the_proofs_read_and_the_reversals_own_read_keeps_the_money_held(
    rail, monkeypatch,
):
    """The reversal reads the key twice: to verify the release's proof, then as the business record.
    A fence deleted in between — by nothing in this build, but a store deletes what it is told to —
    leaves the key empty, which is not the closed key the release relied on. The gate is opened for
    this test only, and the record is stamped, so without that second check the money would be
    released here; it stays held, with nothing read or sent."""
    await _authorized(rail)
    await _fenced_release(rail, monkeypatch)
    container = provider.BUSINESS_RECORDS[DOMAIN]
    real_read = store.read
    reads: list[int] = []

    async def deleted_after_the_first_read(name, item_id, user_id=None):
        row = await real_read(name, item_id, user_id)
        if name == container and item_id == BUSINESS_REF:
            reads.append(1)
            if len(reads) == 1:
                await store.delete(container, BUSINESS_REF, USER)
        return row

    monkeypatch.setattr(store, "read", deleted_after_the_first_read)
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "release_unproven"}
    assert len(reads) == 2 and rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "authorized"


async def test_a_fence_the_purchase_did_not_release_on_keeps_the_money_held(rail, monkeypatch):
    """A fence at the key is no order on file — the reversal does not answer ``order_recorded`` —
    but it is relied on only by the release whose verified proof names it. Here no claim for this
    attempt was released on it (it fences another claim), so the money stays held, before
    credentials are read or anything is sent. A record that replaced a fence is an order on file."""
    await _authorized(rail)
    await _plant_fence(token="an-earlier-release")
    credentials = _count_credentials(rail, monkeypatch)
    before = await ledger.read(BUSINESS_REF, USER)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "business_record_fenced"}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    container = provider.BUSINESS_RECORDS[DOMAIN]
    await store.delete(container, BUSINESS_REF, USER)
    await store.create(container, {"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1",
                                   fence.LINEAGE: [{"attempt": 1, "token": "an-earlier-release"}]})
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_recorded"}
    assert rail.sent() == sent and credentials == []


def test_a_fence_is_typed_names_what_it_fences_and_never_expires():
    """The typed discriminator and its provenance. A fence carries nothing an order or booking
    reader keys on — no reference, confirmation or top-level timestamp — and ``ttl`` -1, which
    Cosmos DB never expires whatever the container's default. Anything that says it is a fence,
    complete or not, is never a purchase and holds its key; a record carrying fence lineage is a
    purchase, and holds its key too. A fence that was never stored gives no proof."""
    doc = fence.fence_document(container="orders", purchase=BUSINESS_REF, owner=USER, attempt=2, token="tok",
                               created_at=1.0)
    assert doc[fence.RECORD_TYPE] == fence.FENCE_TYPE and doc["ttl"] == fence.NEVER_EXPIRES == -1
    assert {"id", "userId"} <= set(doc) and not set(doc) & {
        "orderReference", "bookingReference", "confirmationId", "placedAt", "createdAt", "status", "payment"}
    assert fence.provenance(doc) == {"container": "orders", "purchase": BUSINESS_REF, "owner": USER,
                                     "attempt": 2, "token": "tok"}
    assert fence.is_fence(doc) and fence.protects_key(doc) and fence.purchases([doc]) == []
    assert fence.release_proof(doc) is None, "no version: a fence that was never stored proves nothing"
    stored = {**doc, "_etag": '"000000000007"'}
    assert fence.release_proof(stored) == {"kind": fence.PROOF_KIND, "container": "orders", "id": BUSINESS_REF,
                                           "owner": USER, "attempt": 2, "token": "tok", "etag": '"000000000007"'}
    malformed = [
        {**doc, fence.FENCE: {**doc[fence.FENCE], "token": ""}},
        {**doc, fence.FENCE: {**doc[fence.FENCE], "attempt": 0}},
        {**doc, fence.FENCE: {**doc[fence.FENCE], "owner": "user-2"}},
        {**doc, fence.RECORD_TYPE: "purchase-fence/2"},
        {"id": BUSINESS_REF, "userId": USER, fence.FENCE: "?"},
    ]
    for row in malformed:
        assert fence.is_fence(row) and fence.protects_key(row) and fence.purchases([row]) == []
        assert fence.provenance(row) is None and fence.release_proof({**row, "_etag": '"1"'}) is None
    order = {"id": BUSINESS_REF, "userId": USER, "orderReference": "ORD-1", fence.LINEAGE: [{"attempt": 1}]}
    plain = {"id": BUSINESS_REF, "userId": USER, "orderReference": "ORD-2"}
    assert fence.purchases([order, doc, plain, None]) == [order, plain]
    assert fence.protects_key(order) and not fence.is_fence(order) and not fence.protects_key(plain)


@pytest.mark.parametrize("step_state", ["dispatching", "unknown", "declined", "reversed"])
async def test_no_order_is_claimed_once_a_reversal_has_begun(rail, step_state):
    await _authorized(rail)
    doc = await ledger.read(BUSINESS_REF, USER)
    doc["steps"].append({"op": "reverse", "state": step_state, "clientReference": ATTEMPT_REF})
    await store.upsert("payments", {k: v for k, v in doc.items() if not k.startswith("_")})
    refused = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1)
    assert (refused["state"], refused["reason"]) == ("refused", "reversal_unresolved")
    found = await rail.provider.committed_purchase(BUSINESS_REF)
    assert (found["state"], found["exposure"], found["reason"], found["recoverable"]) == (
        "unknown", "POSSIBLE", "reversal_unresolved", False)


async def test_a_reversal_landing_between_the_claims_read_and_write_wins_and_no_order_is_claimed(rail, monkeypatch):
    await _authorized(rail)
    real = ledger.transition
    reversal: dict = {}

    async def reverse_first(doc, **changes):
        if "finalization" in changes and not reversal:
            reversal["answer"] = await rail.provider.reverse(BUSINESS_REF)
        return await real(doc, **changes)

    monkeypatch.setattr(ledger, "transition", reverse_first)
    refused = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1)
    assert reversal["answer"]["reversed"] is True
    assert (refused["state"], refused["reason"], refused["ledgerState"]) == ("refused", "not_authorized", "reversed")


async def test_a_claim_landing_between_the_reversals_read_and_write_wins_and_nothing_is_reversed(rail, monkeypatch):
    await _authorized(rail)
    real = ledger.begin_step
    claimed: dict = {}

    async def claim_first(claim, op, **kwargs):
        if op == "reverse" and not claimed:
            claimed["answer"] = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1)
        return await real(claim, op, **kwargs)

    monkeypatch.setattr(ledger, "begin_step", claim_first)
    before = len(rail.processor.requests)
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "reversal_in_progress"}
    assert claimed["answer"]["state"] == "claimed" and len(rail.processor.requests) == before


async def test_a_writer_that_was_taken_over_never_gives_the_claim_back(rail):
    await _authorized(rail)
    first = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    second = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
    assert first["token"] != second["token"]
    assert (await rail.provider.finish_finalization(BUSINESS_REF, first["token"], outcome="absent"))["state"] == "superseded"
    assert (await rail.provider.reverse(BUSINESS_REF))["reason"] == "order_being_recorded"
    held = (await ledger.read(BUSINESS_REF, USER))["finalization"]
    assert (held["state"], held["token"], held["tookOver"]["token"]) == ("inserting", second["token"], first["token"])


async def test_a_claim_is_bound_to_the_attempt_that_paid(rail):
    await _authorized(rail)
    refused = await rail.provider.claim_finalization(BUSINESS_REF, attempt=2)
    assert (refused["state"], refused["reason"]) == ("refused", "attempt_changed")


@pytest.mark.parametrize("gate", ["closed", "opened"])
async def test_a_writer_that_took_a_claim_over_never_gives_it_back_on_what_it_found(rail, monkeypatch, gate):
    """The code review's interleaving: a recovery took over the claim of a writer that was
    still inserting, found no order and gave the claim back; the reversal then went ahead,
    and the first writer's insert landed after it — an order, and its authorization
    released. The writer taken over may still be inserting, so a claim taken over is never
    given back on what its new holder found: only on a proof whose fence stops the writer it
    took over as well (test_fence_producer.py). Gate closed, as in production, or opened for
    this test: its bare ``absent`` is recorded as ``uncertain`` and the reversal stays refused."""
    if gate == "opened":
        monkeypatch.setattr(provider, "RELEASE_PROOFS", frozenset({fence.PROOF_KIND}))
    await _authorized(rail)
    first = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    second = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="recovery")
    absent = await rail.provider.finish_finalization(BUSINESS_REF, second["token"], outcome="absent", attempt=1)
    assert absent == {"state": "uncertain", "reason": "release_unproven"}
    before = len(rail.processor.requests)
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_being_recorded"}
    landed = await rail.provider.finish_finalization(BUSINESS_REF, first["token"], outcome="recorded", attempt=1)
    assert landed["state"] == "recorded"
    assert await rail.provider.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_recorded"}
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["finalization"]["state"]) == ("authorized", "recorded")
    assert len(rail.processor.requests) == before


async def test_an_order_recorded_late_is_never_written_onto_another_attempt(rail):
    """Recording an order is bound to the attempt its claim was for. In the review's
    interleaving a late ``recorded`` took the reopened attempt's number, refusing that
    attempt's reversal; written while an attempt is under way, it would also fail that
    attempt's next write. Neither record is written.

    This build never gives a claim back, so a record cannot reach another attempt while a claim
    on it is held, and the record is moved on here directly — as a proven release and a reversal
    would move it once such a proof exists — to check the binding itself. Nothing is reversed."""
    await _authorized(rail)
    stale = await rail.provider.claim_finalization(BUSINESS_REF, attempt=1, by="checkout")
    record = await ledger.read(BUSINESS_REF, USER)
    moved = {k: v for k, v in record.items() if not k.startswith("_") and k != "finalization"}
    await store.upsert("payments", {**moved, "attempt": 2})
    late = await rail.provider.finish_finalization(BUSINESS_REF, stale["token"], outcome="recorded", attempt=1)
    assert late == {"state": "attempt_changed", "attempt": 2}
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["attempt"], record.get("finalization")) == (2, None)
    in_flight = await store.upsert("payments", {**{k: v for k, v in record.items() if not k.startswith("_")},
                                                "state": ledger.DISPATCHING})
    during = await rail.provider.finish_finalization(BUSINESS_REF, stale["token"], outcome="recorded", attempt=2)
    assert during == {"state": "attempt_changed", "attempt": 2}
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == in_flight["_etag"]


# --------------------------------------------------------------------------------
# A purchase from before writers claimed is never released: its writer may still land
# --------------------------------------------------------------------------------

def _without_stamp(record: dict, *, also: tuple = ()) -> dict:
    """``record`` as a build from before the claim-first protocol wrote it: no stamp on its
    attempt (and none of ``also``)."""
    return {k: v for k, v in record.items()
            if not k.startswith("_") and k != ledger.WRITER_FENCE and k not in also}


async def test_each_attempt_is_stamped_by_the_write_that_creates_it_and_by_nothing_else(rail):
    """The stamp is the record's own provenance for its attempt: written with the attempt,
    before anything is sent, naming that attempt and its claim. A finalization claim, its end,
    a reversal and a reopen leave earlier stamps as they were and add none of their own."""
    payer = await _authorized(rail)
    first = await ledger.read(BUSINESS_REF, USER)
    assert first[ledger.WRITER_FENCE] == {"protocol": ledger.WRITER_PROTOCOL, "attempt": 1,
                                          "claimId": first["claimId"]}
    assert ledger.unfenced_writers(first) == ""
    assert (await rail.provider.reverse(BUSINESS_REF))["reversed"] is True
    await rail.instruct(payer, hold="cnf-2")
    assert (await rail.provider.execute(_purchase(hold="cnf-2"))).status == "authorized"
    claim = await rail.provider.claim_finalization(BUSINESS_REF, attempt=2, by="checkout")
    await rail.provider.finish_finalization(BUSINESS_REF, claim["token"], outcome="uncertain")
    second = await ledger.read(BUSINESS_REF, USER)
    assert second["claimId"] != first["claimId"]
    assert second[ledger.WRITER_FENCE] == {"protocol": ledger.WRITER_PROTOCOL, "attempt": 2,
                                           "claimId": second["claimId"]}
    assert second["history"][0][ledger.WRITER_FENCE] == first[ledger.WRITER_FENCE]
    assert ledger.unfenced_writers(second) == ""


@pytest.mark.parametrize("since", ["nothing", "a month", "a restart"])
async def test_a_legacy_writer_landing_after_an_absent_read_finds_the_money_still_held(rail, monkeypatch, since):
    """The 05:07Z review: a purchase from before writers took claims — no stamp, no claim — was
    released once a read found its order or booking absent. That build's writer never claims, so
    the ledger's conditional step cannot exclude it, and its insert can land after the read. Here
    it does: the reversal is refused before the processor's credentials are read or anything is
    written or sent, and the record is exactly as it was. Not after a month either, nor after a
    restart — neither of which can show the old writer is gone, nor writes the stamp. A claim
    taken on the old attempt and given back is the test after this one: since the 06:08Z review it
    is given back only on a fence, which also stops the old writer outright."""
    await _authorized(rail)
    record = await ledger.read(BUSINESS_REF, USER)
    await store.upsert("payments", _without_stamp(record))
    rails = [rail]
    if since == "a month":
        rail.offset = 30 * 86400.0
    elif since == "a restart":
        rails.append(Rail(rail.keys))
        rail.bind()
    reversing = rails[-1].provider
    before = await ledger.read(BUSINESS_REF, USER)
    assert ledger.WRITER_FENCE not in before
    credentials = []
    real_credentials = reversing._processor_credentials

    async def counted():
        credentials.append(1)
        return await real_credentials()

    monkeypatch.setattr(reversing, "_processor_credentials", counted)
    container = provider.BUSINESS_RECORDS[DOMAIN]
    real_read = store.read
    landed: dict = {}

    async def old_writer_lands_after_the_read(name, item_id, user_id=None):
        row = await real_read(name, item_id, user_id)
        if name == container and item_id == BUSINESS_REF and not landed:
            # The legacy writer's insert, which takes no claim, lands just after the read.
            landed["created"] = await store.create(container, {"id": BUSINESS_REF, "userId": USER,
                                                               "confirmationId": "cnf-1"})
        return row

    monkeypatch.setattr(store, "read", old_writer_lands_after_the_read)
    sent = [r.sent() for r in rails]
    refused = await reversing.reverse(BUSINESS_REF)
    assert refused == {"reversed": False, "reason": "legacy_writer_unfenced", "unfenced": "current_attempt"}
    assert landed == {"created": True}, "the old writer's insert landed after the read found nothing"
    assert [r.sent() for r in rails] == sent and credentials == []
    after = await ledger.read(BUSINESS_REF, USER)
    assert after["_etag"] == before["_etag"], "nothing was written"
    assert (after["state"], after["exposure"]) == ("authorized", "HELD")
    assert not [s for s in after["steps"] if s.get("op") == "reverse"]
    # The order the held payment paid for is on file now, and the money is still held for it.
    assert await reversing.reverse(BUSINESS_REF) == {"reversed": False, "reason": "order_recorded"}
    assert [r.sent() for r in rails] == sent and credentials == []


async def test_a_claim_given_back_on_a_fence_meets_the_legacy_refusal_and_the_old_writer_cannot_land(
    rail, monkeypatch,
):
    """The case the test above used to carry with a kind registered for it: a claim taken on a
    legacy attempt and given back — now on a real fence, the gate opened for this test only. The
    fence stops the old writer's insert outright; the legacy refusal still stands, with nothing
    read or sent and the record as it was."""
    await _authorized(rail)
    await store.upsert("payments", _without_stamp(await ledger.read(BUSINESS_REF, USER)))
    await _fenced_release(rail, monkeypatch)
    before = await ledger.read(BUSINESS_REF, USER)
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    container = provider.BUSINESS_RECORDS[DOMAIN]
    assert await store.create(container, {"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1"}) is False
    assert await rail.provider.reverse(BUSINESS_REF) == {
        "reversed": False, "reason": "legacy_writer_unfenced", "unfenced": "current_attempt"}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["_etag"] == before["_etag"]
    assert fence.is_fence(await store.read(container, BUSINESS_REF, USER))


@pytest.mark.parametrize(("change", "unfenced"), [
    ("earlier attempt from before the protocol", "earlier_attempt"),
    ("earlier attempt missing from the history", "history_incomplete"),
    ("stamp naming another attempt", "current_attempt"),
    ("stamp naming another claim", "current_attempt"),
    ("stamp naming no attempt", "current_attempt"),
    ("stamp of an unknown protocol", "current_attempt"),
    ("stamp naming a fractional attempt", "current_attempt"),
    ("record naming a fractional attempt", "current_attempt"),
    ("earlier attempt naming a fractional attempt", "history_incomplete"),
])
async def test_every_attempt_must_carry_its_own_stamp_before_a_reversal(rail, monkeypatch, change, unfenced):
    """The order or booking id is the purchase's own, the same for every attempt, so a writer
    from an earlier attempt could land it too. A later attempt's stamp does not vouch for an
    earlier one, and a stamp vouches only for the attempt and the claim that wrote it. Each
    attempt is read exactly (the 11:21Z review): a stamp, a record or an earlier attempt naming
    2.5 or 1.5 names no attempt, and is never rounded into the one it is compared with."""
    payer = await _authorized(rail)
    assert (await rail.provider.reverse(BUSINESS_REF))["reversed"] is True
    await rail.instruct(payer, hold="cnf-2")
    assert (await rail.provider.execute(_purchase(hold="cnf-2"))).status == "authorized"
    record = {k: v for k, v in (await ledger.read(BUSINESS_REF, USER)).items() if not k.startswith("_")}
    if change == "earlier attempt from before the protocol":
        record["history"] = [_without_stamp(record["history"][0])]
    elif change == "earlier attempt missing from the history":
        record["history"] = []
    elif change == "stamp naming another attempt":
        record[ledger.WRITER_FENCE] = {**record[ledger.WRITER_FENCE], "attempt": 1}
    elif change == "stamp naming another claim":
        record[ledger.WRITER_FENCE] = {**record[ledger.WRITER_FENCE], "claimId": "a-claim-made-later"}
    elif change == "stamp naming no attempt":
        # A record whose attempt is no number, with a stamp that names none: the two agree only
        # in naming nothing, and an empty history would match an attempt count of nothing.
        record.update({"attempt": "second", "history": [], ledger.WRITER_FENCE: {
            k: v for k, v in record[ledger.WRITER_FENCE].items() if k != "attempt"}})
    elif change == "stamp naming a fractional attempt":
        record[ledger.WRITER_FENCE] = {**record[ledger.WRITER_FENCE], "attempt": 2.5}
    elif change == "record naming a fractional attempt":
        record["attempt"] = 2.5
    elif change == "earlier attempt naming a fractional attempt":
        record["history"] = [{**record["history"][0], "attempt": 1.5}]
    else:
        record[ledger.WRITER_FENCE] = {**record[ledger.WRITER_FENCE], "protocol": "claim-before-insert/0"}
    await store.upsert("payments", record)
    credentials = _count_credentials(rail, monkeypatch)
    sent = rail.sent()
    assert await rail.provider.reverse(BUSINESS_REF) == {
        "reversed": False, "reason": "legacy_writer_unfenced", "unfenced": unfenced}
    assert rail.sent() == sent and credentials == []
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "authorized"


# --------------------------------------------------------------------------------
# Reconciliation settles only on consistent, authoritative success
# --------------------------------------------------------------------------------

@pytest.mark.parametrize(("change", "mismatch"), [
    ({"status": "DECLINED"}, "status_not_successful"),
    ({"status": "AUTHORIZED_PENDING_REVIEW"}, "status_not_successful"),
    ({"applicationInformation": {"applications": [
        {"name": "ics_auth", "rCode": "0", "reasonCode": "100", "rFlag": "DDECLINE"}]}}, "authorization_result_inconsistent"),
    ({"applicationInformation": {"applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "481"}]}}, "authorization_result_inconsistent"),
    ({"applicationInformation": {"applications": [
        {"name": "ics_auth", "rCode": "1", "rFlag": "DREVIEW"}]}}, "authorization_result_inconsistent"),
    ({"applicationInformation": {"reasonCode": "481", "applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK"}]}}, "authorization_result_inconsistent"),
    ({"applicationInformation": {"applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100"},
        {"name": "ics_auth", "rCode": "0", "reasonCode": "481"}]}}, "authorization_result_inconsistent"),
    ({"applicationInformation": {"applications": [{"name": "ics_auth", "rFlag": "SOK"}]}}, "authorization_result_missing"),
    ({"applicationInformation": {"applications": [
        {"name": "ics_auth", "rCode": "-1", "reasonCode": "480"}]}}, "authorization_not_successful"),
    ({"applicationInformation": {"reasonCode": "100", "applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK", "status": "REVERSED"}]}},
     "reversed_voided_refunded_or_captured"),
    ({"applicationInformation": {"reasonCode": "100", "applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK", "status": "CAPTURED"}]}},
     "reversed_voided_refunded_or_captured"),
    ({"applicationInformation": {"status": "SETTLED", "reasonCode": "100", "applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK"}]}}, "reversed_voided_refunded_or_captured"),
    ({"applicationInformation": {"status": "DECLINED", "reasonCode": "100", "applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK"}]}}, "status_not_successful"),
    ({"applicationInformation": {"reasonCode": "100", "applications": [
        {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK"},
        {"name": "ics_decision", "status": "REJECT"}]}}, "status_not_successful"),
], ids=["status-declined", "status-review", "rcode0-dflag-reason100", "rcode1-reason481", "rcode1-dreview",
        "record-level-481", "two-auths-disagree", "no-result-code", "error", "auth-application-reversed",
        "auth-application-captured", "application-information-settled", "application-information-declined",
        "other-application-rejected"])
def test_an_authorization_succeeds_only_when_every_result_field_agrees(change, mismatch):
    """The review's counterexamples: one positive field (reason 100) settled a record whose
    status said DECLINED, or whose rCode said 0 and reply flag DDECLINE; and, in the next
    review, an authorization application whose codes said success while its own status said
    REVERSED or CAPTURED. Every status the record states is checked: its own, its application
    information's and each application's."""
    criteria = {"reference": ATTEMPT_REF, "merchant_id": "testmerchant", "amount": "120.00", "currency": "USD"}
    assert processor.authorization_mismatches(_our_authorization(**change), **criteria) == [mismatch]
    assert processor.authorization_mismatches(_our_authorization(), **criteria) == []


@pytest.mark.parametrize("status", ["REVERSED", "CAPTURED"])
async def test_an_authorization_whose_application_says_it_was_undone_is_never_settled(rail, status):
    """The 20:56Z review's counterexample, end to end: success codes on the authorization
    application, and that application's own status saying REVERSED or CAPTURED. Synthetic
    records, not an observed processor payload."""
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "review"
    await rail.provider.execute(_purchase())
    record = _our_authorization(id="txn-1")
    record["applicationInformation"]["applications"][0]["status"] = status
    rail.processor.transactions["txn-1"] = record
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert looked["reconciled"] is False
    assert (await ledger.read(BUSINESS_REF, USER))["state"] == "unknown"
    assert processor.undoes_authorization(record) is True


async def test_records_of_one_transaction_that_disagree_leave_it_unresolved(rail):
    """The review's counterexample: the retrieved record said authorized and the search's own
    copy of the same transaction said REVERSED; the copy was dropped and AUTHORIZED settled."""
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "review"
    await rail.provider.execute(_purchase())
    rail.processor.transactions["txn-1"] = _our_authorization(id="txn-1")
    rail.processor.search_hits = [_our_authorization(id="txn-1", status="REVERSED")]
    looked = await rail.provider.reconcile(BUSINESS_REF)
    assert (looked["reconciled"], looked["reason"], looked["transactionId"]) == (False, "conflicting_records", "txn-1")
    assert looked["contradicting"] == [{"transactionId": "txn-1", "mismatches": ["reversed_voided_refunded_or_captured"]}]
    record = await ledger.read(BUSINESS_REF, USER)
    assert (record["state"], record["exposure"], record["reconciliation"][-1]["reason"]) == (
        "unknown", "HELD", "conflicting_records")
    # The search's own agreeing copy of the retrieved transaction is the same match, not a second one.
    rail.processor.search_hits = [_our_authorization(id="txn-1")]
    assert (await rail.provider.reconcile(BUSINESS_REF))["reconciled"] is True


async def test_the_simulated_rail_has_no_reports_to_deliver_and_no_purchase_to_recover(clean_store, monkeypatch):
    monkeypatch.delenv("AC_PAYMENT_PROVIDER", raising=False)
    provider.reset_provider()
    assert await provider.deliver_owed_report(BUSINESS_REF) == {"delivered": False, "reason": "payment_rail_not_visa"}
    assert await provider.committed_purchase(BUSINESS_REF) == {"state": "not_applicable"}
    # No money is taken, so no order needs coordinating with a reversal.
    claim = await provider.claim_finalization(BUSINESS_REF)
    assert claim == {"state": "not_applicable"}
    assert await provider.finish_finalization(BUSINESS_REF, claim, outcome="recorded") == {"state": "not_applicable"}


# --------------------------------------------------------------------------------
# What a recovery may write an order from
# --------------------------------------------------------------------------------

async def test_an_authorized_purchase_offers_exactly_the_record_its_claim_stored(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    prepared = {"id": BUSINESS_REF, "userId": USER, "confirmationId": "cnf-1", "lines": [{"sku": "s-1"}]}
    purchase = provider.Purchase(domain=DOMAIN, business_ref=BUSINESS_REF, hold_id="cnf-1", amount="120.00",
                                 currency="USD", description="1 item(s)", recovery=prepared)
    assert (await rail.provider.execute(purchase)).status == "authorized"
    before = rail.sent()
    found = await rail.provider.committed_purchase(BUSINESS_REF)
    assert found["state"] == "authorized" and found["recovery"] == prepared
    assert found["recovery"] is not prepared
    assert (found["payment"]["status"], found["payment"]["exposure"], found["payment"]["simulated"]) == (
        "authorized", "HELD", False)
    assert found["payment"]["references"]["processorTransactionId"] == "txn-1"
    assert rail.sent() == before
    rail.bind(user="someone-else")
    assert (await rail.provider.committed_purchase(BUSINESS_REF))["state"] == "not_found"


async def test_a_purchase_that_is_not_authorized_offers_nothing_to_write(rail):
    payer = rail.bind()
    await rail.instruct(payer)
    rail.processor.mode = "timeout"
    await rail.provider.execute(_purchase())
    unknown = await rail.provider.committed_purchase(BUSINESS_REF)
    assert (unknown["state"], unknown["ledgerState"], unknown["exposure"], unknown["recoverable"]) == (
        "unknown", "unknown", "POSSIBLE", False)
    assert (unknown["payment"]["status"], unknown["payment"]["exposure"]) == ("unknown", "POSSIBLE")
    assert "recovery" not in unknown
    rail.processor.mode = "decline"
    other = BUSINESS_REF + "-2"
    await rail.instruct(payer, hold="cnf-2")
    declined = provider.Purchase(domain=DOMAIN, business_ref=other, hold_id="cnf-2", amount="120.00",
                                 currency="USD", description="1 item(s)")
    assert (await rail.provider.execute(declined)).status == "declined"
    assert (await rail.provider.committed_purchase(other))["state"] == "not_committed"
    # Authorized without a stored record (an attempt from before recovery records): the money is
    # still described as held; only the order cannot be rebuilt from it.
    rail.processor.mode = "approve"
    third = BUSINESS_REF + "-3"
    await rail.instruct(payer, hold="cnf-3")
    plain = provider.Purchase(domain=DOMAIN, business_ref=third, hold_id="cnf-3", amount="120.00",
                              currency="USD", description="1 item(s)")
    assert (await rail.provider.execute(plain)).status == "authorized"
    legacy = await rail.provider.committed_purchase(third)
    assert (legacy["state"], legacy["exposure"], legacy["recoverable"], legacy["reason"]) == (
        "authorized", "HELD", False, "no_recovery_record")
    assert legacy["payment"]["references"]["processorTransactionId"] == "txn-1" and "recovery" not in legacy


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
    for name in ("credential_reader", "ceremony_verifier", "reversal_reporting"):
        assert owners[name] == ("engineering", "missing"), name
    # Built and tested offline, and not established against Visa: never "ok", never Visa's.
    assert owners["owed_report_delivery"] == ("engineering", "unverified")
    assert owners["tool_schemas_pinned"][0] == "engineering"


def test_an_unwritten_verifier_never_reads_as_visas_settings_missing(monkeypatch):
    # The verifier is ours; the ICC/VPP settings are Visa's and nothing here can observe them.
    # Whichever way our verifier stands, the Visa-owned item stays unverified, and only the
    # engineering item moves.
    for written in (False, True):
        monkeypatch.setattr(readiness, "ceremony_verifier_written", lambda written=written: written)
        owners = {p["name"]: (p["owner"], p["state"]) for p in readiness.summary()["visa_sandbox"]["prerequisites"]}
        assert owners["consumer_authentication"] == ("visa", "unverified")
        assert owners["ceremony_verifier"] == ("engineering", "ok" if written else "missing")
    assert "ceremony_intake" not in owners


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
