"""Visa Intelligent Commerce Connect (ICC): Visa's agentic tokens through Visa Acceptance's APIs.

ICC is reached through REST APIs on the same Visa Acceptance (Cybersource) platform the
processor leg already uses, signed with the same Business Center keys. This module is the
wire for it: what each request carries, how it is encrypted, and
how each answer is read. What is sent when, and what an answer means for money, is
:class:`provider.IccSandboxProvider`'s.

Every request is signed (the processor client's JWT) and its body encrypted to Visa
Acceptance's request-encryption certificate, which travels in the signing bundle; every
answer is read with the response key. Test hosts only (:data:`processor.SANDBOX_HOSTS`).

For one purchase, after the customer approved its exact total:

1. **Card** — the sandbox test card from the vault, made an instrument identifier by TMS
   (``POST /tms/v2/tokenize``, an ``enrollable card``). No card number comes from a person, a
   page or the model.
2. **Passkey** — the consumer's Visa Payment Passkey result. This build uses Visa's sandbox
   test assurance value, which the sandbox accepts for testing only. It is
   kept in the vault, never in code, and every payment it backs says so.
3. **Enroll** — ``POST /icc/v1/tokens``: the instrument identifier, with that assurance.
4. **Purchase intent** — ``POST /icc/v1/instructions``: one mandate whose limit is the
   approved total and whose expiry is minutes away.
5. **Credential** — ``POST /icc/v1/instructions/{id}/credentials``: a signed payload with the
   network token and its cryptogram, read here — only from an answer encrypted to our response
   key, and only while neither has expired — and held in memory for one authorization.
6. **Confirmation** — ``POST /icc/v1/instructions/{id}/confirmations``: the processor's
   actual answer, never an assumed approval.

The device data on enrollment and intent is Visa's sample device profile: the payment runs on
the server after the customer approved, with no cardholder device in the request. A
production integration takes it from the customer's browser, with Visa's passkey frame.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import processor
from .jose import JoseError, b64url_decode
from .secret import SecretValue

TMS_TOKENIZE = "/tms/v2/tokenize"
ICC_TOKENS = "/icc/v1/tokens"
ICC_INSTRUCTIONS = "/icc/v1/instructions"
#: What Visa's answers are asked for in. TMS answers in HAL; ICC in plain JSON.
ACCEPT = "application/json"

#: What an id returned by TMS or ICC may look like before it goes into a path or a request.
_ID = re.compile(r"[A-Za-z0-9-]{1,128}")
#: A provider reason code: capitals, digits and underscores. Anything else is not repeated.
_REASON = re.compile(r"[A-Z][A-Z0-9_]{0,63}")

#: The outcome of one call, in the words the ledger uses for a step.
SUCCEEDED = "succeeded"
NOT_EXECUTED = "not_executed"
UNKNOWN = "unknown"

#: Answers that prove a request was refused and not carried out. A 2xx was carried out;
#: anything else answered — a 5xx, 408 or 429 — may or may not have been.
_REFUSED = frozenset({400, 401, 403, 404, 405, 406, 409, 415, 422})

#: Credential retrieval answers that say nothing was issued yet.
_PENDING = frozenset({"PENDING", "PENDING_CARDHOLDER_AUTHENTICATION"})

#: Visa's sample device profile, from its ICC agent skill. See the module docstring.
SANDBOX_DEVICE = {
    "userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko)",
    "country": "US",
    "deviceData": {"type": "Desktop", "brand": "Apple", "manufacturer": "Apple", "model": "Macintosh"},
    "ipAddress": "10.128.1.2",
}
#: Sandbox contact details for enrollment, from Visa's sample: a 555 number, an example.com address.
SANDBOX_PHONE = "5551234567"


class IccError(Exception):
    """An ICC answer that cannot be used. ``code`` names why; the message never holds a value."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def safe_id(value: Any) -> str:
    """``value`` if it is shaped like a TMS or ICC id, else ``""``."""
    return value if isinstance(value, str) and _ID.fullmatch(value) else ""


