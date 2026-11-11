"""Visa Intelligent Commerce Connect (ICC): the wire and the rail, against a fake Visa Acceptance.

The fake decrypts every request with a test key standing in for Visa Acceptance's
request-encryption key, answers each call the way the ICC sandbox does, and
encrypts its answers to our response key. Nothing here reaches a network.

What is under test: each request carries what the API needs and nothing the model
chose; the request body is encrypted and the signature covers the encrypted body; the
purchase intent is limited to the approved total; the credential is used once, held only in
memory, and never written down; the confirmation reports what the processor actually said;
and every way a step can end leaves the money in a state the ledger can prove.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import json
import os
import time
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from cryptography.x509.oid import NameOID

from shopping_concierge import config as app_config
from shopping_concierge import identity, store, telemetry
from shopping_concierge.payments import icc, jose, ledger, principal, processor, provider, readiness
from shopping_concierge.payments import settings as psettings
from shopping_concierge.payments.keyvault import MemorySecretSource
from shopping_concierge.payments.secret import SecretValue

TENANT = "11111111-2222-3333-4444-555555555555"
MERCHANT = "Test Merchant"
USER = "user-1"
SESSION = "conv-1"
BUSINESS_REF = "ord-0123456789abcdef01234567"
DOMAIN = "order" if "orders" in store.CONTAINERS else "booking"
TEST_CARD = "4111111111111111"
#: One of the cards Visa Acceptance publishes for successful network-token provisioning.
SECRET_CARD = "4622943123144639"
TOKEN_NUMBER = "4895370012003478"
CRYPTOGRAM = "AceY+igABPs3jdwNaDg3MAACAAA="
FIDO_DATA = "ezAwMX06AAM1NkHcRqXxoy3kt-sandbox-test-value-" + "Q" * 64
FIDO_ID = "f48ac10b-58cc-4372-a567-0e02b2c3d489"
RESP_KID = "resp-serial-1"
ENC_KID = "cybs-enc-serial-1"
#: Values that must never be written anywhere: the test cards, the issued token and
#: cryptogram, and the sandbox passkey value.
NEVER_STORED = (TEST_CARD, SECRET_CARD, TOKEN_NUMBER, CRYPTOGRAM, FIDO_DATA)


@pytest.fixture(scope="module")
def keys() -> dict[str, rsa.RSAPrivateKey]:
    def make() -> rsa.RSAPrivateKey:
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    return {"sign": make(), "resp": make(), "visa_enc": make()}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sealed_like_visa(body: dict, public_key: rsa.RSAPublicKey) -> str:
    """A compact JWE as Visa Acceptance's sandbox sends its answers: the content key wrapped
    with RSA-OAEP (SHA-1), A256GCM content encryption, our response key's id as ``kid``."""
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    protected = _b64url(json.dumps({"cty": "JWT", "enc": "A256GCM", "alg": "RSA-OAEP", "kid": RESP_KID}).encode())
    cek, iv = os.urandom(32), os.urandom(12)
    sealed = AESGCM(cek).encrypt(iv, json.dumps(body).encode("utf-8"), protected.encode("ascii"))
    wrapped = public_key.encrypt(cek, padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None))
    return ".".join([protected, _b64url(wrapped), _b64url(iv), _b64url(sealed[:-16]), _b64url(sealed[-16:])])


def _signed(payload: dict) -> str:
    return ".".join([_b64url(json.dumps({"alg": "RS256", "kid": "visa-signing-key", "typ": "JWT"}).encode()),
                     _b64url(json.dumps(payload).encode()), _b64url(b"signature")])


#: A credential as the ICC sandbox returns one, except for its cryptogram's expiry: the
#: sample value (``1770507324``, February 2026) has passed, and a credential that has expired
#: is not used. This one expires in 2051.
ISSUED = {"dynamicData": [{
    "dynamicDataValue": CRYPTOGRAM, "dynamicDataType": "TAVV", "dynamicDataExpiration": "2556144000",
    "dynamicDataId": "5a9b006ee65a55ceb4a211e8ce13a501", "transactionReferenceId": "1770248124167-qejknbac",
    "token": {"paymentToken": TOKEN_NUMBER, "tokenExpirationMonth": "12", "tokenExpirationYear": "2031"},
}]}


class FakeVisaAcceptance:
    """Visa Acceptance's sandbox — TMS, ICC and the processor — as far as this code can observe it.

    Answers as the live sandbox did on 11 November 2026: encrypted to our response key with
    ``RSA-OAEP`` key wrapping; a tokenization that creates the instrument identifier and
    provisions the network token beside it (a published provisioning test card); a purchase
    intent answered with its id and no status; a credential request refused while it names no
    merchant web address; and a confirmation accepted with ``202`` and only the correlation id.
    The processor's transaction search and details answer from ``search_hits`` and
    ``transactions``, for reconciliation.
    """

    PATHS = {"/tms/v2/tokenize": "tokenize", "/icc/v1/tokens": "enroll",
             "/icc/v1/instructions": "instruction", "/pts/v2/payments": "authorize",
             "/tss/v2/searches": "search"}

    def __init__(self, keys: dict) -> None:
        self.keys = keys
        self.calls: list[dict] = []
        #: Per operation: ``ok``, ``refuse``, ``error``, ``timeout``, ``unreachable``,
        #: ``pending``, ``garbled``, ``plaintext`` (credentials) or ``decline`` (authorize).
        self.modes: dict[str, str] = {}
        self.issued = ISSUED
        self.search_hits: list[dict] = []
        self.transactions: dict[str, dict] = {}

    @classmethod
    def op(cls, path: str) -> str:
        if path in cls.PATHS:
            return cls.PATHS[path]
        if path.startswith("/tss/v2/transactions/"):
            return "retrieve"
        if path.startswith("/icc/v1/instructions/"):
            return {"credentials": "credentials", "confirmations": "confirm"}.get(path.rsplit("/", 1)[-1], "?")
        return "reverse" if path.endswith("/reversals") else "?"

    def _encrypted(self, status: int, body: dict) -> httpx.Response:
        return httpx.Response(status, json={"encryptedResponse": _sealed_like_visa(body, self.keys["resp"].public_key())},
                              headers={"v-c-correlation-id": f"corr-{len(self.calls)}"})

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host in processor.SANDBOX_HOSTS
        raw = request.content
        outer = json.loads(raw) if raw else None
        header, body = None, outer
        if isinstance(outer, dict) and "encryptedRequest" in outer:
            header, plain = jose.jwe_decrypt(outer["encryptedRequest"], self.keys["visa_enc"])
            body = json.loads(plain)
        op = self.op(request.url.path)
        self.calls.append({"op": op, "path": request.url.path, "body": body, "jwe": header, "raw": raw,
                           "auth": request.headers.get("authorization", "")})
        mode = self.modes.get(op, "ok")
        if mode == "timeout":
            raise httpx.ReadTimeout("simulated", request=request)
        if mode == "unreachable":
            raise httpx.ConnectError("simulated", request=request)
        if mode == "refuse":
            return self._encrypted(400, {"reason": "INVALID_DATA", "message": "Declined - invalid field"})
        if mode == "error":
            return httpx.Response(503, json={"reason": "SYSTEM_ERROR"})
        if op == "tokenize":
            return self._encrypted(200, {"responses": [
                {"resource": "instrumentIdentifier", "id": "436E47AB97BF3130E063AF598E0AAB11", "httpStatus": 200},
                {"resource": "tokenizedCard", "id": "4A3F0D3D2E7B4C51E063AF598E0A1C2D", "httpStatus": 200},
            ]})
        if op == "enroll":
            status = "PENDING" if mode == "pending" else "ACTIVE"
            return self._encrypted(200, {"clientCorrelationId": body["clientCorrelationId"], "status": status})
        if op == "instruction":
            return self._encrypted(200, {"clientCorrelationId": body["clientCorrelationId"],
                                         "instructionId": "1-5C8F26FA0C00e846a1c8"})
        if op == "credentials":
            descriptor = body["transactionData"][0]["merchantInformation"]["merchantDescriptor"]
            if not descriptor.get("url"):
                return self._encrypted(400, {"error": {
                    "status": "BAD_REQUEST", "reason": "Validation failure",
                    "message": "transactionData[0].merchantInformation.merchantDescriptor.url: must not be empty"}})
            if mode == "pending":
                return self._encrypted(200, {"status": "PENDING_CARDHOLDER_AUTHENTICATION"})
            payload = {"something": "else"} if mode == "garbled" else self.issued
            answer = {"clientCorrelationId": body["clientCorrelationId"], "instructionId": "1-5C8F26FA0C00e846a1c8",
                      "status": "COMPLETED", "signedPayload": _signed(payload)}
            if mode == "plaintext":
                # The identical credential answer, but not encrypted to our response key.
                return httpx.Response(200, json=answer, headers={"v-c-correlation-id": f"corr-{len(self.calls)}"})
            return self._encrypted(200, answer)
        if op == "confirm":
            return self._encrypted(202, {"clientCorrelationId": body["clientCorrelationId"]})
        if op == "search":
            return httpx.Response(201, json={"_embedded": {"transactionSummaries": self.search_hits}})
        if op == "retrieve":
            record = self.transactions.get(request.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=record) if record else httpx.Response(404, json={"reason": "NOT_FOUND"})
        if op == "authorize":
            if mode == "decline":
                return httpx.Response(201, json={"id": "txn-2", "status": "DECLINED",
                                                 "errorInformation": {"reason": "INSUFFICIENT_FUND"},
                                                 "processorInformation": {"responseCode": "51"}})
            return httpx.Response(201, headers={"v-c-correlation-id": "corr-auth"}, json={
                "id": "txn-1", "status": "AUTHORIZED",
                "orderInformation": {"amountDetails": {"authorizedAmount": body["orderInformation"]["amountDetails"]["totalAmount"],
                                                       "currency": "USD"}},
                "processorInformation": {"responseCode": "00", "approvalCode": "831000"}})
        if op == "reverse":
            return httpx.Response(201, json={"id": "rev-1", "status": "REVERSED"})
        return httpx.Response(404)

    def ops(self) -> list[str]:
        return [c["op"] for c in self.calls]

    def body(self, op: str, index: int = -1) -> dict:
        return [c for c in self.calls if c["op"] == op][index]["body"]


