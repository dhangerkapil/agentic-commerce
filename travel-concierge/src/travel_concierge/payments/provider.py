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
   merchant. Recorded as ``instr-<hold>``. Reached only from the assurance intake, which
   refuses until Visa's ceremony can be verified.
2. **Credential** (after redemption): ``get-transaction-credentials`` for this exact
   merchant, amount and currency, on that instruction. One attempt.
3. **Authorization** at Cybersource with the network token and cryptogram, capture off.
   One attempt, under this attempt's own reference (``<business ref>-a<attempt>``), which
   is also the ``transactionReferenceId`` Visa sees, so a processor record can be tied to
   exactly one attempt.
4. **Report** the processor's outcome — approval or decline, with the processor's own
   codes — through ``confirmations``. One attempt.

Every step is written to the ledger before it is sent, and an unknown result at any step
leaves the purchase ``unknown``: it is reconciled by read-only lookups, never repeated.
Only an answer the contract proves was not executed releases that protection.

Money and reporting are separate facts. The processor's answer is recorded before the
report is attempted, and nothing after it — reporting, auditing, cleanup, or a write that
fails — changes it: a granted authorization stays ``authorized``/``HELD`` with its
processor reference. What happened to the report is kept in its own field. The order or
booking is written next, and a failure to write it does not undo the authorization:
the row is written later from the record the ledger claim stored before anything was sent
(:meth:`VisaSandboxProvider.committed_purchase`, behind an owned, manual recovery
endpoint), never by paying again. Only an authoritative reversal
(:meth:`VisaSandboxProvider.reverse`), run deliberately, moves an authorized purchase on
and lets it be attempted again; nothing runs one automatically. An exact reconciliation
can only settle an unknown purchase as authorized, and not while a related lifecycle
record — a reversal, void, refund or capture — or any ambiguity sits beside it.

A repeated call for a purchase that already has an attempt sends nothing new, and does
not hide that attempt's outcome either: the answer carries its own status, exposure and
references, marked ``new_attempt=False``, so an authorization that is held, or one whose
outcome is unknown, is never reported as "nothing held".

The purchase instruction is used exclusively. A purchase takes it (``active`` →
``in_use``) with a write conditional on the version it read, before any credential is
requested; a cancellation needs it ``active`` and moves it the same way. Whichever lands
first wins, the other is refused before anything is sent, and neither final write can
overwrite a state the other has written.

An outcome report that provably never left — no report step started, or the one that did
was refused before execution — can be delivered by hand, once
(:meth:`VisaSandboxProvider.deliver_owed_report`): owner-checked, claimed atomically, from
allowlisted inputs saved with the record. A retry of the purchase keeps an earlier attempt's
report addressable (``earlierReports``), so it is neither lost nor confused with the new
attempt's. A report whose delivery is uncertain is never sent again, and nothing is sent
until Visa's report schema is observed and pinned.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, TypeVar

from .. import store, telemetry
from . import assurance, contract, ledger, processor
from .assurance import AssuranceError, AssuranceEvidence
from .contract import ContractError
from .jose import Signer
from .jwks import JwksError, encryption_key
from .keyvault import FolderSecretSource, KeyVaultClient, KeyVaultSigner, SecretSource, VaultError
from .mcp import CloseResult, McpError, McpSession, SessionOwner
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
    #: The order or booking this purchase will be written as, without its payment: the
    #: exact purchase and consent. Kept with the ledger claim before anything is sent, so
    #: an authorized payment whose order could not be written is completed from it.
    recovery: dict[str, Any] | None = field(default=None, compare=False, repr=False)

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
    #: ``False`` when this call sent nothing because an earlier attempt for the purchase
    #: blocks it. ``status`` and ``exposure`` are then that earlier attempt's, never this
    #: call's "nothing happened": a refusal to send again says nothing about the money.
    new_attempt: bool = True

    @property
    def committed(self) -> bool:
        """Whether *this call* paid, so the order or booking should be written now."""
        return self.new_attempt and self.status in ("simulated", "authorized")

    @property
    def may_hold_money(self) -> bool:
        return self.exposure in ("HELD", "POSSIBLE")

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