def outcome(answer: processor.ProviderAnswer) -> str:
    """What the wire proves about one call: carried out, refused, or not known."""
    if answer.delivery == processor.NOT_SENT:
        return NOT_EXECUTED
    if answer.delivery != processor.ANSWERED or answer.status is None:
        return UNKNOWN
    if 200 <= answer.status < 300:
        return SUCCEEDED if answer.error is None and isinstance(answer.body, dict) else UNKNOWN
    return NOT_EXECUTED if answer.status in _REFUSED else UNKNOWN


def reason(answer: processor.ProviderAnswer) -> str:
    """The provider's reason code from an answer, if it gave one in the expected form."""
    body = answer.body if isinstance(answer.body, dict) else {}
    nested = body.get("error") if isinstance(body.get("error"), dict) else {}
    for key, source in (("reason", body), ("errorCode", body), ("errorType", body), ("reason", nested)):
        value = source.get(key)
        if isinstance(value, str) and _REASON.fullmatch(value):
            return value
    errors = body.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        value = errors[0].get("type") or errors[0].get("reason")
        if isinstance(value, str) and _REASON.fullmatch(value):
            return value
    return ""


def error_text(answer: processor.ProviderAnswer) -> str:
    """The provider's own words for a refusal — reason and message — for the record and the
    logs. Bounded, and with any long run of digits masked in case one echoes a number."""
    body = answer.body if isinstance(answer.body, dict) else {}
    parts: list[Any] = []
    if isinstance(body.get("error"), dict):
        parts = [body["error"].get("reason"), body["error"].get("message")]
    elif isinstance(body.get("errors"), list) and body["errors"] and isinstance(body["errors"][0], dict):
        parts = [body["errors"][0].get("type"), body["errors"][0].get("message")]
    elif isinstance(body.get("message"), str):
        parts = [body.get("reason"), body.get("message")]
    text = " — ".join(str(p) for p in parts if isinstance(p, str) and p)
    return re.sub(r"\d{12,}", "[digits]", text)[:200]


async def call(client: processor.SandboxClient, operation: str, path: str, payload: dict[str, Any]) -> processor.ProviderAnswer:
    """One encrypted ICC or TMS request. Nothing here retries."""
    return await client.call(operation, "POST", path, payload, request_mle=True, response_mle=True, accept=ACCEPT)


# -- what the vault provides ----------------------------------------------------------

@dataclass(frozen=True)
class SandboxCard:
    """Visa Acceptance's sandbox test card, from the credential file. Never a customer's."""

    number: SecretValue = field(repr=False)
    month: str
    year: str
    security_code: SecretValue | None = field(default=None, repr=False)

    @property
    def last4(self) -> str:
        return self.number.reveal()[-4:]


_EXPIRY = (
    re.compile(r"^(?P<m>\d{1,2})\s*[/-]\s*(?P<y>\d{4}|\d{2})$"),
    re.compile(r"^(?P<y>\d{4})\s*-\s*(?P<m>\d{1,2})$"),
    re.compile(r"^(?P<m>\d{2})(?P<y>\d{2})$"),
)


def sandbox_card(creds: processor.Credentials) -> SandboxCard | None:
    """The sandbox test card from the credential file, or ``None`` if it is absent or malformed."""
    return _card(creds.sandbox.get("CYBERSOURCE_SANDBOX_TEST_CARD_NUMBER"),
                 creds.sandbox.get("CYBERSOURCE_SANDBOX_TEST_CARD_EXPIRY"),
                 creds.sandbox.get("CYBERSOURCE_SANDBOX_TEST_CARD_CVV"))


def sandbox_card_from_secret(raw: SecretValue | None) -> SandboxCard | None:
    """The sandbox test card from its own vault secret — JSON with ``number``, ``expiry`` and,
    optionally, ``cvv`` — or ``None``. One of the test cards Visa Acceptance publishes for
    network-token provisioning, never a customer's."""
    if not raw:
        return None
    try:
        doc = json.loads(raw.reveal())
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or not all(isinstance(doc.get(k), str) for k in ("number", "expiry")):
        return None
    cvv = doc.get("cvv")
    return _card(SecretValue(doc["number"]), SecretValue(doc["expiry"]),
                 SecretValue(cvv) if isinstance(cvv, str) and cvv else None)