def _credentials(keys: dict, *, card: bool = True, encryption: bool = True) -> processor.Credentials:
    sandbox = {
        "CYBERSOURCE_SANDBOX_TEST_CARD_NUMBER": SecretValue(TEST_CARD),
        "CYBERSOURCE_SANDBOX_TEST_CARD_EXPIRY": SecretValue("12/2031"),
        "CYBERSOURCE_SANDBOX_TEST_CARD_CVV": SecretValue("123"),
    } if card else {}
    return processor.Credentials(
        merchant_id="testmerchant", host="apitest.cybersource.com", signing_key=keys["sign"],
        signing_kid="sig-serial-1", response_key=keys["resp"], response_kid=RESP_KID,
        request_encryption_key=keys["visa_enc"].public_key() if encryption else None,
        request_encryption_kid=ENC_KID if encryption else "", sandbox=sandbox,
    )


def _identity(*, user: str = USER, verified: bool = True) -> identity.Identity:
    if not verified:
        return identity.Identity(user_id=user, method=identity.DEMO, verified=False)
    return identity.Identity(user_id=user, method=identity.BEARER, verified=True,
                             issuer=f"https://login.microsoftonline.com/{TENANT}/v2.0")


class IccRail:
    """The ICC sandbox provider wired to a fake Visa Acceptance."""

    def __init__(self, keys: dict, *, assurance: bool = True, card: bool = True, encryption: bool = True,
                 card_secret: bool = False) -> None:
        self.keys = keys
        self.visa = FakeVisaAcceptance(keys)
        self.offset = 0.0
        values = {"icc-sandbox-assurance": json.dumps({"data": FIDO_DATA, "id": FIDO_ID})} if assurance else {}
        if card_secret:
            values["icc-sandbox-test-card"] = json.dumps({"number": SECRET_CARD, "expiry": "12/26", "cvv": "242"})

        async def credentials() -> processor.Credentials:
            return _credentials(keys, card=card, encryption=encryption)

        self.provider = provider.IccSandboxProvider(
            secrets=MemorySecretSource(values), processor_transport=httpx.MockTransport(self.visa),
            processor_credentials=credentials, clock=lambda: time.time() + self.offset,
        )

    def bind(self, *, user: str = USER, session: str = SESSION, verified: bool = True) -> principal.PaymentPrincipal:
        telemetry.bind_session(session, user)
        store.set_current_user(user)
        return principal.bind(_identity(user=user, verified=verified), session)


@pytest.fixture
def icc_env(clean_store, monkeypatch):
    monkeypatch.setenv("AC_AUTH_TENANT_ID", TENANT)
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_icc")
    monkeypatch.setenv("AC_PAYMENT_MERCHANT_NAME", MERCHANT)
    monkeypatch.setenv("AC_PAYMENT_MERCHANT_URL", "https://merchant.example.com")
    app_config.reset_settings()
    psettings.reset_payment_settings()


@pytest.fixture
def icc_rail(keys, icc_env) -> IccRail:
    return IccRail(keys)


def _purchase(ref: str = BUSINESS_REF, hold: str = "cnf-1", amount: str = "120.00") -> provider.Purchase:
    return provider.Purchase(domain=DOMAIN, business_ref=ref, hold_id=hold, amount=amount, currency="USD",
                             description="1 item(s)")


async def _stored(user: str = USER) -> list[dict]:
    return await store.query("payments", user, limit=500)


def _telemetry_text() -> str:
    root = Path(os.environ["AC_TELEMETRY_DIR"])
    if not root.exists():
        return ""
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in root.rglob("*") if p.is_file())


def _pay(rail: IccRail, purchase: provider.Purchase | None = None) -> provider.PaymentOutcome:
    async def run() -> provider.PaymentOutcome:
        chosen = purchase or _purchase()
        await rail.provider.preflight(chosen)
        return await rail.provider.execute(chosen)

    return asyncio.run(run())


# --------------------------------------------------------------------------------
# Settings and selection
# --------------------------------------------------------------------------------