async def _close_client(client: processor.SandboxClient) -> None:
    """Close a processor client. Logged, never raised: closing must not replace the
    processor's answer that came before it."""
    try:
        await client.aclose()
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("payments: could not close the processor client")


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
        #: Sessions opened and not yet closed, with whom each was opened for. Normally empty
        #: between calls; shutdown DELETEs, or awaits the DELETE of, whatever is left.
        self._sessions: dict[McpSession, PaymentPrincipal | None] = {}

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

    async def _take_instruction(
        self, principal: PaymentPrincipal, purchase: Purchase, claim: ledger.Claim,
    ) -> dict[str, Any]:
        """Take the hold's instruction for this attempt, durably and exclusively.

        Read fresh, checked again, and moved ``active`` → ``in_use`` with a write that only
        lands if nobody changed it since that read. :meth:`cancel_instruction` moves it
        ``active`` → ``cancelling`` the same way, so exactly one of the two wins: a
        cancellation that finished first leaves nothing to take, and a purchase that took it
        first leaves nothing to cancel. Raises :class:`AssuranceError` — with nothing sent —
        when it is no longer this purchase's to use.
        """
        current = await self._instruction(principal, purchase)
        if current is None:
            raise AssuranceError("instruction_not_available",
                                 "the instruction for this purchase is no longer active; nothing was sent")
        try:
            return await ledger.transition(current, state="in_use", usedBy=claim.reference,
                                           usedAttempt=claim.attempt, takenAt=self._clock())
        except store.PreconditionFailed:
            raise AssuranceError("instruction_changed",
                                 "the instruction changed before this purchase could use it; nothing was sent") from None

    async def _settle_instruction(self, instruction: dict[str, Any], state: str, **fields: Any) -> None:
        """Move an instruction this attempt took to its final state, only if it is still ours.

        Conditional on the version written when it was taken, so a state somebody else
        reached in between is never overwritten. That cannot happen through this code, which
        refuses to touch an instruction in use; if it does anyway, the other state stands
        and the conflict is logged.
        """
        try:
            await ledger.transition(instruction, state=state, **fields)
        except store.PreconditionFailed:
            logger.error("payments: an instruction in use changed underneath its purchase; its state was kept")
        except Exception:  # noqa: BLE001 - the purchase record still blocks a repeat
            logger.exception("payments: could not record the instruction's state")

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
        self._sessions[session] = principal
        try:
            await session.open()
        except BaseException:
            # A refused initialize is still recorded, with what (if anything) was DELETEd.
            await self._close(session, principal, "open_failed")
            raise
        return session

    async def _close(self, session: McpSession | None, principal: PaymentPrincipal | None, reason: str) -> Any:
        """Close ``session`` and record how that went. Never raises, except to propagate a
        cancellation: a cleanup failure must not replace the payment outcome it follows.

        The session stays in ``_sessions`` until its DELETE has answered or given up, so a
        close whose caller was cancelled is still awaited, within its bound, at shutdown.
        """
        if session is None:
            return None
        try:
            if reason == "completion" and session.token_expired:
                reason = "expiry"
        except Exception:  # noqa: BLE001 - a clock fault must not stop the DELETE
            logger.exception("payments: could not read the session token's expiry")
        try:
            closed = await session.close(reason)
        except asyncio.CancelledError:
            # session.close has already recorded an interim "close_unconfirmed"; record it
            # and let the cancellation through. The DELETE itself carries on.
            await self._audit_close(session, principal, session.close_result)
            raise
        except Exception:  # noqa: BLE001 - see the docstring
            logger.exception("payments: the MCP session close failed")
            closed = session.close_result or CloseResult(
                "close_unconfirmed", reason, None, session.ref, self._clock(),
            )
        self._sessions.pop(session, None)
        await self._audit_close(session, principal, closed)
        return closed

    async def _audit_close(
        self, session: McpSession, principal: PaymentPrincipal | None, closed: CloseResult | None,
    ) -> None:
        """The close, durably and in telemetry. Says "closed" only for an acknowledged DELETE."""
        if closed is None:
            return
        record = {
            "id": session.ref or f"mcps-unopened-{uuid.uuid4().hex[:12]}",
            "userId": principal.user_id if principal else "operator",
            "kind": "mcp_session",
            "owner": principal.owner() if principal else {"org": self.settings.visa_org_id},
            "purpose": session.token_purpose, "protocolVersion": session.protocol_version,
            "closeOutcome": closed.outcome, "closeReason": closed.reason,
            "closeHttpStatus": closed.http_status, "closeCancelled": closed.cancelled,
            "remoteDeletionConfirmed": closed.remote_deletion_confirmed,
            "remoteSessionPossible": closed.remote_session_possible,
            "createdAt": self._clock(),
        }
        try:
            await ledger.save_record(record)
        except Exception:  # noqa: BLE001 - an audit write must not mask the payment outcome
            logger.exception("payments: could not record the MCP session close")
        if closed.outcome == "not_opened":
            return
        try:
            telemetry.guardrail_event(
                "payment_session_closed" if closed.remote_deletion_confirmed else "payment_session_close_unconfirmed",
                action="recorded", detail=closed.outcome,
                remote_deletion_confirmed=closed.remote_deletion_confirmed,
            )
        except Exception:  # noqa: BLE001 - telemetry must not mask the payment outcome
            logger.exception("payments: could not emit the session-close event")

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

        Reached only from the assurance intake, never by a tool. The evidence must have been
        given to *create* an instruction for this hold, amount, merchant and card, and it is
        spent atomically before the one mutating call is sent: it backs at most one request,
        whatever the answer. Only an answer proved not executed records ``not_sent``; a tool
        error, a lost answer, or success without an instruction id is ``unknown``. Either
        way the hold's record stays, so the hold never gets a second instruction.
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
        doc_id = instruction_doc_id(str(hold["id"]))
        await self._spend(evidence, principal, used_by=doc_id)
        doc = {
            "id": doc_id, "userId": principal.user_id, "kind": "instruction",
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
        try:
            session = await self._open_session(principal, purpose=VIC)
            contract.require_callable("initiate-purchase-instruction", contract.assess(await session.list_tools(), pinned=self._pins()))
            answer = await session.call_tool("initiate-purchase-instruction", args, mutating=True)
        except (ContractError, McpError, TokenError, JwksError, VaultError) as exc:
            # Raised only before the one mutating call: opening, listing and the contract
            # check send nothing that creates. The record says so instead of "dispatching".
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
                     ledger.NOT_SENT if outcome == "not_executed" else ledger.UNKNOWN,
            "outcome": outcome, "instructionId": instruction_id,
            "correlation": answer.correlation_id or str((payload or {}).get("correlationId") or ""),
            "delivery": answer.delivery, "httpStatus": answer.http_status,
        })
        await ledger.save_record(doc)
        return doc

    async def cancel_instruction(self, *, hold_id: str, evidence: AssuranceEvidence | None) -> dict[str, Any]:
        """Cancel an instruction before money moves. One attempt, on fresh assurance.

        The evidence must have been given to *cancel* this instruction — its id, hold, card,
        amount and merchant — after it was created. It is spent atomically, and the
        instruction moves to ``cancelling`` only if nobody changed it since it was read, both
        before anything is sent; so two cancellations cannot both be sent, and neither can a
        cancellation and a purchase: a purchase moves it ``active`` → ``in_use`` the same
        way (:meth:`_take_instruction`), and whichever writes first wins. Only an answer
        proved not executed puts the instruction back to ``active``; a tool error or a lost
        answer leaves it ``cancel_unknown``, which no purchase can use. The last write is
        conditional too, so it never lands over a state somebody else reached.
        """
        principal = self._principal()
        doc = await store.read(ledger.CONTAINER, instruction_doc_id(hold_id), principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal):
            raise ledger.NoReplay("instruction_not_found", "no instruction for this hold")
        if doc.get("state") != "active":
            raise ledger.NoReplay("instruction_not_active", "the instruction is not active", state=str(doc.get("state")))
        evidence = assurance.check_fresh_for_change(
            evidence, principal=principal, instruction=doc, intent=assurance.INTENT_CANCEL, now=self._clock(),
        )
        await self._spend(evidence, principal, used_by=f"cancel:{doc['id']}")
        args = {"clientReferenceId": str(uuid.uuid4()), "instructionId": doc["instructionId"],
                "assuranceData": evidence.verification}
        try:
            doc = await ledger.transition(doc, state="cancelling", cancelFingerprint=ledger.fingerprint(args),
                                          cancelEvidenceId=evidence.evidence_id)
        except store.PreconditionFailed:
            raise ledger.NoReplay("instruction_changed", "the instruction changed while this cancellation was prepared") from None
        session = None
        try:
            session = await self._open_session(principal, purpose=VIC)
            contract.require_callable("cancel-purchase-instruction", contract.assess(await session.list_tools(), pinned=self._pins()))
            answer = await session.call_tool("cancel-purchase-instruction", args, mutating=True)
        except (ContractError, McpError, TokenError, JwksError, VaultError) as exc:
            # Raised before the one mutating call: nothing was sent, so it is ours to give back.
            try:
                await ledger.transition(doc, state="active", cancelFailure=getattr(exc, "code", "") or type(exc).__name__)
            except store.PreconditionFailed:
                logger.error("payments: an instruction being cancelled changed underneath the cancellation")
            raise
        finally:
            await self._close(session, principal, "cancellation")
        outcome = answer.outcome()
        final = {
            "state": {"succeeded": "cancelled", "not_executed": "active"}.get(outcome, "cancel_unknown"),
            "cancelOutcome": outcome, "cancelDelivery": answer.delivery, "cancelHttpStatus": answer.http_status,
        }
        try:
            return await ledger.transition(doc, **final)
        except store.PreconditionFailed:
            # Nothing in this code moves an instruction out of ``cancelling``; if something
            # did, its state stands and this answer is returned beside it, not over it.
            logger.error("payments: an instruction being cancelled changed underneath the cancellation")
            current = await store.read(ledger.CONTAINER, doc["id"], principal.user_id) or {}
            return {**current, "cancelOutcome": outcome}

    @staticmethod
    async def _spend(evidence: AssuranceEvidence, principal: PaymentPrincipal, *, used_by: str) -> None:
        """Spend single-use evidence, atomically, before the call it authorizes is sent."""
        if not await ledger.consume(f"assure-{evidence.evidence_id}", user_id=principal.user_id,
                                    used_by=used_by, owner=principal.owner()):
            raise AssuranceError("assurance_already_used", "the evidence was already spent")

    # -- execution --------------------------------------------------------------------

    async def execute(self, purchase: Purchase) -> PaymentOutcome:
        """Pay for ``purchase``. Called only after a successful preflight and redemption."""
        principal = self._principal()
        try:
            claim = await ledger.claim(
                business_ref=purchase.business_ref, principal=principal,
                purchase=purchase.summary(), provider=self.name, recovery=purchase.recovery,
            )
        except ledger.NoReplay as exc:
            return await self._refused_repeat(purchase, principal, exc)
        refs = {"ledger": str(claim.doc["id"]), "attempt": str(claim.attempt)}
        session: McpSession | None = None
        close_reason = "completion"
        try:
            if await self._instruction(principal, purchase) is None:
                raise AssuranceError("payment_assurance_required", "no active instruction for this hold")
            session = await self._open_session(principal, purpose=VIC)
            tools = contract.assess(await session.list_tools(), pinned=self._pins())
            for name in PURCHASE_TOOLS:
                contract.require_callable(name, tools)
            # Taken only now, immediately before anything is sent on it. A cancellation that
            # finished while the session was opening has already moved it out of ``active``.
            instruction = await self._take_instruction(principal, purchase, claim)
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
        """Report an attempt something interrupted, from what the steps prove about money.

        An authorization that had already been granted stays granted: the outcome is
        ``authorized`` and the order is written, because the money is held whatever failed
        afterwards. That failure is recorded beside it, not instead of it.
        """
        state, exposure = self._state_after_error(claim)
        # A processor answer that is known — granted or refused — is still owed to Visa.
        owed = {"report": "pending"} if state in (ledger.AUTHORIZED, ledger.DECLINED) and not claim.doc.get("report") else {}
        try:
            await ledger.settle(claim, state=state, exposure=exposure, failure=code, **owed)
        except Exception:  # noqa: BLE001 - the record still says dispatching, which blocks
            logger.exception("payments: could not record an interrupted attempt")
        if state == ledger.AUTHORIZED:
            transaction = self._authorized_transaction(claim)
            if transaction:
                refs["processorTransactionId"] = transaction
            return PaymentOutcome(
                self.name, False, "authorized", "HELD",
                "Authorized in the Cybersource sandbox (not captured). A later step failed and is "
                "recorded for follow-up; it does not change the authorization.",
                code=code, references=refs,
            )
        status = {ledger.NOT_SENT: "not_sent", ledger.FAILED_SAFE: "failed_safe"}.get(state, "unknown")
        return PaymentOutcome(self.name, False, status, exposure, message, code=code, references=refs)

    @staticmethod
    def _authorized_transaction(claim: ledger.Claim) -> str:
        for step in reversed(claim.doc.get("steps") or []):
            if step.get("op") == "authorize" and step.get("processorTransactionId"):
                return str(step["processorTransactionId"])
        return str(claim.doc.get("processorTransactionId") or "")

    @staticmethod
    def _state_after_error(claim: ledger.Claim) -> tuple[str, str]:
        """Where an interrupted attempt stands, from the steps that actually ran.

        Money first, and monotonic: a granted authorization is ``authorized``/``HELD``
        whatever happened to reporting, auditing or cleanup after it; one answered as held
        for review or partially granted is ``unknown``/``HELD``; one begun with no answer,
        or answered without proof, is ``unknown``/``POSSIBLE``; one the processor refused
        outright is ``declined``. Without an authorization: nothing sent is ``not_sent``;
        any step without a proven outcome is ``unknown``; a credential issued and never
        used is ``failed_safe``.
        """
        doc = claim.doc
        if doc.get("state") == ledger.AUTHORIZED:
            return ledger.AUTHORIZED, "HELD"
        steps = doc.get("steps") or []
        authorizations = [s for s in steps if s.get("op") == "authorize"]
        if authorizations:
            answered = str(authorizations[-1].get("state") or "")
            exposure = str(authorizations[-1].get("exposure") or "")
            if answered == "authorized":
                return ledger.AUTHORIZED, "HELD"
            if exposure == "HELD":
                return ledger.UNKNOWN, "HELD"
            if exposure == "NOT_AUTHORIZED":
                return ledger.DECLINED, "NOT_AUTHORIZED"
            if answered == "not_sent":
                return ledger.FAILED_SAFE, "NONE"
            return ledger.UNKNOWN, "POSSIBLE"
        if all(s.get("state") == "not_executed" for s in steps):
            return ledger.NOT_SENT, "NONE"
        if any(s.get("state") != "succeeded" for s in steps):
            return ledger.UNKNOWN, "NONE"
        return ledger.FAILED_SAFE, "NONE"

    async def _refused_repeat(
        self, purchase: Purchase, principal: PaymentPrincipal, refusal: ledger.NoReplay,
    ) -> PaymentOutcome:
        """A repeat the ledger refused: nothing new was sent, and what the earlier attempt holds.

        A refusal describes *this* call only. The attempt that blocks it is reported as it
        stands — still unknown, with what it may hold, or authorized and held — with its
        exact references, so a refusal to send again is never read as "nothing is held".
        Never committed: an order or booking is written by the attempt that paid, or
        recovered from its record, never by a later approval. A record that is someone
        else's says nothing about this caller's money and is not described.
        """
        refs = {"ledger": ledger.purchase_doc_id(purchase.business_ref), "newAttempt": "not_sent"}
        try:
            existing = await ledger.read(purchase.business_ref, principal.user_id)
        except Exception:  # noqa: BLE001 - an unreadable record is an unknown, never a "none"
            logger.exception("payments: could not read the purchase record that refused a repeat")
            existing = None
        if refusal.code == "payment_ledger_owner_mismatch" or (
            existing and not same_owner(existing.get("owner"), principal, same_session=False)
        ):
            return PaymentOutcome(self.name, False, "not_sent", "NONE", str(refusal), code=refusal.code,
                                  references=refs, new_attempt=False)
        if not existing:
            return PaymentOutcome(
                self.name, False, "unknown", "POSSIBLE",
                "An earlier payment record for this purchase exists but could not be read. Nothing new "
                "was sent; it is reconciled, not repeated.", code=refusal.code, references=refs, new_attempt=False)
        refs["attempt"] = str(existing.get("attempt") or "")
        transaction = self._authorized_transaction(ledger.Claim(existing))
        if transaction:
            refs["processorTransactionId"] = transaction
        authorizations = [s for s in existing.get("steps") or [] if s.get("op") == "authorize"]
        if authorizations and authorizations[-1].get("clientReference"):
            refs["transactionReference"] = str(authorizations[-1]["clientReference"])
        if existing.get("report"):
            refs["report"] = str(existing["report"])
        if existing.get("state") == ledger.AUTHORIZED:
            return PaymentOutcome(
                self.name, False, "authorized", "HELD",
                "An earlier payment for this purchase was authorized and is held (not captured). Nothing "
                "new was sent and nothing was charged again.",
                code=refusal.code, references=refs, new_attempt=False)
        exposure = self._exposure_of(existing)
        return PaymentOutcome(
            self.name, False, "unknown", exposure,
            "An earlier payment attempt for this purchase has no known outcome"
            + (" and may be holding money" if exposure in ("HELD", "POSSIBLE") else "")
            + ". Nothing new was sent; it is reconciled, not repeated.",
            code=refusal.code, references=refs, new_attempt=False)

    @staticmethod
    def _exposure_of(doc: dict[str, Any]) -> str:
        """What a purchase record may be holding: never less than its steps or history show.

        An attempt reversed on the processor's word holds nothing, whatever its steps say.
        """
        entries = [e for e in [doc, *(doc.get("history") or [])] if e.get("state") != ledger.REVERSED]
        authorizations = [s for e in entries for s in e.get("steps") or [] if s.get("op") == "authorize"]
        if doc.get("exposure") == "HELD" or any(
            s.get("state") == "authorized" or s.get("exposure") == "HELD" for s in authorizations
        ):
            return "HELD"
        if (
            doc.get("state") == ledger.DISPATCHING or doc.get("exposure") == "POSSIBLE"
            or any(ledger.money_may_be_held(e) for e in entries)
        ):
            # A record still dispatching may be another attempt in flight right now.
            return "POSSIBLE"
        exposure = str(doc.get("exposure") or "")
        return exposure if exposure in ("NONE", "NOT_AUTHORIZED") else "POSSIBLE"

    async def _issue_authorize_report(
        self, session: McpSession, claim: ledger.Claim, purchase: Purchase,
        instruction: dict[str, Any], refs: dict[str, str],
    ) -> PaymentOutcome:
        merchant = self._merchant()
        transaction_ref = claim.transaction_reference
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
        try:
            step = await ledger.begin_step(claim, "issue_credentials", request_fingerprint=ledger.fingerprint(request),
                                           client_reference=request["clientReferenceId"])
        except BaseException:
            # Not recorded, so not sent: the instruction was taken for nothing and is let go.
            await self._settle_instruction(instruction, "active", usedBy="", releasedAt=self._clock())
            raise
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
        if outcome == "not_executed":
            await self._settle_instruction(instruction, "active", usedBy="", releasedAt=self._clock())
        else:
            # Local bookkeeping, not a statement about Visa's record: once a credential
            # was issued, or may have been, this instruction never backs another request.
            await self._settle_instruction(instruction, "used" if outcome == "succeeded" else "in_doubt",
                                           usedAt=self._clock())
        if outcome == "not_executed":
            await ledger.settle(claim, state=ledger.NOT_SENT, exposure="NONE")
            return PaymentOutcome(self.name, False, "not_sent", "NONE",
                                  "Visa did not issue a payment credential; nothing was charged.",
                                  code="credential_not_issued", references=refs)
        if outcome != "succeeded":
            # Unknown, or a tool that ran and reported an error: either may have issued a
            # credential before failing. No money moved — nothing was authorized — and the
            # request is never repeated for this purchase.
            await ledger.settle(claim, state=ledger.UNKNOWN, exposure="NONE")
            return PaymentOutcome(self.name, False, "unknown", "NONE",
                                  "It is not known whether Visa issued the payment credential. Nothing "
                                  "was charged with it, and it is not requested again.",
                                  code="credential_tool_error" if outcome == "tool_error" else "credential_outcome_unknown",
                                  references=refs)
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
            reference=transaction_ref, amount=purchase.amount, currency=purchase.currency,
            credential=credential,
        )
        fingerprint = ledger.fingerprint({
            "reference": transaction_ref, "amount": purchase.amount, "currency": purchase.currency,
            "attempt": claim.attempt,
        })
        try:
            step = await ledger.begin_step(claim, "authorize", request_fingerprint=fingerprint,
                                           client_reference=transaction_ref)
            answer_p = await processor.authorize(client, payload_to_send)
        finally:
            await _close_client(client)
            payload_to_send.clear()
            del credential
        result = processor.classify_authorization(answer_p)
        state, status, exposure, message = self._money_after_authorization(result)
        if result.transaction_id:
            refs["processorTransactionId"] = result.transaction_id
        owes_report = status in ("authorized", "declined")
        # What the report to Visa is built from, kept with the money so a report that never
        # left can be delivered later from exactly this. Allowlisted: no credential, ever.
        report_inputs = ledger.report_inputs(
            instructionId=instruction["instructionId"], transactionReferenceId=transaction_ref,
            transactionStatus="APPROVED" if result.state == "AUTHORIZED" else "DECLINED",
            amount=purchase.amount, currency=purchase.currency,
            responseCode=result.response_code, authorizationCode=result.approval_code,
            orderId=purchase.business_ref,
            orderStatus="PENDING" if result.state == "AUTHORIZED" else "CANCELLED",
            merchantName=self._merchant()["name"], processedAt=str(int(self._clock())),
        ) if owes_report else {}

        # The processor's answer is the money truth. It is recorded before anything else is
        # attempted — each write on its own, so one failing does not skip the other — and
        # nothing after this point, reporting, auditing or cleanup, can change it.
        try:
            await ledger.end_step(claim, step, state=result.state.lower(), exposure=result.exposure,
                                  processorTransactionId=result.transaction_id, reason=result.reason,
                                  correlation=answer_p.correlation_id, httpStatus=answer_p.status)
        except Exception:  # noqa: BLE001 - the stored record still blocks; see _state_after_error
            logger.exception("payments: could not record the authorization's answer")
        try:
            await ledger.settle(claim, state=state, exposure=exposure,
                                processorTransactionId=result.transaction_id,
                                report="pending" if owes_report else "not_applicable",
                                **({"reportInputs": report_inputs} if report_inputs else {}))
        except Exception:  # noqa: BLE001 - as above
            logger.exception("payments: could not record the payment's state")

        report = "not_applicable"
        if owes_report:
            report = await self._report(session, claim, report_inputs)
            try:
                await ledger.record_report(claim, report)
            except Exception:  # noqa: BLE001 - reporting is tracked apart from the money
                logger.exception("payments: could not record the report's state")
        refs["report"] = report
        return PaymentOutcome(self.name, False, status, exposure, message,
                              code=(result.reason or "").lower(), references=refs)

    @staticmethod
    def _money_after_authorization(result: processor.ProcessorResult) -> tuple[str, str, str, str]:
        """Ledger state, outcome status, exposure and wording for one processor answer."""
        if result.state == "AUTHORIZED":
            return ledger.AUTHORIZED, "authorized", "HELD", "Authorized in the Cybersource sandbox (not captured)."
        if result.exposure == "NOT_AUTHORIZED":
            return ledger.DECLINED, "declined", "NOT_AUTHORIZED", "The payment was declined; nothing is held."
        if result.state == "NOT_SENT":
            return ledger.NOT_SENT, "not_sent", "NONE", "The authorization was not sent; nothing was charged."
        return (ledger.UNKNOWN, "unknown", result.exposure,
                "The payment's outcome is not known. It is not attempted again; it is reconciled "
                "from the processor's records.")

    #: The report inputs a confirmations request cannot be built without.
    _REPORT_REQUIRED = ("instructionId", "transactionReferenceId", "transactionStatus", "amount", "currency",
                        "orderId", "orderStatus", "merchantName", "processedAt")

    @staticmethod
    def _report_request(inputs: dict[str, str]) -> dict[str, Any]:
        """The confirmations request, built only from the allowlisted report inputs."""
        amount = {"transactionAmount": inputs["amount"], "transactionCurrencyCode": inputs["currency"]}
        payment: dict[str, Any] = {
            "transactionType": "PURCHASE",
            "transactionStatus": inputs["transactionStatus"],
            "transactionTimestamp": inputs["processedAt"],
            "transactionAmount": amount,
            "cardEntryMode": "ECOMMERCE",
        }
        if inputs.get("responseCode"):
            payment["responseCode"] = inputs["responseCode"]
        if inputs.get("authorizationCode"):
            payment["authorizationCode"] = inputs["authorizationCode"]
        return {
            "clientReferenceId": str(uuid.uuid4()),
            "instructionId": inputs["instructionId"],
            "confirmationData": [{
                "transactionReferenceId": inputs["transactionReferenceId"],
                "paymentConfirmationData": payment,
                "orderData": {"orderId": inputs["orderId"], "orderStatus": inputs["orderStatus"],
                              "orderDate": inputs["processedAt"], "transactionAmount": amount},
                "merchantData": {"merchantName": inputs["merchantName"]},
            }],
        }

    async def _report(
        self, session: McpSession, claim: ledger.Claim, inputs: dict[str, str], *, earlier: int | None = None,
    ) -> str:
        """Report the processor's real outcome to Visa. One attempt; fields only as received.

        ``earlier`` names an earlier attempt's carried report, so its step is recorded there."""
        request = self._report_request(inputs)
        try:
            step = await ledger.begin_step(claim, "report", request_fingerprint=ledger.fingerprint(request),
                                           client_reference=request["clientReferenceId"], earlier=earlier)
        except Exception:  # noqa: BLE001 - not recorded, so not sent: still owed to Visa
            logger.exception("payments: could not record the report step; the report was not sent")
            return "not_reported"
        try:
            answer = await session.call_tool("confirmations", request, mutating=True)
            outcome = answer.outcome()
            delivery, status, correlation = answer.delivery, answer.http_status, answer.correlation_id
        except Exception:  # noqa: BLE001 - it may have left; an uncertain report is never resent
            logger.exception("payments: the report call failed after it was recorded")
            outcome, delivery, status, correlation = "unknown", "sent_unknown", None, ""
        try:
            await ledger.end_step(claim, step, state=outcome, earlier=earlier, delivery=delivery,
                                  httpStatus=status, correlation=correlation)
        except Exception:  # noqa: BLE001 - the returned state still says what happened
            logger.exception("payments: could not record the report's answer")
        return {"succeeded": "reported", "not_executed": "not_reported"}.get(outcome, "report_" + outcome)

    # -- reconciliation ---------------------------------------------------------------

    async def reconcile(self, business_ref: str) -> dict[str, Any]:
        """Settle an unknown authorization from the processor's own records. Read-only.

        Settles ``authorized`` only on consistent lifecycle evidence:

        * a valid transaction id the attempt already received is retrieved, and the record
          must name that same id (a stored value that is not a transaction id is never put
          in a path, compared or trusted: it is noted, and the search decides);
        * the search by this attempt's exact reference must answer, so related records can
          be seen;
        * exactly one record matches the attempt in every respect
          :func:`processor.authorization_mismatches` checks — exact reference, our merchant,
          an ``ics_auth`` that succeeded, the purchase's amount and currency, nothing
          reversing, voiding, refunding or capturing it, no partial amount — and it is the
          known transaction when there is one;
        * no *other* record concerns the attempt: none carries its reference and none names
          the matching authorization. A related reversal, void, refund or capture means the
          current exposure is not established; any other related record is ambiguity;
        * the authorization's own Transaction Details record — retrieved by its id when the
          search found it, because a search summary is an index entry and not the record —
          names the same id, still matches in every respect, and links to no related
          transaction (:func:`processor.linked_transactions`).

        Anything else leaves it unresolved, noted on the record with the reasons. An empty
        search settles nothing either, because indexes lag and absence is not proof.
        Records about other references, naming nothing of ours, are ignored. Nothing is ever
        sent that could create, change or reverse a payment.
        """
        principal = self._principal()
        doc = await ledger.read(business_ref, principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
            return {"reconciled": False, "reason": "not_found"}
        if doc.get("state") not in ledger.BLOCKING:
            return {"reconciled": False, "reason": "not_unknown", "state": doc.get("state")}
        authorizations = [s for s in doc.get("steps") or [] if s.get("op") == "authorize"]
        if not authorizations:
            # The unknown is about Visa's credential issuance; no authorization was sent,
            # so the processor's records cannot settle it either way.
            return {"reconciled": False, "reason": "no_authorization_attempted"}
        step = authorizations[-1]
        reference = str(step.get("clientReference") or "")
        purchase = doc.get("purchase") or {}
        amount, currency = str(purchase.get("amount") or ""), str(purchase.get("currency") or "")
        if not reference or not amount or not currency:
            return {"reconciled": False, "reason": "attempt_not_identifiable"}

        creds = await self.processor_credentials()
        client = processor.SandboxClient(creds, transport=self._processor_transport,
                                         timeout_s=self.settings.call_timeout_s, clock=self._clock)
        try:
            return await self._reconcile_from_records(
                client, creds.merchant_id, principal, doc, step, reference=reference, amount=amount, currency=currency)
        finally:
            await _close_client(client)

    async def _details(self, client: processor.SandboxClient, transaction_id: str) -> dict[str, Any] | None:
        """One Transaction Details record, read-only, or ``None`` if it was not read."""
        answer = await self._read_with_retries(lambda: processor.retrieve(client, transaction_id))
        return answer.body if answer.ok and isinstance(answer.body, dict) else None

    async def _reconcile_from_records(
        self, client: processor.SandboxClient, merchant_id: str, principal: PaymentPrincipal,
        doc: dict[str, Any], step: dict[str, Any], *, reference: str, amount: str, currency: str,
    ) -> dict[str, Any]:
        """The evaluation behind :meth:`reconcile`, with the processor client open."""
        stored = str(step.get("processorTransactionId") or "")
        known = stored if processor.TRANSACTION_ID.fullmatch(stored) else ""
        retrieved = await self._details(client, known) if known else None
        searched: list[dict[str, Any]] | None = None
        answer = await self._read_with_retries(lambda: processor.search_by_reference(client, reference))
        if answer.ok and isinstance(answer.body, dict):
            embedded = answer.body.get("_embedded") or {}
            searched = [h for h in embedded.get("transactionSummaries") or [] if isinstance(h, dict)]

        claim = ledger.Claim(doc)
        note: dict[str, Any] = {"at": self._clock(), "reference": reference, "knownTransaction": known,
                                "retrieved": retrieved is not None, "searched": searched is not None}
        if stored and not known:
            note["storedTransactionInvalid"] = True

        async def unresolved(reason: str, **extra: Any) -> dict[str, Any]:
            note.update({"reason": reason, **extra})
            try:
                await ledger.append_note(claim, "reconciliation", note)
            except Exception:  # noqa: BLE001 - the look is returned even if not recorded
                logger.exception("payments: could not record a reconciliation look")
            return {"reconciled": False, "reason": reason, **extra}

        if retrieved is not None and str(retrieved.get("id") or "") != known:
            return await unresolved("retrieved_id_mismatch", returnedTransaction=str(retrieved.get("id") or "")[:64])
        if searched is None:
            return await unresolved("lifecycle_not_checked")
        records = ([retrieved] if retrieved is not None else []) + [
            h for h in searched if retrieved is None or str(h.get("id") or "") != known
        ]
        verdicts = [
            processor.authorization_mismatches(r, reference=reference, merchant_id=merchant_id,
                                               amount=amount, currency=currency)
            for r in records
        ]
        matches = [r for r, misses in zip(records, verdicts) if not misses]
        rejected = [{"transactionId": str(r.get("id") or "")[:64], "mismatches": m}
                    for r, m in zip(records, verdicts) if m][:10]
        note.update({"candidates": len(records), "matches": len(matches), "rejected": rejected})
        if len(matches) != 1:
            return await unresolved("multiple_matches" if len(matches) > 1 else "no_exact_match",
                                    candidates=len(records), matches=len(matches), rejected=rejected)
        authorization = matches[0]
        transaction = str(authorization.get("id") or "")
        if known and transaction != known:
            return await unresolved("known_transaction_not_matched", candidates=len(records), matches=1)
        related = processor.related_records(records, authorization, reference=reference)
        if related:
            undone = any(processor.undoes_authorization(r) for r in related)
            return await unresolved(
                "related_lifecycle_record" if undone else "ambiguous_related_records",
                related=[str(r.get("id") or "")[:64] for r in related][:10], candidates=len(records), matches=1,
            )
        # The Details record is the transaction's own, and the only one that carries its
        # lifecycle links. A known id was retrieved above; one found only by search is read
        # now. A known id that could not be read is not read twice: it stays unresolved.
        if retrieved is not None:
            details = retrieved
        elif known or not processor.TRANSACTION_ID.fullmatch(transaction):
            return await unresolved("lifecycle_not_checked", transactionId=transaction[:64])
        else:
            details = await self._details(client, transaction)
            if details is None:
                return await unresolved("lifecycle_not_checked", transactionId=transaction)
            if str(details.get("id") or "") != transaction:
                return await unresolved("retrieved_id_mismatch", transactionId=transaction,
                                        returnedTransaction=str(details.get("id") or "")[:64])
            misses = processor.authorization_mismatches(details, reference=reference, merchant_id=merchant_id,
                                                        amount=amount, currency=currency)
            if misses:
                return await unresolved("details_do_not_match", transactionId=transaction, mismatches=misses)
        linked = processor.linked_transactions(details)
        if linked:
            return await unresolved("linked_related_transactions", transactionId=transaction, linked=linked[:10])
        source = "retrieve" if retrieved is not None else "search"
        claim.doc.setdefault("reconciliation", []).append({**note, "transactionId": transaction, "settled": True,
                                                           "source": source, "details": True})
        # An outcome nobody knew could not be reported; now that it is known, it is owed to
        # Visa, from the inputs this attempt can still name. No processor code is invented.
        owed = claim.doc.get("report")
        settle_fields: dict[str, Any] = {
            "reconciled": True, "processorTransactionId": transaction,
            "report": "pending" if owed in (None, "", "not_applicable") else owed,
        }
        inputs = await self._reconciled_report_inputs(principal, doc, reference, step)
        if inputs:
            settle_fields["reportInputs"] = inputs
        await ledger.settle(claim, state=ledger.AUTHORIZED, exposure="HELD", **settle_fields)
        return {"reconciled": True, "state": ledger.AUTHORIZED, "transactionId": transaction, "source": source}

    async def _reconciled_report_inputs(
        self, principal: PaymentPrincipal, doc: dict[str, Any], reference: str, step: dict[str, Any],
    ) -> dict[str, str]:
        """Report inputs for an authorization known only from reconciliation: what this
        attempt can name itself. The processor's own response codes were never received, so
        they are left out rather than made up. Empty if the instruction cannot be read."""
        purchase = doc.get("purchase") or {}
        hold = str(purchase.get("holdId") or "")
        instruction = await store.read(ledger.CONTAINER, instruction_doc_id(hold), principal.user_id) if hold else None
        if not instruction or not instruction.get("instructionId"):
            return {}
        inputs = ledger.report_inputs(
            instructionId=instruction["instructionId"], transactionReferenceId=reference,
            transactionStatus="APPROVED", amount=purchase.get("amount"), currency=purchase.get("currency"),
            orderId=doc.get("businessRef"), orderStatus="PENDING", merchantName=self._merchant()["name"],
            processedAt=str(int(float(step.get("startedAt") or self._clock()))),
        )
        return inputs if all(inputs.get(k) for k in self._REPORT_REQUIRED) else {}

    @staticmethod
    async def _read_with_retries(read: Callable[[], Awaitable[processor.ProviderAnswer]], attempts: int = 3) -> processor.ProviderAnswer:
        """A read-only processor call, retried within a bound when it did not get an answer."""
        answer = await read()
        for _ in range(attempts - 1):
            if answer.ok or (answer.delivery == processor.ANSWERED and answer.status is not None and answer.status < 500):
                break
            answer = await read()
        return answer

    # -- lifecycle --------------------------------------------------------------------

    async def reverse(self, business_ref: str) -> dict[str, Any]:
        """Release this customer's held sandbox authorization. Never a tool.

        A reversal creates a processor record and has no idempotency either, so it is sent
        at most once per authorization unless an earlier try is proved not to have been
        sent: the step is written, conditional on the record not having changed since it
        was read, before anything is sent. ``reversed`` — the only state that lets the
        purchase be attempted again — is written only on the processor's answer that the
        authorization is reversed. Anything else leaves it ``authorized`` and the reversal
        recorded as unresolved. Reporting the reversal to Visa is not implemented: what
        ``confirmations`` expects for one has not been observed, so it is recorded as owed.
        """
        principal = self._principal()
        doc = await ledger.read(business_ref, principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
            return {"reversed": False, "reason": "not_found"}
        if doc.get("state") != ledger.AUTHORIZED:
            return {"reversed": False, "reason": "not_authorized", "state": doc.get("state")}
        steps = doc.get("steps") or []
        if any(s.get("op") == "reverse" and s.get("state") != "not_sent" for s in steps):
            return {"reversed": False, "reason": "reversal_outcome_unknown"}
        authorizations = [s for s in steps if s.get("op") == "authorize"]
        transaction = self._authorized_transaction(ledger.Claim(doc))
        reference = str((authorizations[-1] if authorizations else {}).get("clientReference") or "")
        amount = str((doc.get("purchase") or {}).get("amount") or "")
        if not transaction or not reference or not amount or not processor.TRANSACTION_ID.fullmatch(transaction):
            return {"reversed": False, "reason": "authorization_not_identifiable"}
        creds = await self.processor_credentials()
        claim = ledger.Claim(doc)
        try:
            step = await ledger.begin_step(
                claim, "reverse", client_reference=reference,
                request_fingerprint=ledger.fingerprint({"transaction": transaction, "amount": amount}),
            )
        except store.PreconditionFailed:
            return {"reversed": False, "reason": "reversal_in_progress"}
        client = processor.SandboxClient(creds, transport=self._processor_transport,
                                         timeout_s=self.settings.call_timeout_s, clock=self._clock)
        try:
            answer = await processor.reverse(client, transaction, reference=reference, amount=amount)
        finally:
            await _close_client(client)
        verdict = processor.classify_reversal(answer)
        await ledger.end_step(claim, step, state=verdict.lower(), httpStatus=answer.status,
                              correlation=answer.correlation_id)
        if verdict == "REVERSED":
            await ledger.settle(claim, state=ledger.REVERSED, exposure="NONE", reversalReport="not_implemented")
            return {"reversed": True, "state": ledger.REVERSED, "report": "not_implemented"}
        return {"reversed": False, "reason": "reversal_not_sent" if verdict == "NOT_SENT" else "reversal_unresolved"}

    async def committed_purchase(self, business_ref: str) -> dict[str, Any]:
        """What writing a paid order or booking needs, from this caller's record. Read-only.

        ``authorized`` only for a record whose money is authoritatively authorized — by the
        processor's own answer, or an exact reconciliation — and that carries the recovery
        record its claim stored before anything was sent: the exact purchase and consent.
        With it, the payment record the order is written with. An attempt whose outcome is
        unknown stays ``unknown``; a record that holds no payment is ``not_committed``.
        Never sends anything, and never authorizes again.
        """
        principal = self._principal()
        doc = await ledger.read(business_ref, principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
            return {"state": "not_found"}
        state = doc.get("state")
        if state != ledger.AUTHORIZED:
            if state in ledger.REOPENABLE and not any(
                ledger.money_may_be_held(e) for e in [doc, *(doc.get("history") or [])]
            ):
                return {"state": "not_committed", "ledgerState": state}
            return {"state": "unknown", "ledgerState": state, "exposure": self._exposure_of(doc)}
        recovery = doc.get("recovery")
        if not isinstance(recovery, dict) or not recovery:
            return {"state": "unrecoverable", "reason": "no_recovery_record"}
        refs = {"ledger": str(doc["id"]), "attempt": str(doc.get("attempt") or "")}
        transaction = self._authorized_transaction(ledger.Claim(doc))
        if transaction:
            refs["processorTransactionId"] = transaction
        authorizations = [s for s in doc.get("steps") or [] if s.get("op") == "authorize"]
        if authorizations and authorizations[-1].get("clientReference"):
            refs["transactionReference"] = str(authorizations[-1]["clientReference"])
        if doc.get("report"):
            refs["report"] = str(doc["report"])
        payment = PaymentOutcome(self.name, False, "authorized", "HELD",
                                 "Authorized in the Cybersource sandbox (not captured).",
                                 code="recovered_from_ledger", references=refs).record()
        return {"state": "authorized", "recovery": copy.deepcopy(recovery), "payment": payment,
                "holdId": str((doc.get("purchase") or {}).get("holdId") or "")}

    def _undeliverable(self, holder: dict[str, Any]) -> str:
        """Why one attempt's outcome report cannot be delivered by hand now, or ``""``.

        ``holder`` is the purchase record for its current attempt, or an earlier attempt's
        carried report: both carry the attempt's ``report``, report ``steps``, money
        ``state`` and ``reportInputs``."""
        if str(holder.get("report") or "") not in ledger.REPORT_DELIVERABLE:
            return "report_not_deliverable"
        if any(s.get("op") == "report" and s.get("state") != "not_executed" for s in holder.get("steps") or []):
            return "report_may_have_been_sent"
        if holder.get("state") not in (ledger.AUTHORIZED, ledger.DECLINED):
            return "outcome_not_reportable"
        inputs = holder.get("reportInputs")
        if (
            not isinstance(inputs, dict) or set(inputs) - ledger.REPORT_INPUT_FIELDS
            or not all(inputs.get(k) for k in self._REPORT_REQUIRED)
        ):
            return "report_inputs_missing"
        return ""

    async def deliver_owed_report(self, business_ref: str) -> dict[str, Any]:
        """Deliver an outcome report that is owed and provably never sent. Manual, never scheduled.

        Each attempt of the purchase is considered — earlier attempts' reports, carried across
        a retry, first, then the current attempt's — and the oldest deliverable one is sent:
        one report per call; ``remaining`` says how many more are deliverable. Only a report
        that is ``pending`` (never attempted) or ``not_reported`` (an attempt that never
        left), with no report step that may have reached Visa, for an attempt authorized or
        declined, and with the allowlisted inputs stored beside its money. The report is
        claimed first, with a write conditional on the record not having changed since it was
        read, so two deliveries cannot both send it. One attempt; its answer is recorded like
        any other. A report whose outcome is unknown, or was a tool error, or whose step is
        still dispatching, is never sent again. Refused while a purchase attempt is in flight
        on the record, whose writes this would otherwise disturb. Sends nothing until Visa's
        ``confirmations`` schema has been observed and pinned.
        """
        principal = self._principal()
        doc = await ledger.read(business_ref, principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
            return {"delivered": False, "reason": "not_found"}
        if doc.get("state") == ledger.DISPATCHING:
            return {"delivered": False, "reason": "attempt_in_progress", "attempt": int(doc.get("attempt") or 1)}
        slots: list[tuple[int | None, dict[str, Any]]] = [
            (i, e) for i, e in enumerate(doc.get(ledger.EARLIER_REPORTS) or []) if isinstance(e, dict)
        ] + [(None, doc)]
        verdicts = [(earlier, holder, self._undeliverable(holder)) for earlier, holder in slots]
        ready = [(earlier, holder) for earlier, holder, why in verdicts if not why]
        if not ready:
            # Why not: for the oldest report still outstanding, else for the current attempt's.
            owed = [(holder, why) for _, holder, why in verdicts if holder.get("report") in ledger.REPORT_OUTSTANDING]
            holder, why = owed[0] if owed else (doc, verdicts[-1][2])
            return {"delivered": False, "reason": why, "report": str(holder.get("report") or ""),
                    "attempt": int(holder.get("attempt") or 1)}
        earlier, holder = ready[0]
        report, attempt, inputs = str(holder["report"]), int(holder.get("attempt") or 1), dict(holder["reportInputs"])
        try:
            if earlier is None:
                doc = await ledger.transition(doc, report="reporting", reportClaimedAt=self._clock())
            else:
                entries = copy.deepcopy(doc[ledger.EARLIER_REPORTS])
                entries[earlier].update(report="reporting", reportClaimedAt=self._clock())
                doc = await ledger.transition(doc, **{ledger.EARLIER_REPORTS: entries})
        except store.PreconditionFailed:
            return {"delivered": False, "reason": "report_in_progress", "report": report, "attempt": attempt}
        claim = ledger.Claim(doc)
        session: McpSession | None = None
        try:
            try:
                session = await self._open_session(principal, purpose=VIC)
                contract.require_callable("confirmations", contract.assess(await session.list_tools(), pinned=self._pins()))
            except Exception as exc:  # noqa: BLE001 - nothing before the report call can send it
                # Nothing was sent, so the claim is given back exactly as it was.
                code = getattr(exc, "code", "") or type(exc).__name__
                try:
                    await ledger.record_report(claim, report, earlier=earlier, reportFailure=code)
                except Exception:  # noqa: BLE001 - "reporting" stays, which blocks a resend
                    logger.exception("payments: could not release an unsent report claim")
                return {"delivered": False, "reason": code, "report": report, "attempt": attempt}
            outcome = await self._report(session, claim, inputs, earlier=earlier)
        finally:
            await self._close(session, principal, "completion")
        try:
            await ledger.record_report(claim, outcome, earlier=earlier)
        except Exception:  # noqa: BLE001 - the returned state still says what happened
            logger.exception("payments: could not record a delivered report's state")
        return {"delivered": outcome == "reported", "report": outcome, "attempt": attempt, "remaining": len(ready) - 1}


_provider: Any = None

_T = TypeVar("_T")
#: Payment steps running through :func:`run_to_completion`. Shutdown waits for them, within
#: :data:`SHUTDOWN_WAIT_S`, before it closes the sessions and the store they use.
_running: set[asyncio.Future[Any]] = set()
#: Bounded, because shutdown must still close sessions and the store before the platform
#: stops the container.
SHUTDOWN_WAIT_S = 25.0


async def run_to_completion(work: Awaitable[_T]) -> _T:
    """Await ``work`` to its end even if the caller is cancelled.

    For the one step that must not be split: a payment and the order or booking it pays
    for. Once a consent hold is redeemed, a cancelled turn — a closed browser, a stream
    deadline — must not leave money authorized with nothing written for it. ``work`` runs
    as its own task; the caller's cancellation stops the caller only, and the work finishes
    behind it, where the store's read-only reconciliation finds what it wrote. A graceful
    shutdown waits for it, within a bound (:func:`shutdown`). A process that dies part-way
    is not covered by this: the ledger's blocking states stop the purchase being attempted
    again, and an order or booking an authorized payment paid for is then written by the
    owned recovery, from the record stored with the ledger claim.
    """
    task = asyncio.ensure_future(work)
    _running.add(task)
    task.add_done_callback(_running.discard)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_note_unattended)
        raise


def _note_unattended(task: asyncio.Future[Any]) -> None:
    """Log how work finished after the caller that started it had been cancelled."""
    if task.cancelled():
        logger.warning("payments: a payment step left running after its turn was cancelled was itself cancelled")
        return
    failure = task.exception()
    if failure is not None:
        logger.error("payments: a payment step finished after its turn was cancelled, and failed",
                     exc_info=(type(failure), failure, failure.__traceback__))
    else:
        logger.info("payments: a payment step finished after its turn was cancelled")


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


#: The largest ceremony result the intake reads, as JSON. Visa's is far smaller.
INTAKE_MAX_BYTES = 16_384


async def intake_assurance(*, hold_id: str, intent: str, result: dict[str, Any]) -> dict[str, Any]:
    """The consumer's Visa ceremony result, handed over by the browser. Fail-closed.

    The one way assurance enters the application: the authenticated
    ``POST /api/payments/assurance``, never a tool or the model. The request names only
    the hold and the intent; the hold's owner, conversation, amount and expiry are the
    server's own record, read for the caller the request authenticated. Refused, by name
    and with nothing stored, unless the Visa rail is selected, the caller is a verified
    customer bound to the hold's conversation, the hold is live, and Visa's ceremony can be
    verified — which no deployment can do yet (``assurance_ceremony_not_configured``).
    """
    def refused(code: str, message: str) -> dict[str, Any]:
        return {"accepted": False, "code": code, "message": message}

    rail = get_provider()
    if not isinstance(rail, VisaSandboxProvider):
        return refused("payment_rail_not_visa", "This deployment does not use the Visa rail.")
    try:
        principal = rail._principal()
    except PaymentRefusal as refusal:
        return refused(refusal.code, refusal.message)
    if intent not in assurance.INTENTS:
        return refused("assurance_wrong_intent", "The ceremony must be for creating or cancelling an instruction.")
    try:
        size = len(json.dumps(result))
    except (TypeError, ValueError):
        size = INTAKE_MAX_BYTES + 1
    if size > INTAKE_MAX_BYTES:
        return refused("assurance_result_too_large", "The ceremony result is larger than any Visa returns.")
    hold = await store.read("confirmations", hold_id, principal.user_id)
    if not hold or hold.get("userId") != principal.user_id or hold.get("sessionId") != principal.session_id:
        return refused("hold_not_found", "There is no approval waiting in this conversation with that id.")
    if float(hold.get("expiresAt") or 0) <= rail._clock():
        return refused("hold_expired", "That approval has expired.")
    instruction = None
    if intent == assurance.INTENT_CANCEL:
        instruction = await store.read(ledger.CONTAINER, instruction_doc_id(hold_id), principal.user_id)
        if instruction and not same_owner(instruction.get("owner"), principal):
            instruction = None
    try:
        evidence = assurance.accept_ceremony(principal, hold=hold, intent=intent, result=result,
                                             instruction=instruction, now=rail._clock())
        record = evidence.record()
        record["userId"] = principal.user_id
        await ledger.save_record(record)
        if intent == assurance.INTENT_CREATE:
            doc = await rail.create_instruction(hold=hold, evidence=evidence)
        else:
            doc = await rail.cancel_instruction(hold_id=hold_id, evidence=evidence)
    except (AssuranceError, ledger.NoReplay) as exc:
        return refused(exc.code, str(exc))
    return {"accepted": True, "intent": intent, "instruction": {"state": doc.get("state")}}


async def committed_purchase(business_ref: str) -> dict[str, Any]:
    """:meth:`VisaSandboxProvider.committed_purchase` for the caller, or why it does not apply."""
    rail = get_provider()
    if not isinstance(rail, VisaSandboxProvider):
        return {"state": "not_applicable"}
    try:
        return await rail.committed_purchase(business_ref)
    except PaymentRefusal as refusal:
        return {"state": "refused", "reason": refusal.code}


async def deliver_owed_report(business_ref: str) -> dict[str, Any]:
    """:meth:`VisaSandboxProvider.deliver_owed_report` for the caller, or why it does not apply.

    Reached only through the authenticated manual endpoint; nothing schedules it.
    """
    rail = get_provider()
    if not isinstance(rail, VisaSandboxProvider):
        return {"delivered": False, "reason": "payment_rail_not_visa"}
    try:
        return await rail.deliver_owed_report(business_ref)
    except PaymentRefusal as refusal:
        return {"delivered": False, "reason": refusal.code}


async def shutdown() -> list[Any]:
    """Close every session still tracked, and release the vault client.

    First, within :data:`SHUTDOWN_WAIT_S`, it lets a payment left running behind a cancelled
    turn finish, so its order or booking is written before the store closes and its session
    is not DELETEd from under it. Then: a session an interrupted call left open, or one whose
    DELETE a cancelled caller left in flight; for the second, this waits for that same
    DELETE, within its bound, rather than sending another. Each is recorded under the caller
    it was opened for.
    """
    from .keyvault import close_credential

    pending = [task for task in _running if not task.done()]
    if pending:
        await asyncio.wait(pending, timeout=SHUTDOWN_WAIT_S)
    instance = _provider
    results: list[Any] = []
    if isinstance(instance, VisaSandboxProvider):
        for session, owner in list(instance._sessions.items()):
            results.append(await instance._close(session, owner, "shutdown"))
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