def _card(number: SecretValue | None, expiry: SecretValue | None, cvv: SecretValue | None) -> SandboxCard | None:
    if not number or not expiry:
        return None
    digits = re.sub(r"[\s-]", "", number.reveal())
    if not re.fullmatch(r"\d{13,19}", digits):
        return None
    for pattern in _EXPIRY:
        match = pattern.fullmatch(expiry.reveal().strip())
        if match:
            month, year = int(match["m"]), match["y"]
            if not 1 <= month <= 12:
                return None
            year = year if len(year) == 4 else "20" + year
            code = cvv if cvv and re.fullmatch(r"\d{3,4}", cvv.reveal().strip()) else None
            return SandboxCard(SecretValue(digits), f"{month:02d}", year, code)
    return None


@dataclass(frozen=True)
class Assurance:
    """A Visa Payment Passkey result, as ICC takes it. ``source`` says what produced it."""

    data: SecretValue = field(repr=False)
    identifier: str
    source: str
    provider: str = "VISA_PAYMENT_PASSKEY"

    def entry(self, *, now: int) -> dict[str, Any]:
        """One ``assuranceData`` entry, as Visa's skill sends it on enrollment and intent."""
        return {
            "verificationType": "DEVICE",
            "verificationEntity": "10",
            "verificationEvents": ["01", "02"],
            "verificationMethod": "02",
            "verificationResults": "01",
            "verificationTimestamp": str(int(now)),
            "authenticationContext": {"action": "AUTHENTICATE"},
            "authenticatedIdentities": {"data": self.data.reveal(), "provider": self.provider, "id": self.identifier},
        }


#: What :attr:`Assurance.source` says of Visa's sandbox test value.
SANDBOX_ASSURANCE = "sandbox_test_value"


def sandbox_assurance(raw: SecretValue | None) -> Assurance | None:
    """Visa's sandbox test assurance value from its vault secret: JSON with the FIDO data and
    its identifier. ``None`` when absent or malformed."""
    if not raw:
        return None
    try:
        doc = json.loads(raw.reveal())
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict):
        return None
    data = doc.get("data") or doc.get("fidoBlob")
    identifier = doc.get("id") or doc.get("identifier")
    if not isinstance(data, str) or not re.fullmatch(r"[A-Za-z0-9_\-+/=]{32,8192}", data):
        return None
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", identifier):
        return None
    return Assurance(SecretValue(data), identifier, SANDBOX_ASSURANCE)


# -- requests -------------------------------------------------------------------------

def device_information(client_device_id: str, *, application: str, fingerprint_session: str = "") -> dict[str, Any]:
    device = dict(SANDBOX_DEVICE)
    return {
        "userAgent": base64.b64encode(str(device.pop("userAgent")).encode("utf-8")).decode("ascii"),
        "applicationName": (application or "Agent")[:50],
        "fingerprintSessionId": fingerprint_session or "ALLOW_ME",
        **device,
        "clientDeviceId": client_device_id,
    }


def tokenize_request(card: SandboxCard) -> dict[str, Any]:
    """Create the card's instrument identifier, asking TMS to provision a network token for it
    (an ``enrollable card``): the direct card capture Visa Acceptance documents for ICC."""
    return {
        "processingInformation": {"actionList": ["TOKEN_CREATE"], "actionTokenTypes": ["instrumentIdentifier"]},
        "tokenInformation": {"instrumentIdentifier": {"type": "enrollable card", "card": {
            "number": card.number.reveal(), "expirationMonth": card.month, "expirationYear": card.year}}},
    }


def enrollment_request(
    *, correlation: str, device: dict[str, Any], consumer: str, instrument: str, assurance: Assurance, now: int,
) -> dict[str, Any]:
    return {
        "clientCorrelationId": correlation,
        "deviceInformation": device,
        "buyerInformation": {"merchantCustomerId": consumer, "language": "en"},
        "billTo": {"countryCallingCode": "1", "phoneNumber": SANDBOX_PHONE, "country": "US"},
        "consumerIdentity": {"identityType": "EMAIL_ADDRESS", "identityValue": f"{consumer}@example.com"},
        "paymentInformation": {"customer": {"id": ""}, "instrumentIdentifier": {"id": instrument}},
        "enrollmentReferenceData": {"enrollmentReferenceType": "TOKEN_REFERENCE_ID",
                                    "enrollmentReferenceProvider": "VTS"},
        "assuranceData": [assurance.entry(now=now)],
    }