def test_visa_icc_is_a_rail_of_its_own_with_checked_settings(monkeypatch):
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_icc")
    psettings.reset_payment_settings()
    ps = psettings.payment_settings()
    assert ps.provider == "visa_icc" and ps.problems() == []
    assert (ps.icc_cryptogram_type, ps.icc_mandate_ttl_s, ps.icc_assurance_secret) == ("TAVV", 600, "icc-sandbox-assurance")
    for name, value, problem in (
        ("AC_ICC_HOST", "api.visaacceptance.com", "AC_ICC_HOST"),
        ("AC_ICC_CRYPTOGRAM_TYPE", "CVV", "AC_ICC_CRYPTOGRAM_TYPE"),
        ("AC_ICC_MANDATE_TTL_S", "86400", "AC_ICC_MANDATE_TTL_S"),
        ("AC_ICC_MAX_PURCHASES_PER_HOUR", "0", "AC_ICC_MAX_PURCHASES_PER_HOUR"),
        ("AC_ICC_ASSURANCE_SECRET", "not a name", "AC_ICC_ASSURANCE_SECRET"),
        ("AC_PAYMENT_MERCHANT_URL", "http://merchant.example.com", "AC_PAYMENT_MERCHANT_URL"),
    ):
        monkeypatch.setenv(name, value)
        psettings.reset_payment_settings()
        assert any(problem in p for p in psettings.payment_settings().problems()), name
        monkeypatch.delenv(name)
    psettings.reset_payment_settings()
    provider.reset_provider()
    rail = provider.get_provider()
    assert isinstance(rail, provider.IccSandboxProvider) and rail.name == "visa_icc"
    assert provider.keeps_records("visa_icc") and provider.keeps_records("visa_sandbox")


def test_the_browser_ceremony_intake_takes_nothing_on_this_rail(icc_rail):
    icc_rail.bind()
    provider.set_provider(icc_rail.provider)
    answer = asyncio.run(provider.intake_assurance(hold_id="cnf-1", intent="create", result={"x": 1}))
    assert answer == {"accepted": False, "code": "assurance_not_taken_on_icc",
                      "message": "This rail takes no browser ceremony result: its purchase intent is created after approval."}
    assert icc_rail.visa.calls == []


def test_without_a_merchant_web_address_nothing_is_sent(keys, icc_env, monkeypatch):
    """Visa's credential request refuses one that names no merchant web address, after the
    card was tokenized and enrolled and the purchase intent created. So it is checked first."""
    monkeypatch.delenv("AC_PAYMENT_MERCHANT_URL")
    psettings.reset_payment_settings()
    rail = IccRail(keys)
    rail.bind()
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(rail.provider.preflight(_purchase()))
    assert refused.value.code == "payment_prerequisite_missing"
    assert refused.value.extra["missing"] == ["AC_PAYMENT_MERCHANT_URL"]
    assert rail.visa.calls == []
    assert "merchant_url" in readiness.icc_summary()["blocked_by"]


def test_what_the_agent_is_told_about_money_follows_the_rail(monkeypatch):
    """"No payment is taken" is true on the simulated rail and false on this one, where the
    approved total is authorized in Visa's sandbox: the instructions say which."""
    from shopping_concierge import instructions

    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "simulated")
    psettings.reset_payment_settings()
    assert psettings.payment_disclosure() == psettings.NO_PAYMENT
    prompt = instructions.load("optimized")
    assert "No payment is taken." in prompt and "never say that no payment is taken" not in prompt

    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "visa_icc")
    psettings.reset_payment_settings()
    disclosure = psettings.payment_disclosure()
    assert "Visa Intelligent Commerce Connect" in disclosure and "never captured" in disclosure
    prompt = instructions.load("optimized")
    assert disclosure[:1].upper() + disclosure[1:] + "." in prompt
    assert "never say that no payment is taken" in prompt
    assert "no payment is taken" not in prompt.lower().replace("never say that no payment is taken", "")

    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "no-such-rail")
    psettings.reset_payment_settings()
    assert psettings.payment_disclosure() == psettings.NO_PAYMENT


def test_the_disclaimer_on_screen_says_what_this_rail_does_with_money(icc_env):
    from fastapi.testclient import TestClient

    from shopping_concierge import api

    with TestClient(api.create_app()) as client:
        disclaimer = client.get("/api/config").json()["disclaimer"]
    assert "no payment is taken" not in disclaimer
    assert "Visa Intelligent Commerce Connect" in disclaimer and "never captured" in disclaimer


def test_a_credential_request_without_the_merchant_web_address_is_refused_as_visa_did(keys):
    """What the sandbox answered on 11 November 2026, and how it is read: refused, not unknown,
    with Visa's own words kept for the record."""
    answer = processor.ProviderAnswer(
        operation="credentials", status=400, delivery=processor.ANSWERED, body={"error": {
            "status": "BAD_REQUEST", "reason": "Validation failure",
            "message": "transactionData[0].merchantInformation.merchantDescriptor.url: must not be empty"}})
    assert icc.outcome(answer) == icc.NOT_EXECUTED
    assert icc.reason(answer) == ""
    assert icc.error_text(answer) == ("Validation failure — transactionData[0].merchantInformation."
                                      "merchantDescriptor.url: must not be empty")
    request = icc.credentials_request(correlation="c", instrument="i", reference="r", mandate_id="m", amount="1.00",
                                      currency="USD", merchant={"name": "M", "url": "", "country": "US"},
                                      cryptogram_type="TAVV")
    assert "url" not in request["transactionData"][0]["merchantInformation"]["merchantDescriptor"]


@pytest.mark.parametrize(("responses", "expected"), [
    ([{"resource": "instrumentIdentifier", "id": "436E47AB97BF3130E063AF598E0AAB11", "httpStatus": 200},
      {"resource": "tokenizedCard", "id": "4A3F0D3D2E7B4C51E063AF598E0A1C2D", "httpStatus": 200}],
     ("4A3F0D3D2E7B4C51E063AF598E0A1C2D", "436E47AB97BF3130E063AF598E0AAB11")),
    ([{"resource": "instrumentIdentifier", "id": "436E47AB97BF3130E063AF598E0AAB11", "httpStatus": 201},
      {"resource": "tokenizedCard", "httpStatus": 400, "state": "UNPROVISIONED", "reason": "INVALID_REQUEST"}],
     ("", "436E47AB97BF3130E063AF598E0AAB11")),
])
def test_a_tokenization_answer_names_the_instrument_and_any_provisioned_token(responses, expected):
    assert icc.tokenized_card({"responses": responses}) == expected


def test_a_tokenization_answer_without_an_instrument_identifier_is_not_used():
    with pytest.raises(icc.IccError) as missing:
        icc.tokenized_card({"responses": [{"resource": "tokenizedCard", "id": "X1", "httpStatus": 200}]})
    assert missing.value.code == "tokenize_answer_incomplete"


# --------------------------------------------------------------------------------
# The wire: encrypted requests, signed over what is actually sent
# --------------------------------------------------------------------------------

def test_a_request_body_is_encrypted_to_visa_acceptance_and_signed_as_sent(keys):
    seen: list[httpx.Request] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        sealed = jose.jwe_encrypt(b'{"status":"ACTIVE"}', keys["resp"].public_key(),
                                  {"alg": "RSA-OAEP-256", "enc": "A256GCM", "kid": RESP_KID})
        return httpx.Response(201, json={"encryptedResponse": sealed})

    async def run() -> processor.ProviderAnswer:
        client = processor.SandboxClient(_credentials(keys), transport=httpx.MockTransport(answer))
        try:
            return await icc.call(client, "enroll", icc.ICC_TOKENS, {"clientCorrelationId": "c-1"})
        finally:
            await client.aclose()

    got = asyncio.run(run())
    assert (got.status, got.body, got.encrypted) == (201, {"status": "ACTIVE"}, True)
    (request,) = seen
    outer = json.loads(request.content)
    assert list(outer) == ["encryptedRequest"]
    header, plain = jose.jwe_decrypt(outer["encryptedRequest"], keys["visa_enc"])
    assert json.loads(plain) == {"clientCorrelationId": "c-1"}
    assert (header["alg"], header["enc"], header["cty"], header["kid"]) == ("RSA-OAEP-256", "A256GCM", "JWT", ENC_KID)
    bearer = request.headers["authorization"].removeprefix("Bearer ")
    _, claims = jose.verify_jws_rs256(bearer, keys["sign"].public_key())
    assert claims["digest"] == base64.b64encode(hashlib.sha256(request.content).digest()).decode()
    assert claims["v-c-response-mle-kid"] == RESP_KID
    assert claims["request-resource-path"] == "/icc/v1/tokens"
    assert request.headers["accept"] == "application/json"


