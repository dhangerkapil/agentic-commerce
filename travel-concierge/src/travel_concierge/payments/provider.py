"""The provider interface, and the providers behind it.

``checkout.confirm_checkout`` and ``booking.confirm_booking`` call exactly two methods:

* :meth:`preflight` — after consent and eligibility are established, *before* the consent
  hold is redeemed. It raises :class:`PaymentRefusal` for anything that would stop the
  payment, so a missing prerequisite never costs the customer their hold.
* :meth:`execute` — after the hold is redeemed. It returns a :class:`PaymentOutcome` and
  never raises for a provider result: a declined, unknown or not-sent payment is an
  outcome to report truthfully, not an exception to retry past.

The simulated provider does what the application always did. The Visa sandbox provider
implements Visa Intelligent Commerce through the hosted MCP server and authorizes at the
Cybersource sandbox. Its purchase flow, for one consented cart or itinerary:

1. **Instruction** (before consent is redeemed, once the consumer has authenticated with
   Visa): ``initiate-purchase-instruction`` with the consumer id, the enrolled card, the
   consumer's genuine assurance and limits equal to the held amount, currency, expiry and
   merchant. Recorded as ``instr-<hold>``.
2. **Credential** (after redemption): ``get-transaction-credentials`` for this exact
   merchant, amount and currency, on that instruction. One attempt.
3. **Authorization** at Cybersource with the network token and cryptogram, capture off.
   One attempt, under the purchase's merchant reference.
4. **Report** the processor's outcome — approval or decline, with the processor's own
   codes — through ``confirmations``. One attempt.

Every step is written to the ledger before it is sent, and an unknown result at any step
leaves the purchase ``unknown``: it is reconciled by read-only lookups, never repeated.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .. import store, telemetry
from . import assurance, contract, ledger, processor
from .assurance import AssuranceError, AssuranceEvidence
from .contract import ContractError
from .jose import Signer
from .jwks import JwksError, encryption_key
from .keyvault import FolderSecretSource, KeyVaultClient, KeyVaultSigner, SecretSource, VaultError
from .mcp import McpError, McpSession, SessionOwner
from .principal import PaymentPrincipal, consumer_id, current, same_owner
from .settings import INVALID, SIMULATED, VISA_SANDBOX, PaymentSettings, payment_settings
from .token import DISCOVERY, VIC, TokenError, VisaCredentialBundle, load_bundle, mint

logger = logging.getLogger(__name__)

PURCHASE_TOOLS = ("get-transaction-credentials", "confirmations")
INSTRUCTION_TOOLS = ("initiate-purchase-instruction",)
CANCEL_TOOLS = ("cancel-purchase-instruction",)
#: How long the organization's credentials are reused before the vault is read again, so a
#: rotated or newly added item takes effect without a restart.
BUNDLE_TTL_S = 300.0
#: Whether the answer format of ``get-transaction-credentials`` has been observed and
#: pinned. Until it has, an issued credential cannot be read, so nothing is authorized.
CREDENTIAL_FORMAT_PINNED = False


@dataclass(frozen=True)
class Purchase:
    #: ``order`` or ``booking``.
    domain: str
    #: The order or booking document id: one per cart or itinerary, and the merchant
    #: reference every attempt for this purchase reuses.
    business_ref: str
    #: The consent hold this purchase redeems.
    hold_id: str
    amount: str
    currency: str
    description: str

    @staticmethod
    def money(value: float | str | Decimal) -> str:
        return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    def summary(self) -> dict[str, Any]:
        return {"domain": self.domain, "amount": self.amount, "currency": self.currency,
                "holdId": self.hold_id, "description": self.description[:120]}


@dataclass
class PaymentOutcome:
    provider: str
    simulated: bool
    #: ``simulated``, ``authorized``, ``declined``, ``unknown``, ``not_sent`` or ``failed_safe``.
    status: str
    #: ``NONE``, ``HELD``, ``POSSIBLE`` or ``NOT_AUTHORIZED``.
    exposure: str
    message: str
    code: str = ""
    references: dict[str, str] = field(default_factory=dict)

    @property
    def committed(self) -> bool:
        """Whether the order or booking should be written as confirmed."""
        return self.status in ("simulated", "authorized")

    def record(self) -> dict[str, Any]:
        """What is stored on the order or booking. References only, never credentials."""
        return {
            "provider": self.provider, "simulated": self.simulated, "status": self.status,
            "exposure": self.exposure, "code": self.code, "references": dict(self.references),
        }


class PaymentRefusal(Exception):
    """A purchase cannot be paid now. Raised before consent is spent."""

    def __init__(self, code: str, message: str, remedy: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy
        self.extra = extra


_REMEDY_NOT_ENABLED = (
    "Tell the customer that real payment is not available yet and why, in plain words. "
    "Their approval was not used; nothing was charged."
)


def instruction_doc_id(hold_id: str) -> str:
    return f"instr-{hold_id}"


def enrollment_doc_id(consumer: str) -> str:
    return f"enrol-{consumer}"


def _unpinned_parser(payload: Any) -> processor.NetworkCredential:
    raise ContractError(
        "credential_format_unpinned",
        "the answer format of get-transaction-credentials has not been observed and pinned",
    )


class SimulatedProvider:
    name = SIMULATED
    simulated = True

    async def preflight(self, purchase: Purchase) -> None:
        return None

    async def execute(self, purchase: Purchase) -> PaymentOutcome:
        return PaymentOutcome(
            SIMULATED, True, "simulated", "NONE",
            "Sandbox: no payment provider was contacted and no money moved.",
        )


class RefusingProvider:
    """What an invalid ``AC_PAYMENT_PROVIDER`` gets: every purchase refused, loudly."""

    name = INVALID
    simulated = False

    async def preflight(self, purchase: Purchase) -> None:
        raise PaymentRefusal(
            "payment_provider_misconfigured",
            "The payment provider is not configured correctly, so no purchase can be paid.",
            _REMEDY_NOT_ENABLED,
        )

    async def execute(self, purchase: Purchase) -> PaymentOutcome:
        return PaymentOutcome(INVALID, False, "not_sent", "NONE", "No provider is configured.",
                              code="payment_provider_misconfigured")


class VisaSandboxProvider:
    """Visa Intelligent Commerce via Visa's hosted MCP sandbox, authorized at Cybersource."""

    name = VISA_SANDBOX
    simulated = False

    def __init__(
        self,
        *,
        settings: PaymentSettings | None = None,
        secrets: SecretSource | None = None,
        signer: Signer | None = None,
        mcp_transport: Any = None,
        processor_transport: Any = None,
        jwks_transport: Any = None,
        processor_credentials: Callable[[], Awaitable[processor.Credentials]] | None = None,
        credential_parser: Callable[[Any], processor.NetworkCredential] | None = None,
        contract_pins: Callable[[], dict[str, str]] | None = None,
        ceremony: Callable[[], bool] | None = None,
        credential_format_pinned: bool | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings or payment_settings()
        self._secrets = secrets
        self._signer = signer
        self._mcp_transport = mcp_transport
        self._processor_transport = processor_transport
        self._jwks_transport = jwks_transport
        self._processor_credentials = processor_credentials
        self._parse = credential_parser or _unpinned_parser
        self._pins = contract_pins or contract.pins
        self._ceremony = ceremony or assurance.ceremony_configured
        self._format_pinned = CREDENTIAL_FORMAT_PINNED if credential_format_pinned is None else credential_format_pinned
        self._clock = clock
        self._vault: KeyVaultClient | None = None
        self._bundle: VisaCredentialBundle | None = None
        self._bundle_at = 0.0
        #: Sessions opened and not yet closed. Normally empty between calls; shutdown
        #: DELETEs whatever an interrupted call left behind.
        self._sessions: set[McpSession] = set()

    # -- configuration --------------------------------------------------------------

    def _secret_source(self) -> SecretSource | None:
        if self._secrets is not None:
            return self._secrets
        if self.settings.key_vault_url:
            if self._vault is None:
                self._vault = KeyVaultClient(self.settings.key_vault_url)
            return self._vault
        from ..config import settings as app_settings

        if self.settings.secrets_dir and app_settings().environment.strip().lower() == "local":
            return FolderSecretSource(self.settings.secrets_dir)
        return None

    def _signing(self) -> Signer | None:
        if self._signer is not None:
            return self._signer
        source = self._secret_source()
        if isinstance(source, KeyVaultClient) and self.settings.signer_key_name:
            self._signer = KeyVaultSigner(source, self.settings.signer_key_name)
        return self._signer

    async def bundle(self) -> VisaCredentialBundle:
        if self._bundle is None or self._clock() - self._bundle_at >= BUNDLE_TTL_S:
            source = self._secret_source()
            if source is None or not self.settings.visa_org_id:
                return VisaCredentialBundle(self.settings.visa_org_id, {})
            items = await load_bundle(source, self.settings.visa_org_id)
            consumer_key = await source.get(self.settings.secret_name("consumer-key"))
            if consumer_key:
                items.items["consumer-key"] = consumer_key
            self._bundle, self._bundle_at = items, self._clock()
        return self._bundle

    async def processor_credentials(self) -> processor.Credentials:
        if self._processor_credentials is not None:
            return await self._processor_credentials()
        source = self._secret_source()
        if isinstance(source, FolderSecretSource):
            return processor.load_folder(self.settings.secrets_dir)
        if source is None:
            raise processor.CredentialError("no processor credential source is configured")
        return await processor.load_vault(source)

    def _principal(self) -> PaymentPrincipal:
        principal = current()
        if principal is None:
            raise PaymentRefusal(
                "payment_identity_not_bound", "No caller is bound to this request.", _REMEDY_NOT_ENABLED,
            )
        reason = principal.refusal()
        if reason:
            messages = {
                "payment_identity_not_verified":
                    "Real payment needs a signed-in customer; this session uses a demo identity.",
                "payment_tenant_unknown": "The caller's directory could not be established.",
                "payment_org_not_bound": "The caller's directory is not the one this deployment serves.",
                "payment_session_unbound": "The purchase is not tied to a conversation.",
            }
            raise PaymentRefusal(reason, messages.get(reason, "The caller cannot pay here."), _REMEDY_NOT_ENABLED)
        if principal.session_id != telemetry.current_context().session_id:
            raise PaymentRefusal(
                "payment_session_mismatch", "The bound caller belongs to another conversation.",
                _REMEDY_NOT_ENABLED,
            )
        return principal

    def _merchant(self) -> dict[str, str]:
        from ..config import settings as app_settings

        return {
            "name": self.settings.merchant_name or app_settings().solution_title,
            "url": self.settings.merchant_url,
            "country": self.settings.merchant_country,
        }

    async def _consumer(self, principal: PaymentPrincipal) -> str:
        key = (await self.bundle()).items.get("consumer-key")
        if not key:
            raise TokenError("missing bundle items: consumer-key")
        return consumer_id(principal, key)

    async def _instruction(self, principal: PaymentPrincipal, purchase: Purchase) -> dict[str, Any] | None:
        doc = await store.read(ledger.CONTAINER, instruction_doc_id(purchase.hold_id), principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal):
            return None
        limits = doc.get("limits") or {}
        if (
            doc.get("state") != "active" or not doc.get("instructionId")
            or limits.get("amount") != purchase.amount or limits.get("currency") != purchase.currency
            or limits.get("merchant") != self._merchant()["name"]
            or float(limits.get("expiresAt") or 0) <= self._clock()
        ):
            return None
        return doc

    # -- preflight --------------------------------------------------------------------

    async def preflight(self, purchase: Purchase) -> None:
        """Every prerequisite, checked in the order a missing one should be reported."""
        problems = self.settings.problems()
        if problems:
            raise PaymentRefusal("payment_provider_misconfigured", "; ".join(problems), _REMEDY_NOT_ENABLED)
        principal = self._principal()
        if self._secret_source() is None or not self.settings.visa_org_id:
            raise PaymentRefusal(
                "payment_prerequisite_missing",
                "The customer organization's Visa credentials are not configured.",
                _REMEDY_NOT_ENABLED, missing=["AC_PAYMENT_KEY_VAULT_URL", "AC_VISA_ORG_ID"],
            )
        if self._signing() is None:
            raise PaymentRefusal(
                "payment_prerequisite_missing", "No signing key is configured.",
                _REMEDY_NOT_ENABLED, missing=["AC_VISA_SIGNER_KEY_NAME"],
            )
        try:
            bundle = await self.bundle()
        except VaultError as exc:
            raise PaymentRefusal("payment_prerequisite_unreadable", str(exc), _REMEDY_NOT_ENABLED) from None
        missing = bundle.missing_for(VIC) + ([] if bundle.items.get("consumer-key") else ["consumer-key"])
        if missing:
            raise PaymentRefusal(
                "payment_prerequisite_missing",
                "The organization's Visa Intelligent Commerce setup is incomplete.",
                _REMEDY_NOT_ENABLED, missing=missing,
            )
        pins = self._pins()
        unpinned = [t for t in PURCHASE_TOOLS if t not in pins]
        if unpinned or not self._format_pinned:
            raise PaymentRefusal(
                "payment_contract_not_pinned",
                "Visa's tool schemas have not been observed and reviewed for this application.",
                _REMEDY_NOT_ENABLED, unpinned=unpinned or ["get-transaction-credentials (answer format)"],
            )
        if not self._ceremony():
            raise PaymentRefusal(
                "payment_assurance_required",
                "Visa's consumer authentication is not available in this application, so no "
                "purchase instruction can exist for this approval.",
                _REMEDY_NOT_ENABLED,
            )
        if await self._instruction(principal, purchase) is None:
            raise PaymentRefusal(
                "payment_assurance_required",
                "The customer has not authenticated with Visa for this exact purchase.",
                "Ask the customer to complete Visa's authentication for this purchase first.",
            )
        existing = await ledger.read(purchase.business_ref, principal.user_id)
        if existing and existing.get("state") in ledger.BLOCKING:
            raise PaymentRefusal(
                "payment_outcome_unknown",
                "An earlier payment for this purchase has no known outcome; it is not repeated.",
                "Tell the customer the earlier attempt is being reconciled, and not to confirm again.",
            )
        if existing and existing.get("state") == ledger.AUTHORIZED:
            raise PaymentRefusal(
                "payment_already_authorized", "This purchase is already paid.",
                "Tell the customer the purchase is already paid; nothing was charged again.",
            )
        try:
            await self.processor_credentials()
        except processor.CredentialError as exc:
            raise PaymentRefusal("payment_processor_unavailable", str(exc), _REMEDY_NOT_ENABLED) from None

    # -- sessions ---------------------------------------------------------------------

    async def _open_session(self, principal: PaymentPrincipal | None, *, purpose: str, conversation: str = "") -> McpSession:
        signer = self._signing()
        if signer is None:
            raise McpError("no signer is configured")
        key = await encryption_key(
            base_url=self.settings.visa_base_url, expected_kid=self.settings.jwks_kid,
            pinned_sha256=self.settings.jwks_cert_sha256, transport=self._jwks_transport,
        )
        token = await mint(
            await self.bundle(), signer, key, base_url=self.settings.visa_base_url,
            purpose=purpose, lifetime_s=self.settings.token_lifetime_s, now=self._clock(),
        )
        owner = SessionOwner(
            principal.tenant_id if principal else "operator",
            principal.org_id if principal else self.settings.visa_org_id,
            principal.app if principal else "discovery",
            principal.session_id if principal else conversation or f"discovery-{uuid.uuid4().hex[:8]}",
        )
        session = McpSession(
            base_url=self.settings.visa_base_url, token=token, owner=owner,
            transport=self._mcp_transport, timeout_s=self.settings.call_timeout_s, clock=self._clock,
        )
        self._sessions.add(session)
        try:
            await session.open()
        except BaseException:
            # A refused initialize is still recorded, with what (if anything) was DELETEd.
            await self._close(session, principal, "open_failed")
            raise
        return session

    async def _close(self, session: McpSession | None, principal: PaymentPrincipal | None, reason: str) -> Any:
        if session is None:
            return None
        self._sessions.discard(session)
        if reason == "completion" and session.token_expired:
            reason = "expiry"
        closed = await session.close(reason)
        record = {
            "id": session.ref or f"mcps-unopened-{uuid.uuid4().hex[:12]}",
            "userId": principal.user_id if principal else "operator",
            "kind": "mcp_session",
            "owner": principal.owner() if principal else {"org": self.settings.visa_org_id},
            "purpose": session.token_purpose, "protocolVersion": session.protocol_version,
            "closeOutcome": closed.outcome, "closeReason": closed.reason,
            "closeHttpStatus": closed.http_status,
            "remoteDeletionConfirmed": closed.remote_deletion_confirmed,
            "createdAt": self._clock(),
        }
        try:
            await ledger.save_record(record)
        except Exception:  # noqa: BLE001 - an audit write must not mask the payment outcome
            logger.exception("payments: could not record the MCP session close")
        telemetry.guardrail_event(
            "payment_session_closed", action="recorded", detail=closed.outcome,
            remote_deletion_confirmed=closed.remote_deletion_confirmed,
        )
        return closed

    async def discover(self, *, conversation: str = "") -> dict[str, Any]:
        """Authenticated initialize, ``tools/list`` and DELETE, with a discovery token."""
        session = await self._open_session(None, purpose=DISCOVERY, conversation=conversation)
        try:
            listed = await session.list_tools()
        finally:
            closed = await self._close(session, None, "completion")
        statuses = contract.assess(listed, pinned=self._pins())
        return {
            "protocolVersion": session.protocol_version,
            "serverInfo": session.server_info,
            "tools": {name: vars(status) for name, status in statuses.items()},
            "listed": {t.get("name"): contract.fingerprint(t.get("inputSchema") or {}) for t in listed},
            "close": vars(closed) if closed else None,
        }

    # -- instruction ------------------------------------------------------------------

    async def create_instruction(self, *, hold: dict[str, Any], evidence: AssuranceEvidence | None) -> dict[str, Any]:
        """Create the consumer's purchase instruction for one hold, from genuine assurance.

        Called by the assurance intake endpoint, never by a tool. Uses the evidence once.
        """
        principal = self._principal()
        if not self._ceremony():
            raise AssuranceError("assurance_ceremony_not_configured", "Visa's consumer authentication is not configured")
        consumer = await self._consumer(principal)
        enrollment = await store.read(ledger.CONTAINER, enrollment_doc_id(consumer), principal.user_id)
        if not enrollment or not same_owner(enrollment.get("owner"), principal, same_session=False) or not enrollment.get("enrollmentRef"):
            raise AssuranceError("payment_card_not_enrolled", "the customer has no enrolled card")
        merchant = self._merchant()
        amount = Purchase.money(hold.get("totalUsd") or 0)
        expires_at = float(hold.get("expiresAt") or 0)
        evidence = assurance.check_for_instruction(
            evidence, principal=principal, hold_id=str(hold["id"]), amount=amount, currency="USD",
            merchant_name=merchant["name"], enrollment_ref=str(enrollment["enrollmentRef"]), now=self._clock(),
        )
        doc = {
            "id": instruction_doc_id(str(hold["id"])), "userId": principal.user_id, "kind": "instruction",
            "owner": principal.owner(), "holdId": str(hold["id"]), "consumerRef": consumer,
            "enrollmentRef": str(enrollment["enrollmentRef"]), "evidenceId": evidence.evidence_id,
            "limits": {"amount": amount, "currency": "USD", "merchant": merchant["name"], "expiresAt": expires_at},
            "state": ledger.DISPATCHING, "createdAt": self._clock(),
        }
        if not await store.create(ledger.CONTAINER, doc):
            raise ledger.NoReplay("instruction_exists", "an instruction already exists for this hold")
        args = {
            "clientReferenceId": str(uuid.uuid4()),
            "consumerId": consumer,
            "tokenId": doc["enrollmentRef"],
            "assuranceData": evidence.verification,
            "mandates": [{
                "mandateId": str(uuid.uuid4()),
                "preferredMerchantName": merchant["name"],
                "declineThreshold": {"amount": amount, "currencyCode": "USD"},
                "effectiveUntilTime": str(int(expires_at)),
                "quantity": "1",
                "description": str(hold.get("summary_text") or "")[:100] or "Purchase",
            }],
            "consumerPrompt": "Approve this purchase",
        }
        doc["requestFingerprint"] = ledger.fingerprint(args)
        await ledger.save_record(doc)
        session = None
        answer = None
        try:
            session = await self._open_session(principal, purpose=VIC)
            contract.require_callable("initiate-purchase-instruction", contract.assess(await session.list_tools(), pinned=self._pins()))
            answer = await session.call_tool("initiate-purchase-instruction", args, mutating=True)
        except (ContractError, McpError, TokenError, JwksError, VaultError) as exc:
            # Nothing was sent: the failure came before the one mutating call. The hold's
            # record says so, rather than staying "dispatching" and blocking it forever.
            doc.update({"state": ledger.NOT_SENT, "failure": getattr(exc, "code", "") or type(exc).__name__})
            await ledger.save_record(doc)
            raise
        finally:
            await self._close(session, principal, "completion")
        outcome = answer.outcome()
        payload = answer.payload() if outcome == "succeeded" else None
        data = payload.get("data") if isinstance(payload, dict) else None
        instruction_id = str((data or {}).get("instructionId") or "")
        doc.update({
            "state": "active" if outcome == "succeeded" and instruction_id else
                     ledger.UNKNOWN if outcome in ("unknown",) else
                     ledger.NOT_SENT if outcome == "not_executed" else ledger.FAILED_SAFE,
            "instructionId": instruction_id, "correlation": answer.correlation_id or str((payload or {}).get("correlationId") or ""),
            "delivery": answer.delivery, "httpStatus": answer.http_status,
        })
        await ledger.save_record(doc)
        spent = evidence.record()
        spent.update({"userId": principal.user_id, "used_by": instruction_id or doc["id"]})
        await ledger.save_record(spent)
        return doc

    async def cancel_instruction(self, *, hold_id: str, evidence: AssuranceEvidence | None) -> dict[str, Any]:
        """Cancel an instruction before money moves. Needs fresh assurance; one attempt."""
        principal = self._principal()
        doc = await store.read(ledger.CONTAINER, instruction_doc_id(hold_id), principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal):
            raise ledger.NoReplay("instruction_not_found", "no instruction for this hold")
        if doc.get("state") != "active":
            raise ledger.NoReplay("instruction_not_active", "the instruction is not active", state=str(doc.get("state")))
        evidence = assurance.check_fresh_for_change(
            evidence, principal=principal, instruction_created_at=float(doc.get("createdAt") or 0), now=self._clock(),
        )
        args = {"clientReferenceId": str(uuid.uuid4()), "instructionId": doc["instructionId"],
                "assuranceData": evidence.verification}
        doc.update({"state": "cancelling", "cancelFingerprint": ledger.fingerprint(args)})
        await ledger.save_record(doc)
        session = None
        answer = None
        try:
            session = await self._open_session(principal, purpose=VIC)
            contract.require_callable("cancel-purchase-instruction", contract.assess(await session.list_tools(), pinned=self._pins()))
            answer = await session.call_tool("cancel-purchase-instruction", args, mutating=True)
        except (ContractError, McpError, TokenError, JwksError, VaultError):
            doc["state"] = "active"
            await ledger.save_record(doc)
            raise
        finally:
            await self._close(session, principal, "cancellation")
        outcome = answer.outcome()
        doc["state"] = {"succeeded": "cancelled", "not_executed": "active"}.get(outcome, ledger.UNKNOWN if outcome == "unknown" else "cancel_failed")
        await ledger.save_record(doc)
        return doc

    # -- execution --------------------------------------------------------------------

    async def execute(self, purchase: Purchase) -> PaymentOutcome:
        """Pay for ``purchase``. Called only after a successful preflight and redemption."""
        principal = self._principal()
        try:
            claim = await ledger.claim(
                business_ref=purchase.business_ref, principal=principal,
                purchase=purchase.summary(), provider=self.name,
            )
        except ledger.NoReplay as exc:
            return PaymentOutcome(self.name, False, "not_sent", "NONE", str(exc), code=exc.code,
                                  references={"ledger": ledger.purchase_doc_id(purchase.business_ref)})
        refs = {"ledger": str(claim.doc["id"]), "attempt": str(claim.attempt)}
        session: McpSession | None = None
        close_reason = "completion"
        try:
            instruction = await self._instruction(principal, purchase)
            if instruction is None:
                raise AssuranceError("payment_assurance_required", "no active instruction for this hold")
            session = await self._open_session(principal, purpose=VIC)
            tools = contract.assess(await session.list_tools(), pinned=self._pins())
            for name in PURCHASE_TOOLS:
                contract.require_callable(name, tools)
            return await self._issue_authorize_report(session, claim, purchase, instruction, refs)
        except (ContractError, McpError, TokenError, JwksError, VaultError, AssuranceError,
                processor.CredentialError) as exc:
            code = getattr(exc, "code", "") or type(exc).__name__
            return await self._settle_interrupted(claim, code, "The payment did not complete: " + str(exc), refs)
        except asyncio.CancelledError:
            # The steps already written say what was sent; an unanswered one stays
            # unknown and blocks every repeat. The session is still DELETEd below.
            close_reason = "cancellation"
            raise
        except Exception:  # noqa: BLE001 - an outcome, never a retry
            logger.exception("payments: unexpected failure during a purchase attempt")
            return await self._settle_interrupted(
                claim, "payment_internal_error", "The payment did not complete because of an internal error.", refs,
            )
        finally:
            await self._close(session, principal, close_reason)

    async def _settle_interrupted(
        self, claim: ledger.Claim, code: str, message: str, refs: dict[str, str],
    ) -> PaymentOutcome:
        state, exposure = self._state_after_error(claim)
        try:
            await ledger.settle(claim, state=state, exposure=exposure, failure=code)
        except Exception:  # noqa: BLE001 - the record still says dispatching, which blocks
            logger.exception("payments: could not record an interrupted attempt")
            state = ledger.UNKNOWN
        status = {ledger.NOT_SENT: "not_sent", ledger.FAILED_SAFE: "failed_safe"}.get(state, "unknown")
        return PaymentOutcome(self.name, False, status, exposure, message, code=code, references=refs)

    @staticmethod
    def _state_after_error(claim: ledger.Claim) -> tuple[str, str]:
        """Where an interrupted attempt stands, from the steps that actually ran.

        Nothing sent: ``not_sent``. An authorization begun and not answered: money may be
        held. A credential request begun and not answered: no money, but no repeat
        either. A credential issued and never used: ``failed_safe``.
        """
        steps = claim.doc.get("steps") or []
        if all(s.get("state") == "not_executed" for s in steps):
            return ledger.NOT_SENT, "NONE"
        if any(s.get("op") == "authorize" and s.get("state") in (ledger.DISPATCHING, "unknown") for s in steps):
            return ledger.UNKNOWN, "POSSIBLE"
        if any(s.get("state") in (ledger.DISPATCHING, "unknown") for s in steps):
            return ledger.UNKNOWN, "NONE"
        return ledger.FAILED_SAFE, "NONE"

    async def _issue_authorize_report(
        self, session: McpSession, claim: ledger.Claim, purchase: Purchase,
        instruction: dict[str, Any], refs: dict[str, str],
    ) -> PaymentOutcome:
        merchant = self._merchant()
        transaction_ref = f"{purchase.business_ref}-a{claim.attempt}"
        refs["transactionReference"] = transaction_ref
        request = {
            "clientReferenceId": str(uuid.uuid4()),
            "instructionId": instruction["instructionId"],
            "tokenId": instruction["enrollmentRef"],
            "transactionData": [{
                "transactionType": "PURCHASE",
                "transactionReferenceId": transaction_ref,
                "transactionAmount": {"transactionCurrencyCode": purchase.currency,
                                      "transactionAmount": purchase.amount},
                "merchantName": merchant["name"],
                "merchantCountryCode": merchant["country"],
                **({"merchantUrl": merchant["url"]} if merchant["url"] else {}),
            }],
        }
        step = await ledger.begin_step(claim, "issue_credentials", request_fingerprint=ledger.fingerprint(request),
                                       client_reference=request["clientReferenceId"])
        answer = await session.call_tool("get-transaction-credentials", request, mutating=True)
        outcome = answer.outcome()
        payload = answer.payload() if outcome == "succeeded" else None
        correlation = answer.correlation_id
        if not correlation and isinstance(payload, dict):
            correlation = str(payload.get("correlationId") or "")
        await ledger.end_step(claim, step, state=outcome, delivery=answer.delivery,
                              httpStatus=answer.http_status, correlation=correlation)
        if correlation:
            refs["visaCorrelation"] = correlation
        if outcome in ("succeeded", "unknown"):
            # Local bookkeeping, not a statement about Visa's record: once a credential
            # was issued, or may have been, this instruction never backs another request.
            instruction.update({"state": "used" if outcome == "succeeded" else "in_doubt",
                                "usedBy": claim.reference, "usedAt": self._clock()})
            try:
                await ledger.save_record(instruction)
            except Exception:  # noqa: BLE001 - the purchase claim already blocks a repeat
                logger.exception("payments: could not mark the instruction used")
        if outcome == "not_executed":
            await ledger.settle(claim, state=ledger.NOT_SENT, exposure="NONE")
            return PaymentOutcome(self.name, False, "not_sent", "NONE",
                                  "Visa did not issue a payment credential; nothing was charged.",
                                  code="credential_not_issued", references=refs)
        if outcome == "unknown":
            await ledger.settle(claim, state=ledger.UNKNOWN, exposure="NONE")
            return PaymentOutcome(self.name, False, "unknown", "NONE",
                                  "It is not known whether Visa issued the payment credential. Nothing "
                                  "was charged with it, and it is not requested again.",
                                  code="credential_outcome_unknown", references=refs)
        if outcome == "failed":
            await ledger.settle(claim, state=ledger.FAILED_SAFE, exposure="NONE")
            return PaymentOutcome(self.name, False, "failed_safe", "NONE",
                                  "Visa refused to issue a payment credential; nothing was charged.",
                                  code="credential_refused", references=refs)
        try:
            credential = self._parse(payload)
        except ContractError as exc:
            await ledger.settle(claim, state=ledger.FAILED_SAFE, exposure="NONE", failure=exc.code)
            return PaymentOutcome(self.name, False, "failed_safe", "NONE",
                                  "The issued credential could not be read, so it was not used; nothing was charged.",
                                  code=exc.code, references=refs)

        creds = await self.processor_credentials()
        client = processor.SandboxClient(creds, transport=self._processor_transport,
                                         timeout_s=self.settings.call_timeout_s, clock=self._clock)
        payload_to_send = processor.network_token_authorization(
            reference=purchase.business_ref, amount=purchase.amount, currency=purchase.currency,
            credential=credential,
        )
        fingerprint = ledger.fingerprint({
            "reference": purchase.business_ref, "amount": purchase.amount, "currency": purchase.currency,
            "attempt": claim.attempt,
        })
        step = await ledger.begin_step(claim, "authorize", request_fingerprint=fingerprint,
                                       client_reference=purchase.business_ref)
        try:
            answer_p = await processor.authorize(client, payload_to_send)
        finally:
            await client.aclose()
            payload_to_send.clear()
            del credential
        result = processor.classify_authorization(answer_p)
        await ledger.end_step(claim, step, state=result.state.lower(), exposure=result.exposure,
                              processorTransactionId=result.transaction_id, reason=result.reason,
                              correlation=answer_p.correlation_id, httpStatus=answer_p.status)
        if result.transaction_id:
            refs["processorTransactionId"] = result.transaction_id

        if result.state == "AUTHORIZED":
            state, status, exposure = ledger.AUTHORIZED, "authorized", "HELD"
            message = "Authorized in the Cybersource sandbox (not captured)."
        elif result.exposure == "NOT_AUTHORIZED":
            state, status, exposure = ledger.DECLINED, "declined", "NOT_AUTHORIZED"
            message = "The payment was declined; nothing is held."
        elif result.state == "NOT_SENT":
            state, status, exposure = ledger.NOT_SENT, "not_sent", "NONE"
            message = "The authorization was not sent; nothing was charged."
        else:
            state, status, exposure = ledger.UNKNOWN, "unknown", result.exposure
            message = ("The payment's outcome is not known. It is not attempted again; it is "
                       "reconciled from the processor's records.")

        report = "not_applicable"
        if status in ("authorized", "declined"):
            report = await self._report(session, claim, instruction, purchase, transaction_ref, result)
        await ledger.settle(claim, state=state, exposure=exposure, report=report,
                            processorTransactionId=result.transaction_id)
        refs["report"] = report
        return PaymentOutcome(self.name, False, status, exposure, message,
                              code=(result.reason or "").lower(), references=refs)

    async def _report(
        self, session: McpSession, claim: ledger.Claim, instruction: dict[str, Any], purchase: Purchase,
        transaction_ref: str, result: processor.ProcessorResult,
    ) -> str:
        """Report the processor's real outcome to Visa. One attempt; fields only as received."""
        now = str(int(self._clock()))
        amount = {"transactionAmount": purchase.amount, "transactionCurrencyCode": purchase.currency}
        payment: dict[str, Any] = {
            "transactionType": "PURCHASE",
            "transactionStatus": "APPROVED" if result.state == "AUTHORIZED" else "DECLINED",
            "transactionTimestamp": now,
            "transactionAmount": amount,
            "cardEntryMode": "ECOMMERCE",
        }
        if result.response_code:
            payment["responseCode"] = result.response_code
        if result.approval_code:
            payment["authorizationCode"] = result.approval_code
        request = {
            "clientReferenceId": str(uuid.uuid4()),
            "instructionId": instruction["instructionId"],
            "confirmationData": [{
                "transactionReferenceId": transaction_ref,
                "paymentConfirmationData": payment,
                "orderData": {"orderId": purchase.business_ref,
                              "orderStatus": "PENDING" if result.state == "AUTHORIZED" else "CANCELLED",
                              "orderDate": now, "transactionAmount": amount},
                "merchantData": {"merchantName": self._merchant()["name"]},
            }],
        }
        step = await ledger.begin_step(claim, "report", request_fingerprint=ledger.fingerprint(request),
                                       client_reference=request["clientReferenceId"])
        answer = await session.call_tool("confirmations", request, mutating=True)
        outcome = answer.outcome()
        await ledger.end_step(claim, step, state=outcome, delivery=answer.delivery,
                              httpStatus=answer.http_status, correlation=answer.correlation_id)
        return {"succeeded": "reported", "not_executed": "not_reported"}.get(outcome, "report_" + outcome)

    # -- reconciliation ---------------------------------------------------------------

    async def reconcile(self, business_ref: str) -> dict[str, Any]:
        """Settle an unknown purchase from the processor's records. Read-only; never re-sends.

        Settles only on positive evidence: a transaction the processor shows for this
        merchant reference. An empty search does not settle anything, because search
        indexes lag and absence is not proof.
        """
        principal = self._principal()
        doc = await ledger.read(business_ref, principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
            return {"reconciled": False, "reason": "not_found"}
        if doc.get("state") not in ledger.BLOCKING:
            return {"reconciled": False, "reason": "not_unknown", "state": doc.get("state")}
        creds = await self.processor_credentials()
        client = processor.SandboxClient(creds, transport=self._processor_transport,
                                         timeout_s=self.settings.call_timeout_s, clock=self._clock)
        try:
            answer = None
            for attempt in range(3):
                answer = await processor.search_by_reference(client, business_ref)
                if answer.ok:
                    break
        finally:
            await client.aclose()
        hits = []
        if answer is not None and answer.ok and isinstance(answer.body, dict):
            embedded = answer.body.get("_embedded") or {}
            hits = [h for h in embedded.get("transactionSummaries") or [] if isinstance(h, dict)]
        if len(hits) != 1:
            return {"reconciled": False, "reason": "no_single_match", "matches": len(hits)}
        claim = ledger.Claim(doc)
        status = str(((hits[0].get("applicationInformation") or {}).get("reasonCode")) or "")
        claim.doc.setdefault("reconciliation", []).append({
            "at": self._clock(), "source": "processor_search", "transactionId": hits[0].get("id"),
            "reasonCode": status,
        })
        if status == "100":
            await ledger.settle(claim, state=ledger.AUTHORIZED, exposure="HELD", reconciled=True)
            return {"reconciled": True, "state": ledger.AUTHORIZED}
        await ledger.settle(claim, state=ledger.UNKNOWN, exposure="POSSIBLE")
        return {"reconciled": False, "reason": "not_conclusive", "reasonCode": status}


_provider: Any = None


def get_provider() -> Any:
    """The process's provider, chosen once from ``AC_PAYMENT_PROVIDER``."""
    global _provider
    if _provider is None:
        chosen = payment_settings().provider
        _provider = (
            SimulatedProvider() if chosen == SIMULATED
            else VisaSandboxProvider() if chosen == VISA_SANDBOX
            else RefusingProvider()
        )
    return _provider


async def shutdown() -> list[Any]:
    """DELETE every session an interrupted call left open, and release the vault client."""
    from .keyvault import close_credential

    instance = _provider
    results: list[Any] = []
    if isinstance(instance, VisaSandboxProvider):
        for session in list(instance._sessions):
            results.append(await instance._close(session, None, "shutdown"))
        if instance._vault is not None:
            await instance._vault.aclose()
    await close_credential()
    return results


def set_provider(instance: Any) -> None:
    """Install a provider. Test-support only."""
    global _provider
    _provider = instance


def reset_provider() -> None:
    global _provider
    _provider = None
    from .settings import reset_payment_settings

    reset_payment_settings()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