def instruction_request(
    *, correlation: str, device: dict[str, Any], consumer: str, instrument: str, assurance: Assurance,
    mandate_id: str, amount: str, currency: str, expires_at: int, description: str, now: int,
) -> dict[str, Any]:
    return {
        "clientCorrelationId": correlation,
        "paymentInformation": {"instrumentIdentifier": {"id": instrument}},
        "buyerInformation": {"merchantCustomerId": consumer, "language": "en"},
        "deviceInformation": device,
        "mandates": [{
            "mandateId": mandate_id,
            "declineThreshold": {"amount": amount, "currencyCode": currency},
            "effectiveUntilTime": str(int(expires_at)),
            "description": (description or "Agent purchase")[:100],
        }],
        "assuranceData": [assurance.entry(now=now)],
    }


def credentials_request(
    *, correlation: str, instrument: str, reference: str, mandate_id: str, amount: str, currency: str,
    merchant: dict[str, str], cryptogram_type: str, mandate: bool = True, cryptogram: bool = True,
    empty_ids: bool = True,
) -> dict[str, Any]:
    """The credential request. The defaults are the shape the ICC sandbox accepts; the
    switches drop the parts Visa's own skill does not send, for an operator comparing the two."""
    descriptor = {"country": merchant.get("country") or "US"}
    if merchant.get("url"):
        descriptor["url"] = merchant["url"]
    payment: dict[str, Any] = {"instrumentIdentifier": {"id": instrument}}
    if empty_ids:
        payment = {"customer": {"id": ""}, "paymentInstrument": {"id": ""}, **payment}
    data: dict[str, Any] = {"clientReferenceInformation": {"code": reference}}
    if mandate:
        data["mandateReferenceData"] = [{"mandateId": mandate_id}]
    data["type"] = "PURCHASE"
    data["orderInformation"] = {"amountDetail": {"totalAmount": amount, "currency": currency}}
    data["merchantInformation"] = {"merchantName": merchant.get("name") or "Merchant", "merchantDescriptor": descriptor}
    if cryptogram:
        data["paymentOptions"] = {"dynamicDataType": cryptogram_type}
    return {"clientCorrelationId": correlation, "paymentInformation": payment, "transactionData": [data]}


#: The report inputs a confirmation cannot be built without.
CONFIRMATION_REQUIRED = ("instructionId", "transactionReferenceId", "transactionStatus", "amount", "currency",
                         "orderId", "orderStatus", "merchantName", "processedAt", "instrumentIdentifierId",
                         "clientCorrelationId")


def confirmation_request(inputs: dict[str, str]) -> dict[str, Any]:
    """The confirmation, built only from the allowlisted report inputs kept with the money."""
    missing = [name for name in CONFIRMATION_REQUIRED if not inputs.get(name)]
    if missing:
        raise IccError("report_inputs_incomplete", "missing report inputs: " + ", ".join(missing))
    processor_info: dict[str, Any] = {
        "transactionType": "PURCHASE",
        "transactionStatus": inputs["transactionStatus"],
        "transactionTimestamp": inputs["processedAt"],
    }
    if inputs.get("dynamicDataId"):
        processor_info["dynamicDataId"] = inputs["dynamicDataId"]
    return {
        "clientCorrelationId": inputs["clientCorrelationId"],
        "paymentInformation": {"customer": {"id": ""},
                               "instrumentIdentifier": {"id": inputs["instrumentIdentifierId"]}},
        "confirmationData": [{
            "clientReferenceInformation": {"code": inputs["transactionReferenceId"]},
            "orderInformation": {
                "orderId": inputs["orderId"], "orderStatus": inputs["orderStatus"],
                "amountDetail": {"totalAmount": inputs["amount"], "currency": inputs["currency"]},
            },
            "merchantInformation": {"merchantName": inputs["merchantName"]},
            "processorInformation": processor_info,
        }],
    }


def instruction_path(instruction_id: str, leaf: str) -> str:
    if not safe_id(instruction_id) or leaf not in ("credentials", "confirmations", "cancel"):
        raise IccError("instruction_id_invalid", "not an instruction id this build sends in a path")
    return f"{ICC_INSTRUCTIONS}/{instruction_id}/{leaf}"