def test_an_answer_wrapped_as_visa_acceptance_wraps_it_is_read_and_nothing_weaker_is(keys):
    sealed = _sealed_like_visa({"status": "ACTIVE"}, keys["resp"].public_key())
    header, plain = jose.jwe_decrypt(sealed, keys["resp"])
    assert (header["alg"], header["kid"], json.loads(plain)) == ("RSA-OAEP", RESP_KID, {"status": "ACTIVE"})
    weaker = sealed.split(".")
    weaker[0] = _b64url(json.dumps({"alg": "RSA1_5", "enc": "A256GCM", "kid": RESP_KID}).encode())
    with pytest.raises(jose.JoseError):
        jose.jwe_decrypt(".".join(weaker), keys["resp"])
    with pytest.raises(jose.JoseError):
        jose.jwe_encrypt(b"{}", keys["resp"].public_key(), {"alg": "RSA-OAEP", "enc": "A256GCM"})


def test_without_visa_acceptances_certificate_nothing_is_signed_or_sent(keys):
    seen: list[httpx.Request] = []

    async def run() -> None:
        client = processor.SandboxClient(_credentials(keys, encryption=False),
                                         transport=httpx.MockTransport(lambda r: seen.append(r)))
        try:
            await icc.call(client, "enroll", icc.ICC_TOKENS, {"clientCorrelationId": "c-1"})
        finally:
            await client.aclose()

    with pytest.raises(processor.CredentialError):
        asyncio.run(run())
    assert seen == []


def _p12(key: rsa.RSAPrivateKey, cn: str, serial: str, *, extra: list[x509.Certificate] = (), alias: bytes = b"alias") -> bytes:
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn), x509.NameAttribute(NameOID.SERIAL_NUMBER, serial)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(alias, key, cert, list(extra), BestAvailableEncryption(b"pw"))


def _visa_certificate(key: rsa.RSAPrivateKey, *, cn: str = "CyberSource_SJC_US", ca: bool = False) -> x509.Certificate:
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn),
                      x509.NameAttribute(NameOID.SERIAL_NUMBER, ENC_KID)])
    builder = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
               .not_valid_after(now + dt.timedelta(days=30)))
    if ca:
        builder = builder.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    return builder.sign(key, hashes.SHA256())


def test_the_request_encryption_certificate_and_sandbox_settings_come_from_the_credential_file(keys):
    env = {
        "CYBERSOURCE_MERCHANT_ID": "testmerchant", "CYBERSOURCE_P12_PASSWORD": "pw",
        "CYBERSOURCE_RESPONSE_P12_PASSWORD": "pw", "CYBERSOURCE_RESPONSE_MLE_KEY_ID": RESP_KID,
        "CYBERSOURCE_KEY_ALIAS": "alias", "CYBERSOURCE_RUN_ENVIRONMENT": "apitest.cybersource.com",
        "CYBERSOURCE_SANDBOX_TEST_CARD_NUMBER": TEST_CARD, "CYBERSOURCE_SANDBOX_TEST_CARD_EXPIRY": "12/31",
    }
    response = _p12(keys["resp"], "testmerchant", RESP_KID)
    # As a Business Center bundle carries them: our certificate, the issuing authority, and
    # Visa Acceptance's request-encryption certificate.
    authority = _visa_certificate(keys["resp"], cn="CyberSourceCertAuth", ca=True)
    with_visa = processor.build_credentials(
        env, _p12(keys["sign"], "testmerchant", "sig-serial-1",
                  extra=[authority, _visa_certificate(keys["visa_enc"])]), response)
    assert with_visa.request_encryption_kid == ENC_KID
    assert with_visa.request_encryption_key.public_numbers() == keys["visa_enc"].public_key().public_numbers()
    card = icc.sandbox_card(with_visa)
    assert (card.last4, card.month, card.year) == ("1111", "12", "2031")
    assert "4111" not in repr(with_visa) and "4111" not in repr(card)
    without = processor.build_credentials(env, _p12(keys["sign"], "testmerchant", "sig-serial-1"), response)
    assert (without.request_encryption_key, without.request_encryption_kid) == (None, "")
    only_authority = processor.build_credentials(
        env, _p12(keys["sign"], "testmerchant", "sig-serial-1", extra=[authority]), response)
    assert only_authority.request_encryption_key is None


@pytest.mark.parametrize(("raw", "expected"), [
    ("12/2031", ("12", "2031")), ("1/31", ("01", "2031")), ("2031-12", ("12", "2031")), ("1231", ("12", "2031")),
    ("13/2031", None), ("soon", None),
])
def test_the_sandbox_cards_expiry_is_read_strictly(keys, raw, expected):
    creds = _credentials(keys)
    creds.sandbox["CYBERSOURCE_SANDBOX_TEST_CARD_EXPIRY"] = SecretValue(raw)
    card = icc.sandbox_card(creds)
    assert (None if card is None else (card.month, card.year)) == expected


def test_the_sandbox_passkey_value_is_read_from_its_secret_and_never_printed():
    good = icc.sandbox_assurance(SecretValue(json.dumps({"data": FIDO_DATA, "id": FIDO_ID})))
    assert (good.identifier, good.source, good.provider) == (FIDO_ID, "sandbox_test_value", "VISA_PAYMENT_PASSKEY")
    assert FIDO_DATA not in repr(good)
    for bad in ("", "not json", json.dumps([]), json.dumps({"data": "short", "id": FIDO_ID}),
                json.dumps({"data": FIDO_DATA, "id": "../etc"})):
        assert icc.sandbox_assurance(SecretValue(bad) if bad else None) is None


@pytest.mark.parametrize(("body", "code"), [
    ({"status": "PENDING"}, "credential_pending"),
    ({"status": "COMPLETED"}, "credential_missing"),
    ({"status": "COMPLETED", "signedPayload": "a.b"}, "credential_missing"),
    ({"status": "COMPLETED", "signedPayload": _signed({"data": {"cryptogram": CRYPTOGRAM}})}, "credential_format_unexpected"),
    ({"status": "COMPLETED", "signedPayload": _signed({"dynamicData": [{"dynamicDataValue": CRYPTOGRAM,
        "token": {"paymentToken": "not-a-card", "tokenExpirationMonth": "12", "tokenExpirationYear": "2031"}}]})},
     "credential_format_unexpected"),
    ({"status": "COMPLETED", "signedPayload": _signed({"dynamicData": [{"token": {
        "paymentToken": TOKEN_NUMBER, "tokenExpirationMonth": "12", "tokenExpirationYear": "2031"}}]})},
     "credential_format_unexpected"),
])
def test_a_credential_is_read_only_in_the_documented_shape(body, code):
    with pytest.raises(icc.IccError) as caught:
        icc.issued_credential(body)
    assert caught.value.code == code
    assert TOKEN_NUMBER not in str(caught.value) and CRYPTOGRAM not in str(caught.value)


