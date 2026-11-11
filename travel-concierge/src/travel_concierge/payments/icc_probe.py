"""An operator's diagnostic for the ICC sandbox: one sandbox purchase's calls, and what came back.

Run where the deployment's identity can read the vault (inside the Container App)::

    python -m <package>.payments.icc_probe [--amount 1.00] [--authorize] [--confirm] [--reverse]

For each call it prints one JSON line: the operation, HTTP status, delivery, correlation id,
reason code, the answer's ``status`` word and the answer's *shape* — keys and value types,
never values. Card numbers, tokens, cryptograms and the passkey value are never printed.
Sandbox hosts only, like everything in this package. Nothing is authorized without
``--authorize``, and then only with a credential the rail itself would use (encrypted to our
response key and unexpired: :func:`.icc.credential_answer`); an authorization is released with
``--reverse``; ``--confirm`` reports the processor's actual answer to Visa. Without
``--authorize`` it stops after the credential, so whether the sandbox's credential passes the
rail's checks can be seen without authorizing anything. It writes nothing to the application's store.

``--replace OLD=NEW`` edits the sandbox passkey value in memory before it is sent, for an
operator checking a transcription of Visa's published value; neither side is printed.
``--test-card NUMBER:MM/YY:CVV`` uses another of Visa Acceptance's published test cards.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from decimal import Decimal
from typing import Any

from . import icc, processor
from .keyvault import KeyVaultClient, close_credential
from .secret import SecretValue
from .settings import payment_settings


def _line(**fields: Any) -> None:
    print(json.dumps(fields, separators=(",", ":"), default=str), flush=True)


def _report(op: str, answer: processor.ProviderAnswer) -> str:
    outcome = icc.outcome(answer)
    _line(op=op, outcome=outcome, http=answer.status, delivery=answer.delivery, correlation=answer.correlation_id,
          reason=icc.reason(answer), error_text=icc.error_text(answer), status=icc.answer_status(answer.body),
          encrypted=answer.encrypted, error=answer.error, shape=icc.describe_shape(answer.body))
    return outcome


async def run(args: argparse.Namespace) -> int:
    ps = payment_settings()
    if not ps.key_vault_url:
        _line(error="AC_PAYMENT_KEY_VAULT_URL is not set")
        return 2
    vault = KeyVaultClient(ps.key_vault_url)
    try:
        creds = await processor.load_vault(vault)
        raw = await vault.get(ps.icc_assurance_secret)
        raw_card = await vault.get(ps.icc_test_card_secret)
    finally:
        await vault.aclose()
        await close_credential()
    if args.host:
        if args.host not in processor.SANDBOX_HOSTS:
            _line(error="--host is not a sandbox host")
            return 2
        from dataclasses import replace

        creds = replace(creds, host=args.host)
    card = icc.sandbox_card(creds) or icc.sandbox_card_from_secret(raw_card)
    if args.test_card:
        number, _, rest = args.test_card.partition(":")
        expiry, _, cvv = rest.partition(":")
        card = icc.sandbox_card_from_secret(SecretValue(json.dumps({"number": number, "expiry": expiry, "cvv": cvv})))
    assurance = icc.sandbox_assurance(raw)
    if assurance and args.replace:
        data = assurance.data.reveal()
        for edit in args.replace:
            old, _, new = edit.partition("=")
            data = data.replace(old, new)
        assurance = icc.Assurance(SecretValue(data), assurance.identifier, assurance.source)
    merchant_url = args.merchant_url or ps.merchant_url
    _line(step="setup", host=creds.host, request_encryption=creds.request_encryption_key is not None,
          test_card=bool(card), card_last4=card.last4 if card else "", passkey_value=bool(assurance),
          merchant_url=merchant_url)
    if not card or not assurance or creds.request_encryption_key is None or not merchant_url:
        return 2
    client = processor.SandboxClient(creds, timeout_s=ps.call_timeout_s)
    try:
        correlation = str(uuid.uuid4())
        device = icc.device_information(correlation, application="ICC sandbox probe")
        consumer = "cust-probe-" + uuid.uuid4().hex[:12]
        answer = await icc.call(client, "tokenize", icc.TMS_TOKENIZE, icc.tokenize_request(card))
        if _report("tokenize", answer) != icc.SUCCEEDED:
            return 1
        _, instrument = icc.tokenized_card(answer.body)
        now = int(time.time())
        answer = await icc.call(client, "enroll", icc.ICC_TOKENS, icc.enrollment_request(
            correlation=correlation, device=device, consumer=consumer, instrument=instrument,
            assurance=assurance, now=now))
        if _report("enroll", answer) != icc.SUCCEEDED:
            return 1
        reference = f"probe-{uuid.uuid4().hex[:10]}-a1"
        mandate = f"mdt-{reference}"
        amount = Decimal(args.amount).quantize(Decimal("0.01"))
        answer = await icc.call(client, "instruction", icc.ICC_INSTRUCTIONS, icc.instruction_request(
            correlation=correlation, device=device, consumer=consumer, instrument=instrument, assurance=assurance,
            mandate_id=mandate, amount=str(amount), currency="USD", expires_at=now + 600,
            description="ICC sandbox probe", now=now))
        if _report("instruction", answer) != icc.SUCCEEDED:
            return 1
        instruction = icc.instruction_id(answer.body)
        merchant = {"name": ps.merchant_name or "ICC sandbox probe", "url": merchant_url,
                    "country": ps.merchant_country}
        shapes = [("default", {})]
        if args.try_shapes:
            shapes += [("no_empty_ids", {"empty_ids": False}),
                       ("no_empty_ids_no_cryptogram_type", {"empty_ids": False, "cryptogram": False}),
                       ("no_empty_ids_no_mandate", {"empty_ids": False, "mandate": False}),
                       ("skill", {"empty_ids": False, "mandate": False, "cryptogram": False})]
        for shape, switches in shapes:
            answer = await icc.call(client, "credentials", icc.instruction_path(instruction, "credentials"),
                                    icc.credentials_request(correlation=correlation, instrument=instrument,
                                                            reference=reference, mandate_id=mandate, amount=str(amount),
                                                            currency="USD", merchant=merchant,
                                                            cryptogram_type=ps.icc_cryptogram_type, **switches))
            _line(step="credential_shape", shape=shape)
            if _report("credentials", answer) == icc.SUCCEEDED:
                break
        else:
            return 1
        token = icc._signed_payload(answer.body) if isinstance(answer.body, dict) else ""
        if token:
            parts = token.split(".")
            try:
                header = json.loads(icc.b64url_decode(parts[0]))
            except Exception:  # noqa: BLE001 - a diagnostic
                header = None
            _line(step="signed_payload", header_keys=sorted(header) if isinstance(header, dict) else None,
                  alg=header.get("alg") if isinstance(header, dict) else None,
                  payload_shape=icc.describe_shape(icc._jws_payload(token)))
        try:
            issued = icc.issued_credential(answer.body)
        except icc.IccError as exc:
            _line(step="read_credential", ok=False, code=exc.code)
            return 1
        now = time.time()
        cred = issued.credential
        # How long the cryptogram and the token have left, never their values: what the rail's own
        # check (icc.credential_answer) decides from, so an operator can see why it refuses.
        _line(step="read_credential", ok=True, cryptogram_type=issued.cryptogram_type,
              dynamic_data_id=bool(issued.dynamic_data_id), token_last4=cred.number.reveal()[-4:],
              encrypted=answer.encrypted,
              cryptogram_expires_in_s=None if issued.expires_at is None else int(issued.expires_at - now),
              token_expiry_month_current_or_later=(int(cred.expiration_year), int(cred.expiration_month))
              >= (time.gmtime(now).tm_year, time.gmtime(now).tm_mon))
        del cred
        try:
            issued = icc.credential_answer(answer, now=now)
        except icc.IccError as exc:
            _line(step="use_credential", ok=False, code=exc.code)
            return 1
        _line(step="use_credential", ok=True)
        if not args.authorize:
            return 0
        payload = processor.network_token_authorization(reference=reference, amount=str(amount), currency="USD",
                                                        credential=issued.credential)
        answer_p = await processor.authorize(client, payload)
        payload.clear()
        result = processor.classify_authorization(answer_p)
        _line(op="authorize", http=answer_p.status, correlation=answer_p.correlation_id, state=result.state,
              exposure=result.exposure, reason=result.reason, response_code=result.response_code,
              transaction=bool(result.transaction_id))
        if args.confirm and (result.state == "AUTHORIZED" or result.exposure == "NOT_AUTHORIZED"):
            inputs = {
                "instructionId": instruction, "transactionReferenceId": reference,
                "transactionStatus": "APPROVED" if result.state == "AUTHORIZED" else "DECLINED",
                "amount": str(amount), "currency": "USD", "orderId": reference.rsplit("-a", 1)[0],
                "orderStatus": "COMPLETED" if result.state == "AUTHORIZED" else "CANCELLED",
                "merchantName": merchant["name"], "processedAt": str(int(time.time())),
                "clientCorrelationId": correlation, "instrumentIdentifierId": instrument,
                "dynamicDataId": issued.dynamic_data_id,
            }
            answer = await icc.call(client, "confirm", icc.instruction_path(instruction, "confirmations"),
                                    icc.confirmation_request(inputs))
            _report("confirm", answer)
        if args.reverse and result.state == "AUTHORIZED" and result.transaction_id:
            answer_r = await processor.reverse(client, result.transaction_id, reference=reference, amount=str(amount))
            _line(op="reverse", http=answer_r.status, correlation=answer_r.correlation_id,
                  state=processor.classify_reversal(answer_r))
        return 0
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ICC sandbox probe (names and shapes only).")
    parser.add_argument("--amount", default="1.00")
    parser.add_argument("--host", default="")
    parser.add_argument("--authorize", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--replace", action="append", default=[])
    parser.add_argument("--test-card", default="", help="NUMBER:MM/YY:CVV, one of Visa Acceptance's published test cards")
    parser.add_argument("--try-shapes", action="store_true",
                        help="if the default credential request is refused, try the shapes Visa's skill sends")
    parser.add_argument("--merchant-url", default="",
                        help="https address named in the credential request; default AC_PAYMENT_MERCHANT_URL")
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":  # pragma: no cover - an operator's command
    sys.exit(main())