# -- answers --------------------------------------------------------------------------

def tokenized_card(body: Any) -> tuple[str, str]:
    """``(tokenized card id, instrument identifier id)`` from a TMS answer, or :class:`IccError`.

    The instrument identifier is what ICC enrolls and is required. The tokenized card — the
    network token TMS provisions beside it — is what Visa's passkey calls take; it may be
    refused (``UNPROVISIONED``) without stopping ICC, and is then ``""``.
    """
    if not isinstance(body, dict):
        raise IccError("tokenize_answer_unreadable", "the tokenization answer is not an object")
    card = instrument = ""
    for entry in body.get("responses") or []:
        if not isinstance(entry, dict):
            continue
        ok = isinstance(entry.get("httpStatus"), int) and 200 <= entry["httpStatus"] < 300
        if entry.get("resource") == "instrumentIdentifier" and ok:
            instrument = safe_id(entry.get("id"))
        elif entry.get("resource") == "tokenizedCard" and ok:
            card = safe_id(entry.get("id"))
    if not instrument:
        raise IccError("tokenize_answer_incomplete", "the tokenization answer has no instrument identifier")
    return card, instrument


def answer_status(body: Any) -> str:
    """The ``status`` word of an ICC answer, upper-cased, or ``""``."""
    status = body.get("status") if isinstance(body, dict) else None
    return status.strip().upper() if isinstance(status, str) else ""