def test_a_credential_in_the_documented_shape_is_read_and_kept_wrapped():
    issued = icc.issued_credential({"status": "COMPLETED", "transactionData": [{"signedPayload": _signed(ISSUED)}]})
    assert issued.credential.number.reveal() == TOKEN_NUMBER and issued.credential.cryptogram.reveal() == CRYPTOGRAM
    assert (issued.credential.expiration_month, issued.credential.expiration_year) == ("12", "2031")
    assert (issued.cryptogram_type, issued.dynamic_data_id, issued.signature) == (
        "TAVV", "5a9b006ee65a55ceb4a211e8ce13a501", "not_verified")
    assert issued.expires_at == 2556144000
    assert TOKEN_NUMBER not in repr(issued) and CRYPTOGRAM not in repr(issued)


#: A fixed moment to judge a credential's lifetime against: 11 November 2026, 12:00 UTC.
NOW = dt.datetime(2026, 11, 11, 12, tzinfo=dt.timezone.utc).timestamp()


def _credential_answer(*, expires: object = "2556144000", month: str = "12", year: str = "2031",
                       encrypted: bool = True) -> processor.ProviderAnswer:
    """A successful credential answer, as read off the wire: encrypted to our key, or not."""
    entry = {**ISSUED["dynamicData"][0],
             "token": {"paymentToken": TOKEN_NUMBER, "tokenExpirationMonth": month, "tokenExpirationYear": year}}
    if expires is None:
        del entry["dynamicDataExpiration"]
    else:
        entry["dynamicDataExpiration"] = expires
    return processor.ProviderAnswer("issue_credentials", processor.ANSWERED, status=200, encrypted=encrypted,
                                    body={"status": "COMPLETED", "signedPayload": _signed({"dynamicData": [entry]})})


@pytest.mark.parametrize(("changes", "expires_at"), [
    ({"expires": str(int(NOW) + 3 * 86400)}, int(NOW) + 3 * 86400),  # epoch seconds
    ({"expires": int(NOW) + 60}, int(NOW) + 60),
    ({"expires": str((int(NOW) + 60) * 1000)}, int(NOW) + 60),  # epoch milliseconds
    ({"expires": None}, None),  # not given: there is nothing to check
    ({"month": "11", "year": "2026"}, 2556144000),  # the token's last valid month
    ({"month": "1", "year": "31"}, 2556144000),
], ids=["seconds", "number", "milliseconds", "absent", "token-last-month", "short-forms"])
def test_a_credential_is_used_while_its_cryptogram_and_token_are_valid(changes, expires_at):
    assert icc.credential_answer(_credential_answer(**changes), now=NOW).expires_at == expires_at


@pytest.mark.parametrize(("changes", "code"), [
    ({"encrypted": False}, "credential_unencrypted"),
    ({"expires": "1770507324"}, "credential_expired"),  # a past sample: February 2026
    ({"expires": str(int(NOW))}, "credential_expired"),
    ({"month": "10", "year": "2026"}, "credential_expired"),
    ({"month": "00"}, "credential_format_unexpected"),
    ({"month": "13"}, "credential_format_unexpected"),
    ({"year": "203"}, "credential_format_unexpected"),
    ({"expires": "soon"}, "credential_format_unexpected"),
], ids=["plain-answer", "past-sample-expiry", "expiring-now", "token-expired", "month-00", "month-13",
        "three-digit-year", "expiry-not-a-time"])
def test_a_credential_that_is_unencrypted_expired_or_malformed_is_refused(changes, code):
    with pytest.raises(icc.IccError) as caught:
        icc.credential_answer(_credential_answer(**changes), now=NOW)
    assert caught.value.code == code
    assert TOKEN_NUMBER not in str(caught.value) and CRYPTOGRAM not in str(caught.value)


@pytest.mark.parametrize(("delivery", "status", "body", "expected"), [
    (processor.NOT_SENT, None, None, icc.NOT_EXECUTED),
    (processor.SENT_UNKNOWN, None, None, icc.UNKNOWN),
    (processor.ANSWERED, 201, {"status": "ACTIVE"}, icc.SUCCEEDED),
    (processor.ANSWERED, 201, None, icc.UNKNOWN),
    (processor.ANSWERED, 400, {"reason": "INVALID_DATA"}, icc.NOT_EXECUTED),
    (processor.ANSWERED, 409, {}, icc.NOT_EXECUTED),
    (processor.ANSWERED, 500, {}, icc.UNKNOWN),
    (processor.ANSWERED, 429, {}, icc.UNKNOWN),
])
def test_only_an_answer_that_proves_it_settles_a_call(delivery, status, body, expected):
    answer = processor.ProviderAnswer("x", delivery, status=status, body=body)
    assert icc.outcome(answer) == expected


# --------------------------------------------------------------------------------
# The rail: one approved purchase, end to end
# --------------------------------------------------------------------------------

def test_an_approved_purchase_is_tokenized_enrolled_intended_issued_authorized_and_confirmed(icc_rail):
    payer = icc_rail.bind()
    outcome = _pay(icc_rail)
    assert (outcome.provider, outcome.simulated, outcome.status, outcome.exposure) == ("visa_icc", False, "authorized", "HELD")
    assert outcome.committed and "not captured" in outcome.message and "sandbox passkey value" in outcome.message
    refs = outcome.references
    assert (refs["passkey"], refs["card"], refs["enrollment"], refs["report"]) == (
        "sandbox_test_value", "sandbox_test_card", "new", "reported")
    assert refs["instructionId"] == "1-5C8F26FA0C00e846a1c8" and refs["processorTransactionId"] == "txn-1"
    assert refs["transactionReference"] == BUSINESS_REF + "-a1"
    visa = icc_rail.visa
    assert visa.ops() == ["tokenize", "enroll", "instruction", "credentials", "authorize", "confirm"]
    # Every ICC and TMS body went encrypted; the processor's did not need to.
    assert all(c["jwe"] for c in visa.calls if c["op"] != "authorize")
    tokenize = visa.body("tokenize")
    assert tokenize == {
        "processingInformation": {"actionList": ["TOKEN_CREATE"], "actionTokenTypes": ["instrumentIdentifier"]},
        "tokenInformation": {"instrumentIdentifier": {"type": "enrollable card", "card": {
            "number": TEST_CARD, "expirationMonth": "12", "expirationYear": "2031"}}}}
    enroll = visa.body("enroll")
    instrument = "436E47AB97BF3130E063AF598E0AAB11"
    assert enroll["paymentInformation"]["instrumentIdentifier"]["id"] == instrument
    assert enroll["assuranceData"][0]["authenticatedIdentities"] == {
        "data": FIDO_DATA, "provider": "VISA_PAYMENT_PASSKEY", "id": FIDO_ID}
    assert enroll["enrollmentReferenceData"] == {"enrollmentReferenceType": "TOKEN_REFERENCE_ID",
                                                 "enrollmentReferenceProvider": "VTS"}
    intent = visa.body("instruction")
    (mandate,) = intent["mandates"]
    assert mandate["declineThreshold"] == {"amount": "120.00", "currencyCode": "USD"}
    assert mandate["mandateId"] == f"mdt-{BUSINESS_REF}-a1"
    assert 0 < int(mandate["effectiveUntilTime"]) - time.time() <= 600
    correlation = intent["clientCorrelationId"]
    assert enroll["clientCorrelationId"] == correlation == intent["deviceInformation"]["clientDeviceId"]
    issue = visa.body("credentials")
    (data,) = issue["transactionData"]
    assert issue["clientCorrelationId"] == correlation
    assert data["clientReferenceInformation"] == {"code": BUSINESS_REF + "-a1"}
    assert data["mandateReferenceData"] == [{"mandateId": mandate["mandateId"]}]
    assert data["orderInformation"]["amountDetail"] == {"totalAmount": "120.00", "currency": "USD"}
    assert data["paymentOptions"] == {"dynamicDataType": "TAVV"}
    assert data["merchantInformation"]["merchantName"] == MERCHANT
    card = visa.body("authorize")["paymentInformation"]["tokenizedCard"]
    assert (card["number"], card["cryptogram"], card["expirationMonth"], card["expirationYear"]) == (
        TOKEN_NUMBER, CRYPTOGRAM, "12", "2031")
    assert visa.body("authorize")["processingInformation"]["capture"] is False
    confirm = visa.body("confirm")
    (event,) = confirm["confirmationData"]
    assert confirm["clientCorrelationId"] == correlation
    assert confirm["paymentInformation"]["instrumentIdentifier"]["id"] == instrument
    assert event["clientReferenceInformation"] == {"code": BUSINESS_REF + "-a1"}
    assert event["processorInformation"]["transactionStatus"] == "APPROVED"
    assert event["processorInformation"]["dynamicDataId"] == "5a9b006ee65a55ceb4a211e8ce13a501"
    assert event["orderInformation"]["orderStatus"] == "COMPLETED"
    record = asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))
    assert (record["state"], record["exposure"], record["provider"], record["report"]) == (
        "authorized", "HELD", "visa_icc", "reported")
    assert [s["op"] for s in record["steps"]] == ["tokenize", "enroll", "instruction", "issue_credentials",
                                                  "authorize", "report"]
    written = json.dumps(asyncio.run(_stored())) + _telemetry_text()
    for value in NEVER_STORED:
        assert value not in written