def instruction_id(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    return safe_id(body.get("instructionId") or body.get("id"))


@dataclass(frozen=True)
class IssuedCredential:
    """What a credential retrieval issued: the token and cryptogram, and the ids that name them."""

    credential: processor.NetworkCredential = field(repr=False)
    cryptogram_type: str
    dynamic_data_id: str
    transaction_reference_id: str
    #: When the cryptogram stops being valid (``dynamicDataExpiration``), in epoch seconds, or
    #: ``None`` when Visa did not say.
    expires_at: int | None = None
    #: Whether the signed payload's signature was checked against a key we trust. It is not:
    #: Visa has not named that key (docs/13, not published). The answer itself must arrive encrypted to our
    #: response key (:func:`credential_answer`), over TLS from Visa Acceptance's test host.
    signature: str = "not_verified"


def _signed_payload(body: dict[str, Any]) -> str:
    candidates: list[Any] = [body.get("signedPayload")]
    data = body.get("transactionData")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        candidates.append(data[0].get("signedPayload"))
    for value in candidates:
        if isinstance(value, str) and value.count(".") == 2:
            return value
    return ""


def _jws_payload(token: str) -> dict[str, Any]:
    parts = token.split(".")
    try:
        payload = json.loads(b64url_decode(parts[1]))
    except (JoseError, ValueError, RecursionError, IndexError, UnicodeDecodeError):
        raise IccError("credential_unreadable", "the signed payload could not be decoded") from None
    if not isinstance(payload, dict):
        raise IccError("credential_unreadable", "the signed payload is not an object")
    return payload


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else (str(value) if isinstance(value, int) else "")


#: A credential's own expiry: epoch seconds, as the ICC sandbox returns it
#: (``"1770507324"``), or epoch milliseconds, as transaction reference ids carry time.
_EPOCH_SECONDS = re.compile(r"\d{9,10}")
_EPOCH_MILLISECONDS = re.compile(r"\d{13}")


def _expiry(value: Any) -> int | None:
    """``dynamicDataExpiration`` in epoch seconds; ``None`` when absent; :class:`IccError` when
    present and not a time."""
    if value is None or value == "":
        return None
    text = "" if isinstance(value, bool) else _text(value)
    if _EPOCH_SECONDS.fullmatch(text):
        return int(text)
    if _EPOCH_MILLISECONDS.fullmatch(text):
        return int(text) // 1000
    raise IccError("credential_format_unexpected", "the credential's expiry is not a time")


def issued_credential(body: Any) -> IssuedCredential:
    """The network token and cryptogram from a credential retrieval answer, or :class:`IccError`.

    Read from the shape the ICC sandbox returns: ``dynamicData[0]`` with the cryptogram
    (``dynamicDataValue``), its expiry (``dynamicDataExpiration``) and a ``token`` holding the
    network token and its expiry month and year. Anything else is refused rather than guessed
    at. Whether it may be used now is :func:`credential_answer`'s question.
    """
    if not isinstance(body, dict):
        raise IccError("credential_unreadable", "the credential answer is not an object")
    status = answer_status(body)
    if status in _PENDING:
        raise IccError("credential_pending", "Visa has not issued the credential yet")
    token = _signed_payload(body)
    if not token:
        raise IccError("credential_missing", "the credential answer has no signed payload")
    payload = _jws_payload(token)
    entries = payload.get("dynamicData")
    entry = entries[0] if isinstance(entries, list) and entries and isinstance(entries[0], dict) else None
    if entry is None:
        raise IccError("credential_format_unexpected", "the signed payload has no dynamic data")
    tok = entry.get("token") if isinstance(entry.get("token"), dict) else {}
    number = re.sub(r"\s", "", _text(tok.get("paymentToken")))
    month, year = _text(tok.get("tokenExpirationMonth")), _text(tok.get("tokenExpirationYear"))
    cryptogram = _text(entry.get("dynamicDataValue"))
    if (not re.fullmatch(r"\d{13,19}", number) or not re.fullmatch(r"\d{1,2}", month) or not 1 <= int(month) <= 12
            or not re.fullmatch(r"\d{2}|\d{4}", year)):
        raise IccError("credential_format_unexpected", "the signed payload's token is not a card number and expiry")
    if not cryptogram:
        raise IccError("credential_format_unexpected", "the signed payload carries no cryptogram")
    year = year if len(year) == 4 else "20" + year
    return IssuedCredential(
        credential=processor.NetworkCredential(SecretValue(number), f"{int(month):02d}", year, SecretValue(cryptogram)),
        cryptogram_type=_text(entry.get("dynamicDataType")).upper()[:8],
        dynamic_data_id=safe_id(entry.get("dynamicDataId")),
        transaction_reference_id=safe_id(entry.get("transactionReferenceId")),
        expires_at=_expiry(entry.get("dynamicDataExpiration")),
    )


def credential_answer(answer: processor.ProviderAnswer, *, now: float) -> IssuedCredential:
    """The credential from a credential retrieval that succeeded, only if it may be used at ``now``.

    The request asked for its answer encrypted to our response key (``v-c-response-mle-kid``),
    and Visa Acceptance answers that way. A plain answer is not the answer that was asked for,
    so no credential is read from it (``credential_unencrypted``). Encryption to our key does
    not prove who sent an answer — the key behind the signed payload is still unknown
    (docs/13, not published) — but a plain answer fails even that. Only a credential is refused this way: a
    refusal's own words are still read from a plain answer (:func:`error_text`).

    A credential whose cryptogram has expired (``dynamicDataExpiration`` at or before ``now``)
    or whose network token's expiry month has passed is not used either
    (``credential_expired``). No allowance for clock skew is made up.
    The same rule is applied again immediately before the authorization is sent
    (:func:`expiry_problem`), because recording that step takes time.
    """
    if not answer.encrypted:
        raise IccError("credential_unencrypted", "the credential answer was not encrypted to our response key")
    issued = issued_credential(answer.body)
    problem = expiry_problem(issued, now=now)
    if problem:
        raise IccError("credential_expired", problem)
    return issued


def expiry_problem(issued: IssuedCredential, *, now: float) -> str:
    """Why ``issued`` may not be used at ``now``, or ``""``: its cryptogram's expiry has come, or its
    network token's expiry month has passed."""
    if issued.expires_at is not None and issued.expires_at <= now:
        return "the credential's cryptogram had expired"
    today = datetime.fromtimestamp(now, timezone.utc)
    token = issued.credential
    if (int(token.expiration_year), int(token.expiration_month)) < (today.year, today.month):
        return "the network token had expired"
    return ""


def describe_shape(value: Any, depth: int = 0) -> Any:
    """The keys and value types of an answer, never its values. For diagnostics only."""
    if depth > 6:
        return "..."
    if isinstance(value, dict):
        return {k: describe_shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [describe_shape(value[0], depth + 1)] if value else []
    return type(value).__name__