def test_the_enrollment_is_reused_by_the_customers_next_purchase(icc_rail):
    icc_rail.bind()
    assert _pay(icc_rail).status == "authorized"
    icc_rail.visa.calls.clear()
    second = _pay(icc_rail, _purchase(ref="ord-fedcba9876543210fedcba98", hold="cnf-2", amount="35.50"))
    assert (second.status, second.references["enrollment"]) == ("authorized", "reused")
    assert icc_rail.visa.ops() == ["instruction", "credentials", "authorize", "confirm"]
    assert icc_rail.visa.body("instruction")["mandates"][0]["declineThreshold"]["amount"] == "35.50"


def test_a_declined_authorization_is_confirmed_to_visa_as_declined(icc_rail):
    icc_rail.bind()
    icc_rail.visa.modes["authorize"] = "decline"
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure, outcome.committed) == ("declined", "NOT_AUTHORIZED", False)
    event = icc_rail.visa.body("confirm")["confirmationData"][0]
    assert event["processorInformation"]["transactionStatus"] == "DECLINED"
    assert event["orderInformation"]["orderStatus"] == "CANCELLED"


@pytest.mark.parametrize(("op", "mode", "status", "calls", "state"), [
    ("tokenize", "refuse", "not_sent", ["tokenize"], "not_sent"),
    ("tokenize", "timeout", "failed_safe", ["tokenize"], "failed_safe"),
    ("enroll", "refuse", "not_sent", ["tokenize", "enroll"], "not_sent"),
    ("enroll", "pending", "not_sent", ["tokenize", "enroll"], "not_sent"),
    ("instruction", "error", "failed_safe", ["tokenize", "enroll", "instruction"], "failed_safe"),
    ("credentials", "refuse", "not_sent", ["tokenize", "enroll", "instruction", "credentials"], "not_sent"),
])
def test_an_attempt_that_stops_before_a_credential_charges_nothing_and_can_be_tried_again(
    icc_rail, op, mode, status, calls, state,
):
    payer = icc_rail.bind()
    icc_rail.visa.modes[op] = mode
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure, outcome.committed) == (status, "NONE", False)
    assert icc_rail.visa.ops() == calls
    assert asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))["state"] == state
    # Nothing is held, so the same purchase may be attempted again — and this time it pays.
    icc_rail.visa.modes.clear()
    assert _pay(icc_rail).status == "authorized"


def test_an_unknown_credential_answer_is_unknown_and_never_repeated(icc_rail):
    payer = icc_rail.bind()
    icc_rail.visa.modes["credentials"] = "timeout"
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure, outcome.code) == ("unknown", "NONE", "credential_outcome_unknown")
    assert "authorize" not in icc_rail.visa.ops()
    assert asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))["state"] == "unknown"
    icc_rail.visa.modes.clear()
    icc_rail.visa.calls.clear()
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(icc_rail.provider.preflight(_purchase()))
    assert refused.value.code == "payment_outcome_unknown"
    assert icc_rail.visa.calls == []


@pytest.mark.parametrize("mode", ["garbled", "pending"])
def test_a_credential_that_cannot_be_read_is_never_used(icc_rail, mode):
    icc_rail.bind()
    icc_rail.visa.modes["credentials"] = mode
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure) == ("failed_safe", "NONE")
    assert "authorize" not in icc_rail.visa.ops()


def test_a_credential_answer_not_encrypted_to_our_key_is_never_used(icc_rail):
    """The request asked for its answer encrypted to our response key, as Visa Acceptance sends
    it. The identical credential in plain JSON is refused and nothing is authorized; the same
    answer encrypted then pays."""
    payer = icc_rail.bind()
    icc_rail.visa.modes["credentials"] = "plaintext"
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure, outcome.code) == ("failed_safe", "NONE", "credential_unencrypted")
    assert icc_rail.visa.ops() == ["tokenize", "enroll", "instruction", "credentials"]
    record = asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))
    assert (record["state"], record["exposure"], record["failure"]) == ("failed_safe", "NONE", "credential_unencrypted")
    issued = record["steps"][-1]
    assert (issued["op"], issued["state"], issued["httpStatus"], issued["encrypted"]) == (
        "issue_credentials", "succeeded", 200, False)
    assert all(step["encrypted"] for step in record["steps"][:-1])
    written = json.dumps(asyncio.run(_stored())) + _telemetry_text()
    assert all(value not in written for value in NEVER_STORED)
    icc_rail.visa.modes.clear()
    icc_rail.visa.calls.clear()
    assert _pay(icc_rail).status == "authorized"
    assert icc_rail.visa.ops() == ["instruction", "credentials", "authorize", "confirm"]


def test_a_credential_that_had_already_expired_is_never_used(icc_rail):
    payer = icc_rail.bind()
    an_hour_ago = str(int(time.time() + icc_rail.offset) - 3600)
    icc_rail.visa.issued = {"dynamicData": [{**ISSUED["dynamicData"][0], "dynamicDataExpiration": an_hour_ago}]}
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure, outcome.code) == ("failed_safe", "NONE", "credential_expired")
    assert "authorize" not in icc_rail.visa.ops()
    assert asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))["failure"] == "credential_expired"


def test_a_credential_that_expires_while_its_authorization_is_recorded_is_never_sent(icc_rail, monkeypatch):
    """The authorization step is recorded, and that write is awaited, before anything is sent.
    A credential that expires during the write is checked again and never sent: the step is
    closed as not sent, nothing is held, and the purchase may be tried again. With time to
    spare, the same slow write is followed by the authorization, as before."""
    payer = icc_rail.bind()
    real_begin = ledger.begin_step

    async def slow_write(claim, op, **kwargs):
        step = await real_begin(claim, op, **kwargs)
        if op == "authorize":
            icc_rail.offset += 60  # the write took a minute
        return step

    def expiring_in(seconds: int) -> dict:
        return {"dynamicData": [{**ISSUED["dynamicData"][0],
                                 "dynamicDataExpiration": str(int(time.time() + icc_rail.offset) + seconds)}]}

    monkeypatch.setattr(ledger, "begin_step", slow_write)
    icc_rail.visa.issued = expiring_in(30)
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure, outcome.code) == ("failed_safe", "NONE", "credential_expired")
    assert icc_rail.visa.ops() == ["tokenize", "enroll", "instruction", "credentials"]
    record = asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))
    assert (record["state"], record["exposure"], record["failure"]) == ("failed_safe", "NONE", "credential_expired")
    authorize = record["steps"][-1]
    assert (authorize["op"], authorize["state"], authorize["exposure"], authorize["reason"]) == (
        "authorize", "not_sent", "NONE", "credential_expired")
    assert not ledger.money_may_be_held(record)
    written = json.dumps(asyncio.run(_stored())) + _telemetry_text()
    assert all(value not in written for value in NEVER_STORED)

    icc_rail.visa.calls.clear()
    icc_rail.visa.issued = expiring_in(600)
    again = _pay(icc_rail)
    assert (again.status, again.exposure) == ("authorized", "HELD")
    assert icc_rail.visa.ops() == ["instruction", "credentials", "authorize", "confirm"]


def test_the_operators_probe_authorizes_only_with_a_credential_the_rail_would_use(keys, icc_env, monkeypatch, capsys):
    """The probe makes live sandbox calls from inside the Container App. It reads the credential
    as the rail does. Without ``--authorize`` it stops once it has said whether the credential
    could be used, and a plain answer is refused before any authorization."""
    from shopping_concierge.payments import icc_probe

    visa = FakeVisaAcceptance(keys)
    passkey = json.dumps({"data": FIDO_DATA, "id": FIDO_ID})

    class Vault:
        def __init__(self, url: str) -> None:
            self.url = url

        async def get(self, name: str) -> SecretValue | None:
            return SecretValue(passkey) if name == "icc-sandbox-assurance" else None

        async def aclose(self) -> None:
            return None

    async def load_vault(_vault) -> processor.Credentials:
        return _credentials(keys)

    async def nothing_to_close() -> None:
        return None

    real_client = processor.SandboxClient
    monkeypatch.setenv("AC_PAYMENT_KEY_VAULT_URL", "https://vault.example.net")
    psettings.reset_payment_settings()
    monkeypatch.setattr(icc_probe, "KeyVaultClient", Vault)
    monkeypatch.setattr(icc_probe, "close_credential", nothing_to_close)
    monkeypatch.setattr(processor, "load_vault", load_vault)
    monkeypatch.setattr(processor, "SandboxClient",
                        lambda creds, **options: real_client(creds, transport=httpx.MockTransport(visa), **options))

    def probe(*argv: str) -> tuple[int, list[dict]]:
        visa.calls.clear()
        code = icc_probe.main(list(argv))
        printed = capsys.readouterr().out
        assert all(value not in printed for value in NEVER_STORED)
        return code, [json.loads(line) for line in printed.splitlines() if line.strip()]

    code, lines = probe()
    assert code == 0 and visa.ops() == ["tokenize", "enroll", "instruction", "credentials"]
    read = next(line for line in lines if line.get("step") == "read_credential")
    assert (read["encrypted"], read["token_expiry_month_current_or_later"]) == (True, True)
    assert read["cryptogram_expires_in_s"] > 0
    assert lines[-1] == {"step": "use_credential", "ok": True}

    visa.modes["credentials"] = "plaintext"
    code, lines = probe("--authorize", "--confirm", "--reverse")
    assert code == 1 and visa.ops() == ["tokenize", "enroll", "instruction", "credentials"]
    assert lines[-1] == {"step": "use_credential", "ok": False, "code": "credential_unencrypted"}


def test_an_unknown_authorization_stays_unknown_and_is_never_confirmed(icc_rail):
    payer = icc_rail.bind()
    icc_rail.visa.modes["authorize"] = "timeout"
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.exposure) == ("unknown", "POSSIBLE")
    assert "confirm" not in icc_rail.visa.ops()
    assert asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))["state"] == "unknown"


ATTEMPT_REF = BUSINESS_REF + "-a1"
INSTRUMENT = "436E47AB97BF3130E063AF598E0AAB11"
INSTRUCTION = "1-5C8F26FA0C00e846a1c8"


def _processor_record() -> dict:
    """The processor's own record of this attempt's authorization, as search and details return it."""
    return {
        "id": "txn-a", "merchantId": "testmerchant", "status": "TRANSMITTED",
        "clientReferenceInformation": {"code": ATTEMPT_REF},
        "applicationInformation": {"reasonCode": "100", "applications": [
            {"name": "ics_auth", "rCode": "1", "reasonCode": "100", "rFlag": "SOK"}]},
        "orderInformation": {"amountDetails": {"totalAmount": "120.00", "currency": "USD", "authorizedAmount": "120.00"}},
    }


def test_an_unknown_authorization_settled_from_the_processors_records_is_confirmed_once(icc_rail):
    """The authorization's answer was lost. The ids its confirmation names were written with the
    authorization step, before it was sent. So once the processor's own records settle it as
    authorized, the confirmation Visa is owed is built from them and delivered once, with no new
    credential and no new authorization."""
    payer = icc_rail.bind()
    icc_rail.visa.modes["authorize"] = "timeout"
    assert (_pay(icc_rail).status, "confirm" in icc_rail.visa.ops()) == ("unknown", False)
    correlation = icc_rail.visa.body("instruction")["clientCorrelationId"]
    record = asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))
    assert record[ledger.ICC_REFERENCES] == {
        "instructionId": INSTRUCTION, "transactionReferenceId": ATTEMPT_REF, "clientCorrelationId": correlation,
        "instrumentIdentifierId": INSTRUMENT, "dynamicDataId": "5a9b006ee65a55ceb4a211e8ce13a501",
        "merchantName": MERCHANT}
    icc_rail.visa.modes.clear()
    icc_rail.visa.calls.clear()
    icc_rail.visa.search_hits = [_processor_record()]
    icc_rail.visa.transactions["txn-a"] = _processor_record()
    asyncio.run(_rebind(icc_rail, payer))
    settled = asyncio.run(icc_rail.provider.reconcile(BUSINESS_REF))
    assert settled == {"reconciled": True, "state": "authorized", "transactionId": "txn-a", "source": "search"}
    record = asyncio.run(ledger.read(BUSINESS_REF, payer.user_id))
    assert (record["state"], record["exposure"], record["report"]) == ("authorized", "HELD", "pending")
    delivered = asyncio.run(icc_rail.provider.deliver_owed_report(BUSINESS_REF))
    assert (delivered["delivered"], delivered["report"], delivered["remaining"]) == (True, "reported", 0)
    assert icc_rail.visa.ops() == ["search", "retrieve", "confirm"]
    assert icc_rail.visa.calls[-1]["path"] == f"/icc/v1/instructions/{INSTRUCTION}/confirmations"
    confirm = icc_rail.visa.body("confirm")
    (event,) = confirm["confirmationData"]
    assert confirm["clientCorrelationId"] == correlation
    assert confirm["paymentInformation"]["instrumentIdentifier"]["id"] == INSTRUMENT
    assert event["clientReferenceInformation"] == {"code": ATTEMPT_REF}
    assert (event["processorInformation"]["transactionStatus"], event["processorInformation"]["dynamicDataId"]) == (
        "APPROVED", "5a9b006ee65a55ceb4a211e8ce13a501")
    assert event["orderInformation"] == {"orderId": BUSINESS_REF, "orderStatus": "COMPLETED",
                                         "amountDetail": {"totalAmount": "120.00", "currency": "USD"}}
    again = asyncio.run(icc_rail.provider.deliver_owed_report(BUSINESS_REF))
    assert again["delivered"] is False and icc_rail.visa.ops() == ["search", "retrieve", "confirm"]


def test_a_confirmation_whose_delivery_is_uncertain_is_never_sent_again(icc_rail):
    payer = icc_rail.bind()
    icc_rail.visa.modes["confirm"] = "error"
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.references["report"]) == ("authorized", "report_unknown")
    icc_rail.visa.modes.clear()
    icc_rail.visa.calls.clear()
    asyncio.run(_rebind(icc_rail, payer))
    answer = asyncio.run(icc_rail.provider.deliver_owed_report(BUSINESS_REF))
    assert answer["delivered"] is False and answer["reason"] == "report_not_deliverable"
    assert icc_rail.visa.calls == []


async def _rebind(rail: IccRail, payer: principal.PaymentPrincipal) -> None:
    rail.bind(user=payer.user_id, session=payer.session_id, verified=payer.verified)


def test_a_confirmation_refused_before_execution_is_delivered_by_hand_once(icc_rail):
    payer = icc_rail.bind()
    icc_rail.visa.modes["confirm"] = "refuse"
    outcome = _pay(icc_rail)
    assert (outcome.status, outcome.references["report"]) == ("authorized", "not_reported")
    icc_rail.visa.modes.clear()
    icc_rail.visa.calls.clear()
    asyncio.run(_rebind(icc_rail, payer))
    answer = asyncio.run(icc_rail.provider.deliver_owed_report(BUSINESS_REF))
    assert (answer["delivered"], answer["report"], answer["remaining"]) == (True, "reported", 0)
    assert icc_rail.visa.ops() == ["confirm"]
    assert icc_rail.visa.body("confirm")["confirmationData"][0]["processorInformation"]["transactionStatus"] == "APPROVED"
    again = asyncio.run(icc_rail.provider.deliver_owed_report(BUSINESS_REF))
    assert again["delivered"] is False and icc_rail.visa.ops() == ["confirm"]


def test_a_paid_purchase_is_not_paid_again(icc_rail):
    icc_rail.bind()
    assert _pay(icc_rail).status == "authorized"
    icc_rail.visa.calls.clear()
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(icc_rail.provider.preflight(_purchase()))
    assert refused.value.code == "payment_already_authorized"
    repeat = asyncio.run(icc_rail.provider.execute(_purchase()))
    assert (repeat.status, repeat.exposure, repeat.new_attempt, repeat.committed) == ("authorized", "HELD", False, False)
    assert icc_rail.visa.calls == []


def test_the_authorization_is_reversed_on_the_processors_word(icc_rail):
    payer = icc_rail.bind()
    assert _pay(icc_rail).status == "authorized"
    asyncio.run(_rebind(icc_rail, payer))
    result = asyncio.run(icc_rail.provider.reverse(BUSINESS_REF))
    assert result.get("state") == "reversed", result
    assert icc_rail.visa.ops()[-1] == "reverse"


# --------------------------------------------------------------------------------
# Who may pay, and what must be in place first
# --------------------------------------------------------------------------------

def test_a_demo_identity_pays_here_only_under_a_sandbox_owner(icc_rail):
    payer = icc_rail.bind(verified=False)
    assert payer.refusal() == "payment_identity_not_verified"
    outcome = _pay(icc_rail)
    assert outcome.status == "authorized"
    record = asyncio.run(ledger.read(BUSINESS_REF, USER))
    assert (record["owner"]["tenant"], record["owner"]["org"], record["owner"]["user"], record["owner"]["session"]) == (
        "sandbox-demo", "icc-sandbox", USER, SESSION)


def test_a_purchase_outside_a_bound_conversation_cannot_pay(icc_rail):
    icc_rail.bind(session="anon-1")
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(icc_rail.provider.preflight(_purchase()))
    assert refused.value.code == "payment_session_unbound"
    telemetry.bind_session("conv-other", USER)
    principal.bind(_identity(), SESSION)
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(icc_rail.provider.preflight(_purchase()))
    assert refused.value.code == "payment_session_mismatch"
    assert icc_rail.visa.calls == []


@pytest.mark.parametrize(("options", "code", "missing"), [
    ({"assurance": False}, "payment_assurance_required", ["icc-sandbox-assurance"]),
    ({"card": False}, "payment_prerequisite_missing", ["icc-sandbox-test-card"]),
    ({"encryption": False}, "payment_prerequisite_missing", ["request_encryption_certificate"]),
])
def test_a_missing_prerequisite_refuses_before_the_approval_is_used(keys, icc_env, options, code, missing):
    rail = IccRail(keys, **options)
    rail.bind()
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(rail.provider.preflight(_purchase()))
    assert (refused.value.code, refused.value.extra.get("missing")) == (code, missing)
    assert rail.visa.calls == []


def test_the_test_card_comes_from_its_own_secret_when_the_credential_file_has_none(keys, icc_env):
    rail = IccRail(keys, card=False, card_secret=True)
    rail.bind()
    assert _pay(rail).status == "authorized"
    assert rail.visa.body("tokenize")["tokenInformation"]["instrumentIdentifier"]["card"] == {
        "number": SECRET_CARD, "expirationMonth": "12", "expirationYear": "2026"}
    written = json.dumps(asyncio.run(_stored())) + _telemetry_text()
    assert SECRET_CARD not in written


def test_the_hourly_limit_refuses_before_anything_is_sent(keys, icc_env, monkeypatch):
    monkeypatch.setenv("AC_ICC_MAX_PURCHASES_PER_HOUR", "1")
    psettings.reset_payment_settings()
    rail = IccRail(keys)
    rail.bind()
    assert _pay(rail).status == "authorized"
    rail.visa.calls.clear()
    with pytest.raises(provider.PaymentRefusal) as refused:
        asyncio.run(rail.provider.preflight(_purchase(ref="ord-fedcba9876543210fedcba98", hold="cnf-2")))
    assert refused.value.code == "payment_sandbox_rate_limited"
    assert rail.visa.calls == []
    rail.offset = 3601.0
    assert _pay(rail, _purchase(ref="ord-fedcba9876543210fedcba98", hold="cnf-2")).status == "authorized"


def test_readiness_names_the_icc_prerequisites_without_values(icc_env, monkeypatch):
    monkeypatch.setenv("AC_PAYMENT_KEY_VAULT_URL", "https://ac-test-kv.vault.azure.net/")
    psettings.reset_payment_settings()
    block = readiness.summary()["visa_icc"]
    assert block["selected"] is True and block["implemented"] is True
    assert (block["passkey"], block["card"], block["capture"]) == ("sandbox_test_value", "sandbox_test_card", False)
    assert [p["name"] for p in block["prerequisites"]] == [
        "key_vault", "processor_credentials", "request_encryption_certificate", "sandbox_test_card",
        "sandbox_passkey_value", "merchant_url"]
    assert block["ready"] is False and "processor_credentials" in block["blocked_by"]
    readiness._observed = {
        "vault_url": "https://ac-test-kv.vault.azure.net/", "observed_at": "2026-11-11T05:00:00+00:00",
        "vault": {"reachable": True, "processor_secrets_present": list(processor.VAULT_SECRETS)},
        "processor": {"loads": True, "request_encryption": True, "test_card": True},
        "icc_assurance": {"present": True, "valid": True},
    }
    try:
        observed = readiness.summary()["visa_icc"]
        assert observed["ready"] is True and observed["blocked_by"] == []
        assert observed["observed_at"] == "2026-11-11T05:00:00+00:00"
    finally:
        readiness.reset_observed()
