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
Cybersource sandbox. The ICC sandbox provider (:class:`IccSandboxProvider`) keeps that
provider's record keeping and reaches Visa's agentic tokens through Intelligent Commerce
Connect's REST APIs instead; see its docstring and
:mod:`.icc`. The Visa sandbox provider's purchase flow, for one consented cart or itinerary:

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
endpoint), never by paying again. Writing it and releasing the authorization exclude each
other: every writer first claims finalization on the purchase record
(:meth:`VisaSandboxProvider.claim_finalization`), conditional on the version it read and
refused once any reversal step exists, and :meth:`VisaSandboxProvider.reverse` refuses
while a claim is held or once the order is recorded. A claim is given back only with a proof that
no order exists and none can still be written — a fence at the order's key, read back as its proof
says — and no proof is accepted in this build (`RELEASE_PROOFS` is empty); a read that finds no row
after inserts that failed is never that proof. Only an authoritative reversal, run
deliberately, moves an authorized purchase on and lets it be attempted again; nothing
runs one automatically. An exact reconciliation can only settle an unknown purchase as
authorized, and not while a related lifecycle record — a reversal, void, refund or
capture — any ambiguity, or any contradiction between records of the same transaction
sits beside it.

A repeated call for a purchase that already has an attempt sends nothing new, and does
not hide that attempt's outcome either: the answer carries its own status, exposure and
references, marked ``new_attempt=False``, so an authorization that is held, or one whose
outcome is unknown, is never reported as "nothing held".

The purchase instruction is used exclusively. A purchase takes it (``active`` →
``in_use``) with a write conditional on the version it read, before any credential is
requested; a cancellation needs it ``active`` and moves it the same way. Whichever lands
first wins, the other is refused before anything is sent, and neither final write can
overwrite a state the other has written.

An outcome report that provably never left — no report step that may have reached Visa —
can be delivered by hand, once (:meth:`VisaSandboxProvider.deliver_owed_report`):
owner-checked, from allowlisted inputs saved with the record. Inline and by hand, for the
current attempt or one carried across a retry (``earlierReports``), a report is sent only
under one shared acquisition taken by a write conditional on the exact version its actor
holds; an actor overtaken by another write sends nothing. A report whose delivery is
uncertain is never sent again, and nothing is sent until Visa's report schema is observed
and pinned. Its owner sees each attempt's report status — owed, in progress, uncertain,
blocked, reported — through :func:`report_status`, the same eligibility decision read
earlier, and never the report's inputs.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, TypeVar

from .. import store, telemetry
from . import assurance, contract, fence, icc, ledger, processor
from .assurance import AssuranceError, AssuranceEvidence
from .contract import ContractError
from .jose import Signer
from .jwks import JwksError, encryption_key
from .keyvault import FolderSecretSource, KeyVaultClient, KeyVaultSigner, SecretSource, VaultError
from .mcp import CloseResult, McpError, McpSession, SessionOwner
from .principal import PaymentPrincipal, consumer_id, current, same_owner
from .secret import SecretValue
from .settings import INVALID, SIMULATED, VISA_ICC, VISA_SANDBOX, PaymentSettings, payment_settings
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
#: Where each purchase domain keeps the record a payment pays for — the order or the
#: booking — under the purchase's business reference, in its owner's partition.
BUSINESS_RECORDS = {"order": "orders", "booking": "bookings"}
#: The kinds of proof — that a finalization claim's order or booking is absent and can no
#: longer be written — which this build accepts. A claim, taken over or not, is given back only
#: with one, and a reversal re-checks it before relying on the release. None is accepted: the
#: fenced-key proof (docs/13, not published, "Releasing an authorization after an ambiguous write") is made only
#: by the offline producer, which nothing in the application reaches, and accepting it needs the
#: preconditions docs/13 (not published) lists. Until then an ``absent`` is recorded as ``uncertain`` whoever
#: asserts it, and the authorization stays held. Naming a kind here is never enough on its own: a
#: proof is relied on only when the fence it names is read back, at its version, for that claim
#: (:meth:`VisaSandboxProvider._release_proof_holds`).
RELEASE_PROOFS: frozenset[str] = frozenset()


def release_proven(proof: Any) -> bool:
    """Whether ``proof`` is of a kind :data:`RELEASE_PROOFS` names: the first gate, never the last."""
    return isinstance(proof, dict) and proof.get("kind") in RELEASE_PROOFS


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


#: What a page is given to name one of its own approvals: a one-way digest of the hold's id,
#: never the id itself. The id is the bearer token a confirmation is redeemed with, and it
#: is not put in anything the page is given. This only names the hold to the assurance
#: intake, which looks for it among the caller's own holds in the caller's own conversation
#: and then checks it exactly as it checks an id; on its own it authorizes nothing.
HOLD_REFERENCE_PREFIX = "hold-"
#: How many of the caller's newest holds a reference is looked for among: the same window
#: the approval card's own reader takes its newest pending hold from.
HOLD_REFERENCE_WINDOW = 20
#: The fields a hold names what it would pay for by: a cart, or an itinerary.
_HOLD_PURCHASE_KEYS = ("cartId", "itineraryId")
#: The one status of a hold that can still be approved. A hold that was declined, and the
#: record that a purchase's approval was withdrawn or used, carry another: they are closed.
HOLD_OPEN = "pending"


def hold_reference(hold_id: str) -> str:
    """The reference a page may hold for the approval ``hold_id``. Not reversible to the id."""
    digest = hashlib.sha256(f"hold-reference:{hold_id}".encode("utf-8")).hexdigest()
    return HOLD_REFERENCE_PREFIX + digest[:32]


def _hold_purchase(hold: dict[str, Any]) -> str:
    return next((str(hold[key]) for key in _HOLD_PURCHASE_KEYS if hold.get(key)), "")


def _hold_issued(hold: dict[str, Any]) -> float:
    try:
        return float(hold.get("createdAt") or 0)
    except (TypeError, ValueError):
        return 0.0


def _hold_expiry(hold: dict[str, Any]) -> float:
    try:
        return float(hold.get("expiresAt") or 0)
    except (TypeError, ValueError):
        return 0.0


def _hold_rank(hold: dict[str, Any]) -> tuple[float, int]:
    """Newer first; at the same moment, a closed record before an open one."""
    return _hold_issued(hold), 0 if hold.get("status") == HOLD_OPEN else 1


def _purchase_records(rows: list[dict[str, Any]], purchase: str, user_id: str | None,
                      session_id: str | None) -> list[dict[str, Any]]:
    return [row for row in rows if _hold_purchase(row) == purchase
            and (user_id is None or row.get("userId") == user_id)
            and (session_id is None or row.get("sessionId") == session_id)]


def hold_is_current(hold: dict[str, Any], rows: list[dict[str, Any]], *, user_id: str | None = None,
                    session_id: str | None = None) -> bool:
    """Whether ``hold`` can still be approved, as far as ``rows`` show: it is open, it is one
    of ``rows``, and no record for the same purchase in ``rows`` — of ``user_id`` and
    ``session_id``, when given — is newer. A later quote replaces it, and a closing record (a
    withdrawal or a redemption) or a decline newer than it closes it, whether or not the sweep
    that deletes replaced holds managed to delete it. Expiry is the caller's to check. ``rows`` are the caller's newest
    records, newest first: a record newer than ``hold`` is in them whenever ``hold`` is, and a
    hold older than all of them — one no approval card could show — is not current."""
    if hold.get("status") != HOLD_OPEN or not any(row.get("id") == hold.get("id") for row in rows):
        return False
    rank = _hold_rank(hold)
    return not any(_hold_rank(row) > rank
                   for row in _purchase_records(rows, _hold_purchase(hold), user_id, session_id))


def current_hold(rows: list[dict[str, Any]], purchase: str, *, user_id: str | None = None,
                 session_id: str | None = None, now: float | None = None) -> dict[str, Any] | None:
    """The hold that can still be approved for ``purchase``, or ``None``: the newest of the
    purchase's records in ``rows``, if it is an open hold — and, with ``now``, unexpired.

    The newest record decides, not the newest open one: a closing record, a declined hold or
    a newer expired quote closes every older hold for the purchase, so a hold the sweep could
    not delete is never brought back by withdrawing or using the one that replaced it.
    """
    records = _purchase_records(rows, purchase, user_id, session_id)
    if not records:
        return None
    newest = max(records, key=_hold_rank)
    if newest.get("status") != HOLD_OPEN or (now is not None and _hold_expiry(newest) <= now):
        return None
    return newest


async def _owned_hold(handle: str, principal: PaymentPrincipal) -> dict[str, Any] | None:
    """The caller's own hold that ``handle`` names — its id, as the server names it, or the
    reference a page was given (:func:`hold_reference`) — if it can still be approved.

    A reference is looked for only among the caller's own newest holds from this
    conversation. Either way, the hold must be the current one for its purchase
    (:func:`hold_is_current`): one a later quote replaced, or whose approval was withdrawn,
    declined or used, is not it, even where the sweep that retires replaced holds could not
    delete it. Whatever is found is then checked as an id is.
    """
    rows = [row for row in await store.query("confirmations", principal.user_id, limit=HOLD_REFERENCE_WINDOW)
            if row.get("userId") == principal.user_id and row.get("sessionId") == principal.session_id]
    if handle.startswith(HOLD_REFERENCE_PREFIX):
        named = next((row for row in rows if hold_reference(str(row.get("id") or "")) == handle), None)
    else:
        named = await store.read("confirmations", handle, principal.user_id)
    if named is None or not hold_is_current(named, rows, user_id=principal.user_id,
                                            session_id=principal.session_id):
        return None
    return named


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
                "payment_already_authorized",
                "An earlier payment for this purchase was authorized and is held (not captured). Nothing new "
                "was sent.",
                "Tell the customer the earlier payment is authorized and held, not captured, and not to confirm "
                "again, approve again or start over; what it paid for is recorded from that payment's own "
                "record, or followed up where it cannot be.",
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
        except Exception:  # noqa: BLE001 - an unreadable record is an unknown, never a fresh start
            # The record could not be created, or an existing one could not be read. Nothing
            # was sent, and nothing about anyone's earlier payment is known or described.
            logger.exception("payments: the purchase record could not be claimed or read")
            return PaymentOutcome(
                self.name, False, "unknown", "POSSIBLE",
                "The payment record for this purchase could not be read, so whether an earlier payment "
                "for it exists, and holds money, is not known. Nothing new was sent.",
                code="payment_record_unavailable",
                references={"ledger": ledger.purchase_doc_id(purchase.business_ref), "newAttempt": "not_sent"},
                new_attempt=False,
            )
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
        refs.update(self._money_references(existing))
        if existing.get("state") == ledger.AUTHORIZED and not self._reversal_unsettled(existing):
            return PaymentOutcome(
                self.name, False, "authorized", "HELD",
                "An earlier payment for this purchase was authorized and is held (not captured). Nothing "
                "new was sent.",
                code=refusal.code, references=refs, new_attempt=False)
        exposure = "POSSIBLE" if existing.get("state") == ledger.AUTHORIZED else self._exposure_of(existing)
        return PaymentOutcome(
            self.name, False, "unknown", exposure,
            "An earlier payment attempt for this purchase has no known outcome"
            + (" and may be holding money" if exposure in ("HELD", "POSSIBLE") else "")
            + ". Nothing new was sent; it is reconciled, not repeated.",
            code=refusal.code, references=refs, new_attempt=False)

    def _money_references(self, doc: dict[str, Any]) -> dict[str, str]:
        """The references that identify a record's money: never a credential."""
        refs: dict[str, str] = {"ledger": str(doc.get("id") or ""), "attempt": str(doc.get("attempt") or "")}
        transaction = self._authorized_transaction(ledger.Claim(doc))
        if transaction:
            refs["processorTransactionId"] = transaction
        authorizations = [s for s in doc.get("steps") or [] if s.get("op") == "authorize"]
        if authorizations and authorizations[-1].get("clientReference"):
            refs["transactionReference"] = str(authorizations[-1]["clientReference"])
        if doc.get("report"):
            refs["report"] = str(doc["report"])
        return refs

    @staticmethod
    def _reversal_unsettled(doc: dict[str, Any]) -> bool:
        """Whether a reversal of this attempt was begun and its outcome is not settled in the
        record. Only a step proved never sent leaves the authorization as it was; anything
        else — dispatching, unknown, declined, or reversed with the record not yet moved on —
        means the money may or may not still be held."""
        return any(s.get("op") == "reverse" and s.get("state") != "not_sent" for s in doc.get("steps") or [])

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
            # The same acquisition a delivery by hand takes, from the exact version this
            # attempt wrote: if anyone has written since, it does not report.
            report = await self._report_once(session, claim, report_inputs, earlier=None, by="inline")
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

    async def _report_once(
        self, session: McpSession, claim: ledger.Claim, inputs: dict[str, str], *, earlier: int | None, by: str,
    ) -> str:
        """Send one attempt's outcome report under the one acquisition every path shares.

        Inline after an authorization, and by hand for a report still owed — the current
        attempt's or one carried from an earlier attempt — the steps are the same: the right
        to send is taken by a write conditional on the exact version this actor holds, the
        step is recorded on the version that write produced, and only then is the report
        sent. An actor whose write lands in between — another delivery, a retry reopening the
        purchase — makes this actor's next write fail, and it sends nothing. Returns the
        report's state, or ``report_in_progress`` when another actor holds it.
        """
        acquisition, refusal = await self._acquire_report(claim, earlier=earlier, by=by)
        if not acquisition:
            return refusal
        return await self._report(session, claim, inputs, earlier=earlier, acquisition=acquisition)

    async def _acquire_report(self, claim: ledger.Claim, *, earlier: int | None, by: str) -> tuple[str, str]:
        """Take the one right to send one attempt's report: ``(acquisition id, "")``, or ``("", why not)``."""
        acquisition = uuid.uuid4().hex
        try:
            attempt = int(ledger.holder(claim.doc, earlier).get("attempt") or claim.attempt)
        except (IndexError, KeyError, TypeError):
            return "", "report_in_progress"

        def take(doc: dict[str, Any]) -> None:
            ledger.holder(doc, earlier).update(report="reporting", reportAcquisition={
                "id": acquisition, "by": by, "attempt": attempt, "at": self._clock()})

        try:
            await ledger.commit(claim, take)
        except store.PreconditionFailed:
            return "", "report_in_progress"
        except Exception:  # noqa: BLE001 - not taken, so not sent: still owed
            logger.exception("payments: could not take the report to send it")
            return "", "not_reported"
        return acquisition, ""

    async def _report(
        self, session: McpSession, claim: ledger.Claim, inputs: dict[str, str], *,
        earlier: int | None = None, acquisition: str,
    ) -> str:
        """Report the processor's real outcome to Visa under ``acquisition``. One attempt.

        Fields only as received. Sent only after its step is recorded on the version the
        acquisition produced; the answer and the report's state are recorded together.
        ``earlier`` names an earlier attempt's carried report, so its step is recorded there.
        """
        held = ledger.holder(claim.doc, earlier)
        if held.get("report") != "reporting" or (held.get("reportAcquisition") or {}).get("id") != acquisition:
            return "report_in_progress"
        request = self._report_request(inputs)
        try:
            step = await ledger.begin_step(claim, "report", request_fingerprint=ledger.fingerprint(request),
                                           client_reference=request["clientReferenceId"], earlier=earlier)
        except Exception as exc:  # noqa: BLE001 - not recorded on this actor's version, so not sent
            logger.warning("payments: the report step was not recorded; the report was not sent", exc_info=True)
            return await self._release_report(claim, earlier=earlier, acquisition=acquisition,
                                              client_reference=request["clientReferenceId"],
                                              lost=isinstance(exc, store.PreconditionFailed))
        try:
            answer = await session.call_tool("confirmations", request, mutating=True)
            outcome = answer.outcome()
            delivery, status, correlation = answer.delivery, answer.http_status, answer.correlation_id
        except Exception:  # noqa: BLE001 - it may have left; an uncertain report is never resent
            logger.exception("payments: the report call failed after it was recorded")
            outcome, delivery, status, correlation = "unknown", "sent_unknown", None, ""
        report = {"succeeded": "reported", "not_executed": "not_reported"}.get(outcome, "report_" + outcome)

        def finish(doc: dict[str, Any]) -> None:
            reporting = ledger.holder(doc, earlier)
            reporting["steps"][step].update({k: v for k, v in {
                "state": outcome, "endedAt": time.time(), "delivery": delivery, "httpStatus": status,
                "correlation": correlation}.items() if v is not None})
            reporting["report"] = report

        try:
            await ledger.commit(claim, finish)
        except Exception:  # noqa: BLE001 - the step stays dispatching, which is never sent again
            logger.exception("payments: could not record the report's answer (%s, correlation %s)",
                             report, correlation or "none")
        return report

    async def _release_report(
        self, claim: ledger.Claim, *, earlier: int | None, acquisition: str, client_reference: str, lost: bool,
    ) -> str:
        """Give back an acquisition whose report was never sent, keeping the proof that it was not.

        Nothing reached Visa: a report is sent only after its step is recorded, and this
        actor's step was not recorded on the version it holds. If it still holds that version,
        the report is set back to owed (``not_reported``) on it. If the record has moved on, it
        is read once and the report given back only if the acquisition there is still this one,
        by its id, and the record is still at the same attempt with none under way: a write
        onto another attempt's version would make that attempt's own next write fail. A step
        this actor wrote whose answer was lost — found by this actor's own client reference —
        is closed as never sent. Otherwise nothing is written: a report taken by an actor that
        recorded no step may be taken again later, and one whose step landed is never sent
        again. Another actor's acquisition is left alone. Returns ``not_reported``, or
        ``report_in_progress`` when the report is not this actor's to give back now.
        """
        try:
            await ledger.record_report(claim, "not_reported", earlier=earlier)
            return "not_reported"
        except Exception:  # noqa: BLE001 - the record moved, or the store is failing
            logger.info("payments: an unsent report could not be given back on this actor's version")
        try:
            fresh = await store.read(ledger.CONTAINER, str(claim.doc["id"]), str(claim.doc["userId"]))
            if (
                not fresh or fresh.get("state") == ledger.DISPATCHING
                or int(fresh.get("attempt") or 1) != claim.attempt
            ):
                return "report_in_progress"
            held = ledger.holder(fresh, earlier)
            if held.get("report") != "reporting" or (held.get("reportAcquisition") or {}).get("id") != acquisition:
                return "report_in_progress"

            def give_back(doc: dict[str, Any]) -> None:
                reporting = ledger.holder(doc, earlier)
                for step in reporting.get("steps") or []:
                    if (step.get("op") == "report" and step.get("clientReference") == client_reference
                            and step.get("state") == ledger.DISPATCHING):
                        step.update(state="not_executed", endedAt=time.time(), proof="never_sent")
                reporting["report"] = "not_reported"

            await ledger.commit(ledger.Claim(fresh), give_back)
            return "not_reported"
        except Exception:  # noqa: BLE001 - left as it is: never sent again while a step may have left
            logger.exception("payments: an unsent report could not be given back")
            return "report_in_progress" if lost else "not_reported"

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
          an ``ics_auth`` whose result fields all agree it succeeded, the purchase's amount
          and currency, nothing reporting a failure, reversal, void, refund or capture, no
          partial amount — and it is the known transaction when there is one;
        * every record of that transaction agrees — the retrieved one and the search's own
          copies alike; one that says otherwise (authorized in one, reversed in another) is a
          contradiction, and leaves it unresolved (``conflicting_records``);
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
        # Every record is kept, the search's own copy of a retrieved transaction included: two
        # records of one transaction that disagree are a contradiction to preserve, not a
        # duplicate to drop.
        records = ([retrieved] if retrieved is not None else []) + searched
        verdicts = [
            processor.authorization_mismatches(r, reference=reference, merchant_id=merchant_id,
                                               amount=amount, currency=currency)
            for r in records
        ]
        ids = [str(r.get("id") or "") for r in records]
        passing = sorted({i for i, misses in zip(ids, verdicts) if not misses})
        rejected = [{"transactionId": i[:64], "mismatches": m} for i, m in zip(ids, verdicts) if m][:10]
        note.update({"candidates": len(records), "matches": len(passing), "rejected": rejected})
        if len(passing) != 1:
            return await unresolved("multiple_matches" if len(passing) > 1 else "no_exact_match",
                                    candidates=len(records), matches=len(passing), rejected=rejected)
        transaction = passing[0]
        contradicting = [{"transactionId": i[:64], "mismatches": m} for i, m in zip(ids, verdicts) if i == transaction and m]
        if contradicting:
            return await unresolved("conflicting_records", transactionId=transaction[:64],
                                    contradicting=contradicting[:10], candidates=len(records), matches=1)
        authorization = next(r for r, i in zip(records, ids) if i == transaction)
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

        Released only where this record can exclude every writer of the order or booking it
        paid for: none holds a claim for this attempt, none has written it, and every attempt
        was made under the protocol in which writers claim first. A purchase with an attempt
        from before that protocol is refused — ``legacy_writer_unfenced`` — before the
        processor's credentials are read and before anything is written or sent, and stays
        held: such a writer may still land the order, and nothing this build can do yet proves
        that it will not (docs/13, not published, "Releasing an authorization after an ambiguous write"). A
        fence at the purchase's key is relied on only by the release whose verified proof names
        it; any other is refused as ``business_record_fenced``, and the money stays held. A held
        claim whose attempt, or whose record's attempt, does not name an attempt exactly
        (:func:`.fence.attempt_number`) may be this attempt's, so it refuses the reversal too
        (``claim_attempt_invalid``, ``record_attempt_invalid``), before the processor's credentials
        are read and before anything is written or sent.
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
        # Releasing the authorization and writing the order it paid for exclude each other:
        # while a claim to write it is held, or once it is written, the money stays held. The
        # step below is written conditional on this version, so a claim landing after this
        # read makes the reversal refuse instead of overtaking it. A claim for this attempt in
        # a state this build does not know is taken as one still writing. Which attempt a claim
        # is for is read exactly, as is the record's: a claim, or a record, naming no attempt —
        # 1.5, say — may be this attempt's, so it is refused as such, never rounded into one.
        held = doc.get("finalization") if isinstance(doc.get("finalization"), dict) else {}
        current = claimed = None
        if held:
            current, claimed = fence.attempt_number(doc.get("attempt")), fence.attempt_number(held.get("attempt"))
            if current is None:
                return {"reversed": False, "reason": "record_attempt_invalid"}
            if claimed is None:
                return {"reversed": False, "reason": "claim_attempt_invalid"}
        this_attempt = bool(held) and claimed == current
        if this_attempt and held.get("state") != "released":
            return {"reversed": False, "reason": "order_recorded" if held.get("state") == "recorded"
                    else "order_being_recorded"}
        # A claim given back says the order is absent and can no longer be written only with a
        # proof of a kind this build accepts (``RELEASE_PROOFS``), borne out by the fence it names,
        # read back now for exactly this attempt. One given back without — by an earlier build, or
        # asserted by hand — says only what its writer saw, and that writer's insert may still land.
        if this_attempt and not await self._release_proof_holds(
            doc, attempt=current, token=str(held.get("token") or ""), proof=held.get("releaseProof"),
        ):
            return {"reversed": False, "reason": "release_unproven"}
        # Otherwise no claim for this attempt says anything: none was taken — its writer stopped
        # after the payment, or has yet to claim and will then be refused — or the record
        # predates claims. The order or booking itself is read, and the authorization it may
        # have paid for is released only if it is not on file. A row that exists — legacy or
        # not — keeps the money held; a row that cannot be read keeps it held too. A fence at
        # the key is no order, but it is relied on only by the release whose proof names it,
        # just verified: one this purchase's own claim did not release on keeps the money held.
        on_file = await self._business_record(doc)
        if on_file == "exists":
            return {"reversed": False, "reason": "order_recorded"}
        if this_attempt:
            if on_file != "fenced":
                return {"reversed": False,
                        "reason": "release_unproven" if on_file == "absent" else "business_record_unverified"}
        elif on_file == "fenced":
            return {"reversed": False, "reason": "business_record_fenced"}
        elif on_file != "absent":
            return {"reversed": False, "reason": "business_record_unverified"}
        # Absent is not enough on its own. The step below excludes every writer that claims
        # first; a writer from before claims existed does not, and may still land the order
        # after this read, however long ago it started. So the release goes ahead only if every
        # attempt of this purchase carries the stamp its creating write put on it, as one whose
        # writers claim first — never on the strength of this read, the time that has passed, a
        # restart, or a claim taken or given back since, none of which writes that stamp. Refused
        # before the processor's credentials are read and before any step is written or sent.
        unfenced = ledger.unfenced_writers(doc)
        if unfenced:
            return {"reversed": False, "reason": "legacy_writer_unfenced", "unfenced": unfenced}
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

    @staticmethod
    def _business_key(doc: dict[str, Any]) -> tuple[str, str, str] | None:
        """Where the order or booking this purchase paid for is kept — its container, its id (the
        purchase's business reference) and its owner's partition — or ``None`` when this record
        does not say."""
        container = BUSINESS_RECORDS.get(str((doc.get("purchase") or {}).get("domain") or ""))
        recovery = doc.get("recovery") if isinstance(doc.get("recovery"), dict) else {}
        record_id = str(recovery.get("id") or doc.get("businessRef") or "")
        owner = str(recovery.get("userId") or doc.get("userId") or "")
        if not container or not record_id or not owner:
            return None
        return container, record_id, owner

    async def _business_record(self, doc: dict[str, Any]) -> str:
        """Whether the order or booking this purchase paid for is on file: ``exists``; ``fenced``
        when its key holds a fence — no purchase is on file there, and none can be written while
        it stands; ``absent``; or ``unverified`` when it cannot be read or this record does not
        say where it would be. Read in its owner's partition, by the purchase's business reference."""
        where = self._business_key(doc)
        if where is None:
            return "unverified"
        try:
            row = await store.read(*where)
        except Exception:  # noqa: BLE001 - not read, so not known to be absent
            logger.warning("payments: the order or booking a payment paid for could not be read", exc_info=True)
            return "unverified"
        if not row:
            return "absent"
        return "fenced" if fence.is_fence(row) else "exists"

    async def _release_proof_holds(self, doc: dict[str, Any], *, attempt: Any, token: str, proof: Any) -> bool:
        """Whether ``proof`` shows, now, that this purchase's order or booking is absent and can no
        longer be written.

        Of a kind this build accepts (:data:`RELEASE_PROOFS`), and borne out by the fence it
        names, read back at the purchase's key: its durable identity, owner, attempt — the same
        number as ``attempt``, each read exactly — this claim's token and its version
        (:func:`.fence.proves_release`). A fence that cannot be read proves nothing. With
        :data:`RELEASE_PROOFS` empty, as in this build, nothing is proven.
        """
        return await self._release_proof_state(doc, attempt=attempt, token=token, proof=proof) == "proven"

    async def _release_proof_state(self, doc: dict[str, Any], *, attempt: Any, token: str, proof: Any) -> str:
        """:meth:`_release_proof_holds`, telling a fence that could not be read (``unreadable``) —
        nothing decided — from one read and not as ``proof`` says, or no proof (``unproven``)."""
        if not release_proven(proof):
            return "unproven"
        where = self._business_key(doc)
        if where is None:
            return "unproven"
        container, record_id, owner = where
        try:
            row = await store.read(container, record_id, owner)
        except Exception:  # noqa: BLE001 - not read, so not borne out
            logger.warning("payments: the fence a release proof names could not be read", exc_info=True)
            return "unreadable"
        proven = fence.proves_release(proof, row, container=container, purchase=record_id, owner=owner,
                                      attempt=attempt, token=token)
        return "proven" if proven else "unproven"

    async def committed_purchase(self, business_ref: str) -> dict[str, Any]:
        """What this caller's record says about the money, and whether its order can be written. Read-only.

        The money is described whatever can be rebuilt: ``authorized`` (exposure ``HELD``)
        only for a record authoritatively authorized — by the processor's own answer, or an
        exact reconciliation — with no reversal begun; ``unknown`` (``POSSIBLE`` or ``HELD``)
        for an attempt whose outcome, or whose reversal's outcome, is not settled;
        ``not_committed`` for a record that holds no payment. ``payment`` carries the status,
        exposure and references for the first two. Separately, ``recoverable`` says whether the
        order or booking can be written from the record its claim stored before anything was
        sent (``recovery``); a held payment without one is still a held payment. Never sends
        anything, and never authorizes again.
        """
        principal = self._principal()
        doc = await ledger.read(business_ref, principal.user_id)
        if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
            return {"state": "not_found", "recoverable": False}
        state = doc.get("state")
        refs = self._money_references(doc)
        hold = str((doc.get("purchase") or {}).get("holdId") or "")
        finalization = doc.get("finalization") if isinstance(doc.get("finalization"), dict) else {}
        if state == ledger.AUTHORIZED and not self._reversal_unsettled(doc):
            payment = PaymentOutcome(self.name, False, "authorized", "HELD",
                                     "Authorized in the Cybersource sandbox (not captured).",
                                     code="recovered_from_ledger", references=refs).record()
            found: dict[str, Any] = {"state": "authorized", "exposure": "HELD", "payment": payment, "holdId": hold,
                                     "finalization": str(finalization.get("state") or "")}
            recovery = doc.get("recovery")
            if isinstance(recovery, dict) and recovery:
                found.update(recoverable=True, recovery=copy.deepcopy(recovery))
            else:
                found.update(recoverable=False, reason="no_recovery_record")
            return found
        if state == ledger.AUTHORIZED:
            payment = PaymentOutcome(self.name, False, "unknown", "POSSIBLE",
                                     "Authorized, and a reversal was begun whose outcome is not settled.",
                                     code="reversal_unresolved", references=refs).record()
            return {"state": "unknown", "ledgerState": state, "exposure": "POSSIBLE", "reason": "reversal_unresolved",
                    "payment": payment, "recoverable": False}
        if state in ledger.REOPENABLE and not any(
            ledger.money_may_be_held(e) for e in [doc, *(doc.get("history") or [])]
        ):
            return {"state": "not_committed", "ledgerState": state, "recoverable": False}
        exposure = self._exposure_of(doc)
        payment = PaymentOutcome(self.name, False, "unknown", exposure, "The payment's outcome is not known.",
                                 code="payment_outcome_unknown", references=refs).record()
        return {"state": "unknown", "ledgerState": state, "exposure": exposure, "payment": payment,
                "recoverable": False}

    #: How many times a finalization decision is made again from a record that moved under it.
    _FINALIZE_ROUNDS = 4

    async def claim_finalization(
        self, business_ref: str, *, attempt: int | None = None, by: str = "recovery",
    ) -> dict[str, Any]:
        """Claim the right to write the order or booking this exact authorized attempt paid for.

        Mutually exclusive with releasing its authorization: the claim is a write conditional on
        the version read, made only while the record is ``authorized`` with no reversal step;
        :meth:`reverse` refuses while a claim is held, and its own step is written the same
        way, so whichever lands first decides. Inserting the order is idempotent, so a claim
        left by an earlier writer — one that stopped, or is still trying — is taken over rather
        than waited on; the earlier writer can then still record that the order was written, but
        can no longer give the claim back, and the writer that took it over can give it back only
        on a proof whose fence stops them both (see :meth:`finish_finalization`). ``attempt``
        binds the claim to the attempt the caller was paid by. It, the record's current attempt and
        any claim's are read exactly (:func:`.fence.attempt_number`), never rounded: one that names no
        attempt is refused — ``attempt_invalid``, ``record_attempt_invalid`` or
        ``claim_attempt_invalid`` — and nothing is written. Returns ``claimed`` with a token, or
        ``refused`` with the reason; nothing is sent either way.
        """
        principal = self._principal()
        named: int | None = None
        if attempt is not None:
            named = fence.attempt_number(attempt)
            if named is None:
                return {"state": "refused", "reason": "attempt_invalid"}
        for _ in range(self._FINALIZE_ROUNDS):
            doc = await ledger.read(business_ref, principal.user_id)
            if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
                return {"state": "refused", "reason": "not_found"}
            current = fence.attempt_number(doc.get("attempt"))
            if current is None:
                return {"state": "refused", "reason": "record_attempt_invalid"}
            if named is not None and named != current:
                return {"state": "refused", "reason": "attempt_changed", "attempt": current}
            if doc.get("state") != ledger.AUTHORIZED:
                return {"state": "refused", "reason": "not_authorized", "ledgerState": doc.get("state")}
            if self._reversal_unsettled(doc):
                return {"state": "refused", "reason": "reversal_unresolved"}
            held = doc.get("finalization") if isinstance(doc.get("finalization"), dict) else {}
            claimed = fence.attempt_number(held.get("attempt"))
            if held and claimed is None:
                return {"state": "refused", "reason": "claim_attempt_invalid"}
            if held.get("state") == "recorded" and claimed == current:
                return {"state": "claimed", "token": str(held.get("token") or ""), "attempt": current, "recorded": True}
            token = uuid.uuid4().hex
            claim: dict[str, Any] = {
                "state": "inserting", "attempt": current, "token": token, "by": by, "claimedAt": self._clock(),
                "transaction": self._authorized_transaction(ledger.Claim(doc)),
            }
            if held.get("state") in ("inserting", "uncertain"):
                claim["tookOver"] = {k: held.get(k) for k in ("state", "token", "by", "claimedAt")}
            try:
                await ledger.transition(doc, finalization=claim)
            except store.PreconditionFailed:
                continue  # the record moved: decide again from what it is now
            return {"state": "claimed", "token": token, "attempt": current}
        return {"state": "refused", "reason": "contended"}

    async def finish_finalization(
        self, business_ref: str, token: str, *, outcome: str, attempt: int | None = None,
        proof: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record how a finalization ended. ``recorded``: the order or booking exists, which ends
        any claim for the attempt and refuses its reversal for good. ``absent``: the caller has
        durable proof that none exists and none can still be written — so the claim is
        released, and a reversal may then proceed, or a later writer claim again. A read that
        found nothing after a write that raised is not that proof: the write may still be
        applied, so such a caller reports ``uncertain``. ``uncertain``: whether one exists is
        not known, so the claim stays and the reversal stays refused. Only the claim's own
        holder, by its token, releases it or marks it uncertain; a holder that was taken over
        changes nothing. ``attempt`` is the attempt the claim was made for: nothing is written
        once the record has moved to another attempt, or while one is under way, whose own writes
        this one would otherwise make fail. It, the record's current attempt and the claim's are
        read exactly (:func:`.fence.attempt_number`), never rounded into one another: an ``attempt``, or a
        record, naming no attempt is refused before anything is written (``attempt_invalid``,
        ``record_attempt_invalid``), and a claim whose own attempt names none is not given back
        (``claim_attempt_invalid``).

        ``proof`` is that durable proof: of a kind :data:`RELEASE_PROOFS` accepts, and borne out
        by the fence it names, read back now for this claim (:meth:`_release_proof_holds`) — this
        container, key and owner, this attempt and this claim's token, at that version, never
        expiring. It is kept with the release, and a reversal checks it again. An ``absent``
        without one — asserted by hand, by a caller that only looked or only holds the token, or
        with a proof whose fence is not there as it says — is recorded as ``uncertain``, and so is
        one for a record no longer authorized, or with a reversal under way; a claim so ended is not
        given back afterwards. A fence that cannot be read decides nothing: the claim is left as it
        was, still its holder's, and ``unchanged`` is returned, so a later call can read it again.
        A claim that took over another is given back on the same proof and on nothing less: the
        writer it took over may still be inserting, but the fence the proof names stops that writer
        as it stops any other, since every writer of the key inserts if absent. The takeover's
        record stays with the release. No kind is accepted in this build (:data:`RELEASE_PROOFS` is
        empty), so no claim is given back: the money stays held until the order or booking is
        written.

        The release is written conditional on the version read before the proof was read, so a
        claim taken over, or a record moved on, while the fence was being read releases nothing:
        the record is read again and the decision made afresh. A write whose answer is lost is
        reported ``unrecorded``, never as the state it meant to write; if it landed, calling
        again with the same token and proof finds the release it made. That answer reads back the
        earlier local release — the same proof, field for field, naming this attempt exactly — and
        is not a fresh proof: the fence is not read again, nothing is written and no money moves,
        and a reversal checks the proof again for itself.

        A claim given back is a local record, not money: the authorization stays authorized and
        held, and the fence stays as it is. Nothing here reads a credential or sends anything."""
        principal = self._principal()
        named: int | None = None
        if attempt is not None:
            named = fence.attempt_number(attempt)
            if named is None:
                if outcome == "recorded":
                    logger.error("payments: an order exists for %s, but the attempt named for it names none",
                                 business_ref)
                return {"state": "refused", "reason": "attempt_invalid"}
        for _ in range(self._FINALIZE_ROUNDS):
            doc = await ledger.read(business_ref, principal.user_id)
            if not doc or not same_owner(doc.get("owner"), principal, same_session=False):
                return {"state": "refused", "reason": "not_found"}
            current = fence.attempt_number(doc.get("attempt"))
            if current is None:
                if outcome == "recorded":
                    logger.error("payments: an order exists for %s, whose record names no attempt", business_ref)
                return {"state": "refused", "reason": "record_attempt_invalid"}
            if doc.get("state") == ledger.DISPATCHING or (named is not None and named != current):
                if outcome == "recorded":
                    logger.error("payments: an order exists for attempt %s of %s, whose record is now attempt %s (%s)",
                                 attempt, business_ref, current, doc.get("state"))
                return {"state": "attempt_changed", "attempt": current}
            held = doc.get("finalization") if isinstance(doc.get("finalization"), dict) else {}
            claimed = fence.attempt_number(held.get("attempt"))
            kept = ""
            if outcome == "recorded":
                if held.get("state") == "recorded":
                    return {"state": "recorded"}
                if doc.get("state") != ledger.AUTHORIZED:
                    logger.error("payments: an order exists for a purchase whose record is %s", doc.get("state"))
                ended = {**held, "state": "recorded", "attempt": current, "recordedAt": self._clock(),
                         "recordedBy": token}
            else:
                if (outcome == "absent" and release_proven(proof) and held.get("state") == "released"
                        and held.get("token") == token and held.get("releaseProof") == proof
                        and claimed == current and fence.attempt_number(proof.get("attempt")) == current):
                    # An earlier call under this token gave the claim back on exactly this proof, and
                    # its answer was lost: this is that release, read back — not a fresh proof, and no
                    # money moves. Nothing more is written. Equality alone is not exact (True equals 1),
                    # so the proof must also name this attempt exactly.
                    return {"state": "released"}
                if held.get("token") != token or held.get("state") != "inserting":
                    return {"state": "superseded"}
                if outcome == "absent":
                    kept = await self._release_refusal(doc, held, attempt=current, token=token, proof=proof)
                    if kept == "fence_unreadable":
                        return {"state": "unchanged", "reason": kept}
                released = outcome == "absent" and not kept
                ended = {**held, "state": "released" if released else "uncertain", "endedAt": self._clock()}
                if released:
                    ended["releaseProof"] = copy.deepcopy(proof)
                elif kept:
                    ended["absentKept"] = kept
            try:
                await ledger.transition(doc, finalization=ended)
            except store.PreconditionFailed:
                continue
            except Exception:  # noqa: BLE001 - the write may or may not have landed; nothing is claimed for it
                logger.warning("payments: how a finalization ended could not be confirmed written", exc_info=True)
                return {"state": "unrecorded"}
            return {"state": ended["state"], **({"reason": kept} if kept else {})}
        return {"state": "contended"}

    async def _release_refusal(
        self, doc: dict[str, Any], held: dict[str, Any], *, attempt: int, token: str, proof: Any,
    ) -> str:
        """Why the claim ``token`` holds may not be given back now on ``proof``, or ``""``. The
        record must still be authorized, with no reversal under way; the claim must be for this
        attempt, named exactly (``claim_attempt_invalid`` when it names none); and ``proof`` must
        hold (:meth:`_release_proof_holds`) — ``fence_unreadable`` when its fence could not be read,
        which decides nothing. Whether the claim took over another changes nothing: the fence the
        proof names stops every writer of the key."""
        if doc.get("state") != ledger.AUTHORIZED:
            return "not_authorized"
        if self._reversal_unsettled(doc):
            return "reversal_unresolved"
        claimed = fence.attempt_number(held.get("attempt"))
        if claimed is None:
            return "claim_attempt_invalid"
        if claimed != attempt:
            return "attempt_changed"
        proven = await self._release_proof_state(doc, attempt=attempt, token=token, proof=proof)
        if proven == "unreadable":
            return "fence_unreadable"
        if proven != "proven":
            return "release_unproven"
        return ""

    def _undeliverable(self, holder: dict[str, Any]) -> str:
        """Why one attempt's outcome report cannot be delivered by hand now, or ``""``.
        See :func:`undeliverable`, which :func:`report_status` shares."""
        return undeliverable(holder)

    async def deliver_owed_report(self, business_ref: str) -> dict[str, Any]:
        """Deliver an outcome report that is owed and provably never sent. Manual, never scheduled.

        Each attempt of the purchase is considered — earlier attempts' reports, carried across
        a retry, first, then the current attempt's — and the oldest deliverable one is sent:
        one report per call; ``remaining`` says how many more are deliverable. Only a report
        that never left — ``pending``, ``not_reported``, or acquired by an actor that never
        recorded a step — with no report step that may have reached Visa, for an attempt
        authorized or declined, and with the allowlisted inputs stored beside its money. It is
        sent under the same acquisition the inline report takes (:meth:`_report_once`), from
        the exact version read here, so no two actors — inline, by hand, current or carried —
        can both send it. One attempt; its answer is recorded like any other. A report whose
        outcome is unknown, or was a tool error, or whose step is still dispatching, is never
        sent again. Refused while a purchase attempt is in flight on the record, whose writes
        this would otherwise disturb. Sends nothing until Visa's ``confirmations`` schema has
        been observed and pinned.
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
        claim = ledger.Claim(doc)
        session: McpSession | None = None
        try:
            try:
                session = await self._open_session(principal, purpose=VIC)
                contract.require_callable("confirmations", contract.assess(await session.list_tools(), pinned=self._pins()))
            except Exception as exc:  # noqa: BLE001 - nothing before the report call can send it
                # Nothing was taken or sent; the report stays exactly as it was, with the reason noted.
                code = getattr(exc, "code", "") or type(exc).__name__
                try:
                    await ledger.record_report(claim, report, earlier=earlier, reportFailure=code)
                except Exception:  # noqa: BLE001 - the report is unchanged either way
                    logger.exception("payments: could not note why an owed report was not sent")
                return {"delivered": False, "reason": code, "report": report, "attempt": attempt}
            outcome = await self._report_once(session, claim, inputs, earlier=earlier, by="manual")
        finally:
            await self._close(session, principal, "completion")
        if outcome == "report_in_progress":
            return {"delivered": False, "reason": "report_in_progress", "report": report, "attempt": attempt}
        return {"delivered": outcome == "reported", "report": outcome, "attempt": attempt, "remaining": len(ready) - 1}


@dataclass(frozen=True)
class _IccAttempt:
    """What one ICC purchase attempt sends on every call: one correlation id, the device
    profile and the consumer reference. Never a credential."""

    correlation: str
    device: dict[str, Any]
    consumer: str


class IccSandboxProvider(VisaSandboxProvider):
    """Visa Intelligent Commerce Connect, sandbox: Visa's agentic tokens through Visa Acceptance's
    REST APIs, authorized at the Visa Acceptance sandbox, never captured.

    It keeps the Visa rail's record keeping as it is — the payment record written before every
    step, one attempt per purchase, an unknown outcome reconciled and never repeated, the
    finalization claim around the order or booking write, the reversal, and the one shared
    acquisition behind every outcome report — and replaces the transport: REST calls signed
    with the Business Center key and encrypted to Visa Acceptance (:mod:`.icc`), instead of MCP
    tools. Everything happens after the customer approved the exact total: card token,
    enrollment (reused while it stays valid), a purchase intent limited to that total, the
    credential, the authorization, and the confirmation of what the processor actually said.

    Sandbox only, and it says so: the card is Visa Acceptance's sandbox test card from the
    vault, and the passkey result is Visa's sandbox test value, which the sandbox accepts
    for testing only. The consumer's own passkey is a separate step this build does not
    collect.
    """

    name = VISA_ICC
    simulated = False
    #: The steps that come before any credential exists. However they end, no money can move.
    PRE_CREDENTIAL_OPS = frozenset({"tokenize", "enroll", "instruction"})
    #: The owner a demo identity's records carry on this rail (see :meth:`_principal`).
    DEMO_TENANT = "sandbox-demo"
    DEMO_ORG = "icc-sandbox"
    ENROLLMENT_KIND = "icc_enrollment"
    #: Why a credential Visa issued was not used, as the outcome says it. Nothing was charged.
    _UNUSED_CREDENTIAL = {
        "credential_unencrypted": "Visa's payment credential did not arrive in the encrypted form this merchant "
                                  "requires, so it was not used; nothing was charged.",
        "credential_expired": "Visa's payment credential expired before it could be used, so it was not used; "
                              "nothing was charged.",
        "": "The issued credential could not be read, so it was not used; nothing was charged.",
    }
    #: The ids an attempt's confirmation names, as kept in :data:`ledger.ICC_REFERENCES`.
    _ICC_REFERENCE_FIELDS = ("instructionId", "transactionReferenceId", "clientCorrelationId",
                             "instrumentIdentifierId", "dynamicDataId", "merchantName")

    def __init__(
        self,
        *,
        settings: PaymentSettings | None = None,
        secrets: SecretSource | None = None,
        processor_transport: Any = None,
        processor_credentials: Callable[[], Awaitable[processor.Credentials]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(settings=settings, secrets=secrets, processor_transport=processor_transport,
                         processor_credentials=processor_credentials, clock=clock)
        #: When this process started each recent ICC purchase attempt: the hourly limit's count.
        self._recent: list[float] = []

    # -- who pays -------------------------------------------------------------------------

    def _principal(self) -> PaymentPrincipal:
        """The caller, bound to this conversation.

        A verified customer of this deployment's directory pays as themselves, as on the Visa
        rail. A demo identity may pay here too, and only on this rail: the card is Visa
        Acceptance's sandbox test card from the vault, never the caller's, and nothing is
        captured. Its records carry a fixed sandbox tenant and organization, so every ownership
        check still binds them to that demo user and, where it applies, to the conversation.
        """
        principal = current()
        if principal is None:
            raise PaymentRefusal(
                "payment_identity_not_bound", "No caller is bound to this request.", _REMEDY_NOT_ENABLED,
            )
        if not principal.user_id or not principal.session_id or principal.session_id.startswith("anon-"):
            raise PaymentRefusal(
                "payment_session_unbound", "The purchase is not tied to a conversation.", _REMEDY_NOT_ENABLED,
            )
        if principal.session_id != telemetry.current_context().session_id:
            raise PaymentRefusal(
                "payment_session_mismatch", "The bound caller belongs to another conversation.",
                _REMEDY_NOT_ENABLED,
            )
        if not principal.verified:
            return replace(principal, tenant_id=self.DEMO_TENANT, org_id=self.DEMO_ORG)
        if not principal.tenant_id:
            raise PaymentRefusal("payment_tenant_unknown", "The caller's directory could not be established.",
                                 _REMEDY_NOT_ENABLED)
        return principal if principal.org_id else replace(principal, org_id=self.DEMO_ORG)

    @staticmethod
    def _consumer_reference(principal: PaymentPrincipal) -> str:
        """The consumer as ICC sees them: a digest of tenant, application and subject."""
        message = f"icc-consumer|{principal.tenant_id}|{principal.app}|{principal.user_id}"
        return "cust-" + hashlib.sha256(message.encode("utf-8")).hexdigest()[:24]

    def _admit(self) -> None:
        """Refuse, before anything is sent, once this process has made its hourly number of attempts."""
        now = self._clock()
        self._recent = [t for t in self._recent if now - t < 3600.0]
        if len(self._recent) >= self.settings.icc_max_purchases_per_hour:
            raise PaymentRefusal(
                "payment_sandbox_rate_limited",
                "This demo has made its hourly number of Visa sandbox payments, so this one was not attempted.",
                "Tell the customer no payment was attempted and nothing was charged, and to try again later.",
            )

    # -- what the vault provides ------------------------------------------------------

    async def _icc_credentials(self) -> processor.Credentials:
        creds = await self.processor_credentials()
        host = self.settings.icc_host or creds.host
        return creds if host == creds.host else replace(creds, host=host)

    async def _assurance(self) -> icc.Assurance | None:
        source = self._secret_source()
        if source is None:
            return None
        return icc.sandbox_assurance(await source.get(self.settings.icc_assurance_secret))

    async def _sandbox_card(self, creds: processor.Credentials) -> icc.SandboxCard | None:
        """The sandbox test card: from the credential file, else from its own vault secret."""
        card = icc.sandbox_card(creds)
        if card is not None:
            return card
        source = self._secret_source()
        if source is None:
            return None
        return icc.sandbox_card_from_secret(await source.get(self.settings.icc_test_card_secret))

    # -- the provider interface -------------------------------------------------------

    async def preflight(self, purchase: Purchase) -> None:
        """Every prerequisite, checked before the customer's approval is used."""
        problems = self.settings.problems()
        if problems:
            raise PaymentRefusal("payment_provider_misconfigured", "; ".join(problems), _REMEDY_NOT_ENABLED)
        principal = self._principal()
        if self._processor_credentials is None and self._secret_source() is None:
            raise PaymentRefusal(
                "payment_prerequisite_missing", "The Visa Acceptance sandbox keys are not configured.",
                _REMEDY_NOT_ENABLED, missing=["AC_PAYMENT_KEY_VAULT_URL"],
            )
        if not self.settings.merchant_url:
            raise PaymentRefusal(
                "payment_prerequisite_missing",
                "No merchant web address is configured, and Visa's credential request requires one.",
                _REMEDY_NOT_ENABLED, missing=["AC_PAYMENT_MERCHANT_URL"],
            )
        self._admit()
        existing = await ledger.read(purchase.business_ref, principal.user_id)
        if existing and existing.get("state") in ledger.BLOCKING:
            raise PaymentRefusal(
                "payment_outcome_unknown",
                "An earlier payment for this purchase has no known outcome; it is not repeated.",
                "Tell the customer the earlier attempt is being reconciled, and not to confirm again.",
            )
        if existing and existing.get("state") == ledger.AUTHORIZED:
            raise PaymentRefusal(
                "payment_already_authorized",
                "An earlier payment for this purchase was authorized and is held (not captured). Nothing new "
                "was sent.",
                "Tell the customer the earlier payment is authorized and held, not captured, and not to confirm "
                "again, approve again or start over.",
            )
        try:
            creds = await self._icc_credentials()
        except (processor.CredentialError, VaultError) as exc:
            raise PaymentRefusal("payment_processor_unavailable", str(exc), _REMEDY_NOT_ENABLED) from None
        if creds.request_encryption_key is None:
            raise PaymentRefusal(
                "payment_prerequisite_missing",
                "The signing bundle has no Visa Acceptance request-encryption certificate.",
                _REMEDY_NOT_ENABLED, missing=["request_encryption_certificate"],
            )
        try:
            card = await self._sandbox_card(creds)
            assurance = await self._assurance()
        except VaultError as exc:
            raise PaymentRefusal("payment_prerequisite_unreadable", str(exc), _REMEDY_NOT_ENABLED) from None
        if card is None:
            raise PaymentRefusal(
                "payment_prerequisite_missing", "No Visa Acceptance sandbox test card is configured.",
                _REMEDY_NOT_ENABLED, missing=[self.settings.icc_test_card_secret],
            )
        if assurance is None:
            raise PaymentRefusal(
                "payment_assurance_required",
                "No passkey result is available for this purchase: neither the customer's own nor Visa's "
                "sandbox test value.",
                _REMEDY_NOT_ENABLED, missing=[self.settings.icc_assurance_secret],
            )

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
        except Exception:  # noqa: BLE001 - an unreadable record is an unknown, never a fresh start
            logger.exception("payments: the purchase record could not be claimed or read")
            return PaymentOutcome(
                self.name, False, "unknown", "POSSIBLE",
                "The payment record for this purchase could not be read, so whether an earlier payment "
                "for it exists, and holds money, is not known. Nothing new was sent.",
                code="payment_record_unavailable",
                references={"ledger": ledger.purchase_doc_id(purchase.business_ref), "newAttempt": "not_sent"},
                new_attempt=False,
            )
        self._recent.append(self._clock())
        refs = {"ledger": str(claim.doc["id"]), "attempt": str(claim.attempt),
                "card": "sandbox_test_card", "passkey": icc.SANDBOX_ASSURANCE}
        client: processor.SandboxClient | None = None
        try:
            creds = await self._icc_credentials()
            card = await self._sandbox_card(creds)
            assurance = await self._assurance()
            if card is None or assurance is None:
                raise icc.IccError("icc_prerequisite_missing", "the sandbox test card or passkey value is missing")
            refs["passkey"] = assurance.source
            client = processor.SandboxClient(creds, transport=self._processor_transport,
                                             timeout_s=self.settings.call_timeout_s, clock=self._clock)
            from ..config import settings as app_settings

            correlation = str(uuid.uuid4())
            attempt = _IccAttempt(
                correlation=correlation,
                device=icc.device_information(
                    correlation, application=app_settings().solution_title,
                    fingerprint_session=(creds.sandbox.get("CYBERSOURCE_SANDBOX_FINGERPRINT_SESSION_ID")
                                         or SecretValue("")).reveal(),
                ),
                consumer=self._consumer_reference(principal),
            )
            enrollment = await self._icc_enrollment(client, claim, principal, card, assurance, attempt, refs)
            if isinstance(enrollment, PaymentOutcome):
                return enrollment
            instruction = await self._icc_instruction(client, claim, purchase, enrollment, assurance, attempt, refs)
            if isinstance(instruction, PaymentOutcome):
                return instruction
            return await self._icc_issue_authorize_report(client, claim, purchase, enrollment, instruction, attempt, refs)
        except (icc.IccError, processor.CredentialError, processor.DestinationError, VaultError) as exc:
            code = getattr(exc, "code", "") or type(exc).__name__
            return await self._settle_interrupted(claim, code, "The payment did not complete: " + str(exc), refs)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - an outcome, never a retry
            logger.exception("payments: unexpected failure during an ICC purchase attempt")
            return await self._settle_interrupted(
                claim, "payment_internal_error", "The payment did not complete because of an internal error.", refs,
            )
        finally:
            if client is not None:
                await _close_client(client)

    @classmethod
    def _state_after_error(cls, claim: ledger.Claim) -> tuple[str, str]:
        """As on the Visa rail, from the steps that can move money. The steps before a
        credential exists — card token, enrollment, purchase intent — cannot: an attempt that
        stopped among them holds nothing, however they ended."""
        steps = claim.doc.get("steps") or []
        money = [s for s in steps if s.get("op") not in cls.PRE_CREDENTIAL_OPS]
        if claim.doc.get("state") == ledger.AUTHORIZED or money:
            return VisaSandboxProvider._state_after_error(ledger.Claim({**claim.doc, "steps": money}))
        if all(s.get("state") == "not_executed" for s in steps):
            return ledger.NOT_SENT, "NONE"
        return ledger.FAILED_SAFE, "NONE"

    async def _icc_stopped(
        self, claim: ledger.Claim, outcome: str, code: str, message: str, refs: dict[str, str],
    ) -> PaymentOutcome:
        """End an attempt that stopped before any credential existed: nothing was charged."""
        state = ledger.NOT_SENT if outcome == icc.NOT_EXECUTED else ledger.FAILED_SAFE
        try:
            await ledger.settle(claim, state=state, exposure="NONE", failure=code)
        except Exception:  # noqa: BLE001 - the record still blocks, which is the safe side
            logger.exception("payments: could not record an ICC attempt that stopped before a credential")
        status = "not_sent" if state == ledger.NOT_SENT else "failed_safe"
        return PaymentOutcome(self.name, False, status, "NONE", message, code=code, references=refs)

    async def _icc_step(
        self, client: processor.SandboxClient, claim: ledger.Claim, op: str, path: str, request: dict[str, Any],
        *, fingerprint: Any, client_reference: str, refs: dict[str, str],
    ) -> tuple[str, processor.ProviderAnswer]:
        """One recorded ICC call: the step is written before it is sent, and its answer after."""
        step = await ledger.begin_step(claim, op, request_fingerprint=ledger.fingerprint(fingerprint),
                                       client_reference=client_reference)
        answer = await icc.call(client, op, path, request)
        outcome = icc.outcome(answer)
        fields: dict[str, Any] = {"delivery": answer.delivery, "httpStatus": answer.status,
                                  "correlation": answer.correlation_id or "", "reason": icc.reason(answer)}
        if answer.delivery == processor.ANSWERED:
            # Whether the answer came encrypted to our response key, as every ICC answer is asked
            # to. A credential is read only from one that did (icc.credential_answer).
            fields["encrypted"] = answer.encrypted
        status = icc.answer_status(answer.body)
        if status:
            fields["answerStatus"] = status
        if outcome != icc.SUCCEEDED:
            fields["providerError"] = icc.error_text(answer)
            logger.warning("payments: ICC %s ended %s (HTTP %s, correlation %s): %s", op, outcome, answer.status,
                           answer.correlation_id or "none", fields["providerError"] or answer.error or "no detail")
        await ledger.end_step(claim, step, state=outcome, **fields)
        if answer.correlation_id:
            refs["visaCorrelation"] = answer.correlation_id
        return outcome, answer

    async def _icc_enrollment(
        self, client: processor.SandboxClient, claim: ledger.Claim, principal: PaymentPrincipal,
        card: icc.SandboxCard, assurance: icc.Assurance, attempt: _IccAttempt, refs: dict[str, str],
    ) -> dict[str, Any] | PaymentOutcome:
        """The consumer's enrolled card: reused while it stays valid, else tokenized and enrolled now."""
        doc_id = enrollment_doc_id(attempt.consumer)
        existing = await store.read(ledger.CONTAINER, doc_id, principal.user_id)
        if (
            existing and existing.get("kind") == self.ENROLLMENT_KIND and existing.get("state") == "active"
            and same_owner(existing.get("owner"), principal, same_session=False)
            and existing.get("cardLast4") == card.last4 and existing.get("merchant") == self._merchant_ref()
            and icc.safe_id(existing.get("instrumentIdentifierId"))
        ):
            refs["enrollment"] = "reused"
            return existing
        request = icc.tokenize_request(card)
        outcome, answer = await self._icc_step(
            client, claim, "tokenize", icc.TMS_TOKENIZE, request,
            fingerprint={"card": card.last4, "expiry": f"{card.month}/{card.year}"},
            client_reference=attempt.correlation, refs=refs,
        )
        request.clear()
        if outcome != icc.SUCCEEDED:
            return await self._icc_stopped(
                claim, outcome, "icc_tokenization_" + ("refused" if outcome == icc.NOT_EXECUTED else "unknown"),
                "Visa Acceptance did not tokenize the sandbox test card, so nothing was sent to Visa and nothing "
                "was charged.", refs)
        tokenized_card, instrument = icc.tokenized_card(answer.body)
        request = icc.enrollment_request(correlation=attempt.correlation, device=attempt.device,
                                         consumer=attempt.consumer, instrument=instrument, assurance=assurance,
                                         now=int(self._clock()))
        outcome, answer = await self._icc_step(
            client, claim, "enroll", icc.ICC_TOKENS, request,
            fingerprint={"instrument": instrument, "consumer": attempt.consumer, "passkey": assurance.source},
            client_reference=attempt.correlation, refs=refs,
        )
        if outcome != icc.SUCCEEDED:
            return await self._icc_stopped(
                claim, outcome, "icc_enrollment_" + ("refused" if outcome == icc.NOT_EXECUTED else "unknown"),
                "Visa did not enroll the card for agent payments, so no purchase intent was created and nothing "
                "was charged.", refs)
        status = icc.answer_status(answer.body)
        if status and status != "ACTIVE":
            return await self._icc_stopped(
                claim, icc.NOT_EXECUTED, "icc_enrollment_" + status.lower(),
                "Visa enrolled the card but has not activated it for agent payments, so nothing was charged.", refs)
        doc = {
            "id": doc_id, "userId": principal.user_id, "kind": self.ENROLLMENT_KIND, "state": "active",
            "owner": principal.owner(), "consumer": attempt.consumer, "merchant": self._merchant_ref(),
            "instrumentIdentifierId": instrument, "tokenizedCardId": tokenized_card, "cardLast4": card.last4,
            "assurance": assurance.source, "correlation": attempt.correlation, "enrollmentStatus": status or "ACTIVE",
            "enrolledAt": self._clock(),
        }
        try:
            await ledger.save_record(doc)
        except Exception:  # noqa: BLE001 - the enrollment stands; the next purchase enrolls again
            logger.exception("payments: could not keep the ICC enrollment for reuse")
        refs["enrollment"] = "new"
        return doc

    def _merchant_ref(self) -> str:
        """Which merchant account an enrollment belongs to, without naming it."""
        return "m-" + hashlib.sha256(f"{self.settings.icc_host}|{self._merchant()['name']}".encode("utf-8")).hexdigest()[:12]

    async def _icc_instruction(
        self, client: processor.SandboxClient, claim: ledger.Claim, purchase: Purchase, enrollment: dict[str, Any],
        assurance: icc.Assurance, attempt: _IccAttempt, refs: dict[str, str],
    ) -> dict[str, Any] | PaymentOutcome:
        """The purchase intent: one mandate, limited to the approved total, valid for minutes."""
        mandate = f"mdt-{claim.transaction_reference}"
        now = int(self._clock())
        expires = now + self.settings.icc_mandate_ttl_s
        request = icc.instruction_request(
            correlation=attempt.correlation, device=attempt.device, consumer=attempt.consumer,
            instrument=str(enrollment["instrumentIdentifierId"]), assurance=assurance, mandate_id=mandate,
            amount=purchase.amount, currency=purchase.currency, expires_at=expires,
            description=purchase.description, now=now,
        )
        outcome, answer = await self._icc_step(
            client, claim, "instruction", icc.ICC_INSTRUCTIONS, request,
            fingerprint={"mandate": mandate, "amount": purchase.amount, "currency": purchase.currency,
                         "expires": expires},
            client_reference=mandate, refs=refs,
        )
        if outcome != icc.SUCCEEDED:
            return await self._icc_stopped(
                claim, outcome, "icc_instruction_" + ("refused" if outcome == icc.NOT_EXECUTED else "unknown"),
                "Visa did not create the purchase intent, so no payment credential was issued and nothing was "
                "charged.", refs)
        instruction = icc.instruction_id(answer.body)
        if not instruction:
            raise icc.IccError("instruction_answer_incomplete", "the purchase intent answer has no instruction id")
        refs["instructionId"] = instruction
        return {"instructionId": instruction, "mandateId": mandate, "expiresAt": expires}

    async def _icc_issue_authorize_report(
        self, client: processor.SandboxClient, claim: ledger.Claim, purchase: Purchase, enrollment: dict[str, Any],
        instruction: dict[str, Any], attempt: _IccAttempt, refs: dict[str, str],
    ) -> PaymentOutcome:
        """Credential, authorization and confirmation: the Visa rail's sequence over ICC."""
        merchant = self._merchant()
        transaction_ref = claim.transaction_reference
        refs["transactionReference"] = transaction_ref
        instrument = str(enrollment["instrumentIdentifierId"])
        request = icc.credentials_request(
            correlation=attempt.correlation, instrument=instrument, reference=transaction_ref,
            mandate_id=instruction["mandateId"], amount=purchase.amount, currency=purchase.currency,
            merchant=merchant, cryptogram_type=self.settings.icc_cryptogram_type,
        )
        outcome, answer = await self._icc_step(
            client, claim, "issue_credentials", icc.instruction_path(instruction["instructionId"], "credentials"),
            request, fingerprint=request, client_reference=transaction_ref, refs=refs,
        )
        if outcome == icc.NOT_EXECUTED:
            await ledger.settle(claim, state=ledger.NOT_SENT, exposure="NONE")
            return PaymentOutcome(self.name, False, "not_sent", "NONE",
                                  "Visa did not issue a payment credential; nothing was charged.",
                                  code="credential_not_issued", references=refs)
        if outcome != icc.SUCCEEDED:
            await ledger.settle(claim, state=ledger.UNKNOWN, exposure="NONE")
            return PaymentOutcome(self.name, False, "unknown", "NONE",
                                  "It is not known whether Visa issued the payment credential. Nothing was charged "
                                  "with it, and it is not requested again.",
                                  code="credential_outcome_unknown", references=refs)
        try:
            issued = icc.credential_answer(answer, now=self._clock())
        except icc.IccError as exc:
            logger.warning("payments: the credential Visa issued was not used (%s, correlation %s)", exc.code,
                           answer.correlation_id or "none")
            await ledger.settle(claim, state=ledger.FAILED_SAFE, exposure="NONE", failure=exc.code)
            return PaymentOutcome(self.name, False, "failed_safe", "NONE",
                                  self._UNUSED_CREDENTIAL.get(exc.code, self._UNUSED_CREDENTIAL[""]),
                                  code=exc.code, references=refs)
        finally:
            answer.body = None
        if issued.dynamic_data_id:
            refs["dynamicDataId"] = issued.dynamic_data_id
        # The ids the confirmation will name, written with the authorization step so it can still
        # be built if the authorization's answer is lost (see _reconciled_report_inputs).
        references = ledger.report_inputs(
            instructionId=instruction["instructionId"], transactionReferenceId=transaction_ref,
            clientCorrelationId=attempt.correlation, instrumentIdentifierId=instrument,
            dynamicDataId=issued.dynamic_data_id, merchantName=merchant["name"],
        )
        credential = issued.credential
        payload_to_send = processor.network_token_authorization(
            reference=transaction_ref, amount=purchase.amount, currency=purchase.currency, credential=credential,
        )
        fingerprint = ledger.fingerprint({
            "reference": transaction_ref, "amount": purchase.amount, "currency": purchase.currency,
            "attempt": claim.attempt,
        })
        expired_before_sending = ""
        try:
            step = await ledger.begin_step(claim, "authorize", request_fingerprint=fingerprint,
                                           client_reference=transaction_ref,
                                           attach={ledger.ICC_REFERENCES: references})
            # Recording the step is awaited, so the credential is checked again here, as late as
            # possible: one that expired while the step was written is never sent.
            expired_before_sending = icc.expiry_problem(issued, now=self._clock())
            if not expired_before_sending:
                answer_p = await processor.authorize(client, payload_to_send)
        finally:
            payload_to_send.clear()
            del credential, issued
        if expired_before_sending:
            return await self._icc_expired_before_sending(claim, step, expired_before_sending, refs)
        result = processor.classify_authorization(answer_p)
        state, status, exposure, message = self._money_after_authorization(result)
        if result.transaction_id:
            refs["processorTransactionId"] = result.transaction_id
        owes_report = status in ("authorized", "declined")
        report_inputs = self._icc_report_inputs(
            references, approved=result.state == "AUTHORIZED", amount=purchase.amount, currency=purchase.currency,
            order_id=purchase.business_ref, processed_at=str(int(self._clock())),
            response_code=result.response_code, authorization_code=result.approval_code,
        ) if owes_report else {}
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
            report = await self._report_once(None, claim, report_inputs, earlier=None, by="inline")  # type: ignore[arg-type]
        refs["report"] = report
        return PaymentOutcome(self.name, False, status, exposure, message,
                              code=(result.reason or "").lower(), references=refs)

    async def _icc_expired_before_sending(
        self, claim: ledger.Claim, step: int, problem: str, refs: dict[str, str],
    ) -> PaymentOutcome:
        """End an attempt whose credential expired after its authorization step was recorded and
        before anything was sent: the step is closed as not sent, and nothing is held."""
        logger.warning("payments: the credential expired before its authorization was sent (%s); nothing was sent",
                       problem)
        try:
            await ledger.end_step(claim, step, state="not_sent", exposure="NONE", reason="credential_expired")
        except Exception:  # noqa: BLE001 - a step left dispatching blocks the purchase, the safe side
            logger.exception("payments: could not record an authorization that was not sent")
        try:
            await ledger.settle(claim, state=ledger.FAILED_SAFE, exposure="NONE", failure="credential_expired")
        except Exception:  # noqa: BLE001 - as above
            logger.exception("payments: could not record the payment's state")
        return PaymentOutcome(self.name, False, "failed_safe", "NONE", self._UNUSED_CREDENTIAL["credential_expired"],
                              code="credential_expired", references=refs)

    @staticmethod
    def _money_after_authorization(result: processor.ProcessorResult) -> tuple[str, str, str, str]:
        if result.state == "AUTHORIZED":
            return (ledger.AUTHORIZED, "authorized", "HELD",
                    "Authorized at the Visa Acceptance sandbox through Visa Intelligent Commerce Connect (not "
                    "captured), with Visa's sandbox test card and sandbox passkey value.")
        if result.exposure == "NOT_AUTHORIZED":
            return ledger.DECLINED, "declined", "NOT_AUTHORIZED", "The payment was declined; nothing is held."
        if result.state == "NOT_SENT":
            return ledger.NOT_SENT, "not_sent", "NONE", "The authorization was not sent; nothing was charged."
        return (ledger.UNKNOWN, "unknown", result.exposure,
                "The payment's outcome is not known. It is not attempted again; it is reconciled from the "
                "processor's records.")

    @classmethod
    def _icc_report_inputs(
        cls, references: dict[str, Any], *, approved: bool, amount: Any, currency: Any, order_id: Any,
        processed_at: str, response_code: str | None = None, authorization_code: str | None = None,
    ) -> dict[str, str]:
        """The confirmation's inputs: the attempt's own ids, and the processor's outcome."""
        return ledger.report_inputs(
            **{k: references.get(k) for k in cls._ICC_REFERENCE_FIELDS},
            transactionStatus="APPROVED" if approved else "DECLINED", amount=amount, currency=currency,
            responseCode=response_code, authorizationCode=authorization_code, orderId=order_id,
            orderStatus="COMPLETED" if approved else "CANCELLED", processedAt=processed_at,
        )

    async def _reconciled_report_inputs(
        self, principal: PaymentPrincipal, doc: dict[str, Any], reference: str, step: dict[str, Any],
    ) -> dict[str, str]:
        """The confirmation's inputs for an authorization known only from reconciliation.

        This rail keeps no ``instr-<hold>`` record. The ids its confirmation names were written
        with the authorization step (:data:`ledger.ICC_REFERENCES`), and they are used only if
        they name this exact attempt. The outcome is the one reconciliation established —
        approved, the only one it settles — in the words the immediate path reports an approval
        with (``APPROVED``, order ``COMPLETED``). The time is when the authorization was sent. The
        result is empty if anything the confirmation needs is missing.
        """
        kept = doc.get(ledger.ICC_REFERENCES)
        if not isinstance(kept, dict) or kept.get("transactionReferenceId") != reference:
            return {}
        purchase = doc.get("purchase") or {}
        inputs = self._icc_report_inputs(
            kept, approved=True, amount=purchase.get("amount"), currency=purchase.get("currency"),
            order_id=doc.get("businessRef"), processed_at=str(int(float(step.get("startedAt") or self._clock()))),
        )
        return inputs if all(inputs.get(k) for k in icc.CONFIRMATION_REQUIRED) else {}

    async def _report(
        self, session: McpSession | None, claim: ledger.Claim, inputs: dict[str, str], *,
        earlier: int | None = None, acquisition: str,
    ) -> str:
        """The confirmation of the processor's real outcome, over ICC, under ``acquisition``. One attempt.

        The same discipline as the Visa rail's report: sent only after its step is recorded on
        the version the acquisition produced, and an uncertain report never sent again.
        """
        held = ledger.holder(claim.doc, earlier)
        if held.get("report") != "reporting" or (held.get("reportAcquisition") or {}).get("id") != acquisition:
            return "report_in_progress"
        client_reference = uuid.uuid4().hex
        client: processor.SandboxClient | None = None
        try:
            request = icc.confirmation_request(inputs)
            path = icc.instruction_path(inputs["instructionId"], "confirmations")
            creds = await self._icc_credentials()
            client = processor.SandboxClient(creds, transport=self._processor_transport,
                                             timeout_s=self.settings.call_timeout_s, clock=self._clock)
        except Exception:  # noqa: BLE001 - nothing was recorded or sent; the report stays owed
            logger.exception("payments: the confirmation could not be prepared; it was not sent")
            if client is not None:
                await _close_client(client)
            return await self._release_report(claim, earlier=earlier, acquisition=acquisition,
                                              client_reference=client_reference, lost=False)
        try:
            try:
                step = await ledger.begin_step(claim, "report", request_fingerprint=ledger.fingerprint(request),
                                               client_reference=client_reference, earlier=earlier)
            except Exception as exc:  # noqa: BLE001 - not recorded on this actor's version, so not sent
                logger.warning("payments: the report step was not recorded; the report was not sent", exc_info=True)
                return await self._release_report(claim, earlier=earlier, acquisition=acquisition,
                                                  client_reference=client_reference,
                                                  lost=isinstance(exc, store.PreconditionFailed))
            try:
                answer = await icc.call(client, "report", path, request)
                outcome = icc.outcome(answer)
                delivery, status, correlation = answer.delivery, answer.status, answer.correlation_id or ""
            except Exception:  # noqa: BLE001 - it may have left; an uncertain report is never resent
                logger.exception("payments: the confirmation call failed after it was recorded")
                outcome, delivery, status, correlation = icc.UNKNOWN, processor.SENT_UNKNOWN, None, ""
        finally:
            await _close_client(client)
        report = {icc.SUCCEEDED: "reported", icc.NOT_EXECUTED: "not_reported"}.get(outcome, "report_" + outcome)

        def finish(doc: dict[str, Any]) -> None:
            reporting = ledger.holder(doc, earlier)
            reporting["steps"][step].update({k: v for k, v in {
                "state": outcome, "endedAt": time.time(), "delivery": delivery, "httpStatus": status,
                "correlation": correlation}.items() if v is not None})
            reporting["report"] = report

        try:
            await ledger.commit(claim, finish)
        except Exception:  # noqa: BLE001 - the step stays dispatching, which is never sent again
            logger.exception("payments: could not record the confirmation's answer (%s, correlation %s)",
                             report, correlation or "none")
        return report

    async def deliver_owed_report(self, business_ref: str) -> dict[str, Any]:
        """As on the Visa rail — manual, owner-checked, one report per call — over ICC."""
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
            owed = [(holder, why) for _, holder, why in verdicts if holder.get("report") in ledger.REPORT_OUTSTANDING]
            holder, why = owed[0] if owed else (doc, verdicts[-1][2])
            return {"delivered": False, "reason": why, "report": str(holder.get("report") or ""),
                    "attempt": int(holder.get("attempt") or 1)}
        earlier, holder = ready[0]
        report, attempt, inputs = str(holder["report"]), int(holder.get("attempt") or 1), dict(holder["reportInputs"])
        outcome = await self._report_once(None, ledger.Claim(doc), inputs, earlier=earlier, by="manual")  # type: ignore[arg-type]
        if outcome == "report_in_progress":
            return {"delivered": False, "reason": "report_in_progress", "report": report, "attempt": attempt}
        return {"delivered": outcome == "reported", "report": outcome, "attempt": attempt, "remaining": len(ready) - 1}

    # -- the MCP-only operations of the Visa rail do not exist here -------------------

    async def discover(self, *, conversation: str = "") -> dict[str, Any]:
        return {"rail": self.name, "discovery": "not_applicable"}

    async def create_instruction(self, *, hold: dict[str, Any], evidence: AssuranceEvidence | None) -> dict[str, Any]:
        raise AssuranceError("payment_rail_icc", "On this rail the purchase intent is created after approval.")

    async def cancel_instruction(self, *, hold_id: str, evidence: AssuranceEvidence | None) -> dict[str, Any]:
        raise AssuranceError("payment_rail_icc", "On this rail no purchase intent exists before approval.")


_provider: Any = None

#: The rails whose every payment has a payment record, written before anything is sent, under
#: the purchase's business reference. For a purchase on one of them the record is the
#: authority on its money, and an absent record is an unknown outcome, not a payment that
#: never happened.
RECORD_KEEPING_RAILS = frozenset({VisaSandboxProvider.name, IccSandboxProvider.name})


def keeps_records(rail_name: str) -> bool:
    """Whether a purchase paid on ``rail_name`` has a payment record to consult."""
    return rail_name in RECORD_KEEPING_RAILS


def undeliverable(holder: dict[str, Any]) -> str:
    """Why one attempt's outcome report cannot be delivered by hand now, or ``""``.

    ``holder`` is the purchase record for its current attempt, or an earlier attempt's
    carried report: both carry the attempt's ``report``, report ``steps``, money ``state``
    and ``reportInputs``. A report acquired by an actor that never recorded a step may be
    taken again (see :data:`ledger.REPORT_ACQUIRABLE`); one with any step that may have
    reached Visa never is. :meth:`VisaSandboxProvider.deliver_owed_report` decides with this
    on the exact version it is about to write, and :func:`report_status` shows its owner the
    same decision, read earlier.
    """
    if str(holder.get("report") or "") not in ledger.REPORT_ACQUIRABLE:
        return "report_not_deliverable"
    if any(s.get("op") == "report" and s.get("state") != "not_executed" for s in holder.get("steps") or []):
        return "report_may_have_been_sent"
    if holder.get("state") not in (ledger.AUTHORIZED, ledger.DECLINED):
        return "outcome_not_reportable"
    inputs = holder.get("reportInputs")
    if (
        not isinstance(inputs, dict) or set(inputs) - ledger.REPORT_INPUT_FIELDS
        or not all(inputs.get(k) for k in VisaSandboxProvider._REPORT_REQUIRED)
    ):
        return "report_inputs_missing"
    return ""


#: How long a report taken by a delivery that has not recorded its answer is shown as in
#: progress, rather than offered: longer than one report call can take. Taking it is safe
#: at any age — a delivery sends only after recording its step on the exact version it holds
#: (see :data:`ledger.REPORT_ACQUIRABLE`) — so this only keeps a page from inviting a second
#: delivery of a report whose first may still be under way.
REPORT_IN_PROGRESS_S = 120.0
#: At most this many attempts' reports are listed. The current attempt is always listed, then
#: unresolved ones before settled ones; the counts cover every attempt, listed or not.
REPORT_LIST_LIMIT = 10
#: Public report statuses, most actionable first: one summary word for a purchase.
#:
#: ``pending``      owed, provably never sent, and deliverable by hand now;
#: ``in_progress``  taken by a delivery that has not recorded its answer yet;
#: ``uncertain``    may have reached Visa: never sent again;
#: ``blocked``      owed and never sent, but not deliverable by hand now (``reason`` says why);
#: ``reported``     delivered; ``none``  nothing owed.
REPORT_STATUSES = ("pending", "in_progress", "uncertain", "blocked", "reported", "none")
#: Which attempts a bounded list keeps first: those that may have reached Visa, or are being or
#: cannot be delivered, then those owed, then settled ones.
_LISTING_PRIORITY = ("uncertain", "in_progress", "blocked", "pending", "reported", "none")


def _report_entry(holder: dict[str, Any], *, attempt_in_flight: bool, now: float) -> tuple[str, str]:
    """One attempt's report as its owner may see it: ``(status, reason)``."""
    raw = str(holder.get("report") or "")
    if raw == "reported":
        return "reported", ""
    if raw in ("", "not_applicable"):
        return "none", ""
    if raw in ("report_unknown", "report_tool_error"):
        return "uncertain", raw
    if raw not in ledger.REPORT_ACQUIRABLE:
        # A word this build does not write: it is not shown as safe to send.
        return "uncertain", "report_state_unrecognised"
    why = undeliverable(holder)
    if why == "report_may_have_been_sent":
        return "uncertain", why
    if why:
        return "blocked", why
    if attempt_in_flight:
        return "blocked", "attempt_in_progress"
    if raw == "reporting":
        taken = holder.get("reportAcquisition")
        at = taken.get("at") if isinstance(taken, dict) else None
        if not isinstance(at, (int, float)) or now - float(at) < REPORT_IN_PROGRESS_S:
            return "in_progress", "report_in_progress"
    return "pending", ""


def report_status(doc: dict[str, Any] | None, *, now: float | None = None) -> dict[str, Any]:
    """The outcome reports a purchase owes Visa, as its owner may see them. Read-only.

    Independent of the money's state and of whether the order or booking exists: one entry
    per attempt that has a report — earlier attempts' carried reports first, then the current
    attempt's (``current``) — with its public status (:data:`REPORT_STATUSES`) and, where one
    applies, why it is not deliverable by hand now. The list is bounded
    (:data:`REPORT_LIST_LIMIT`): the current attempt is always in it, and unresolved attempts
    are kept before settled ones. The counts are not bounded — ``reports_total``, how many are
    ``reports_owed`` (deliverable), ``reports_in_progress``, ``reports_uncertain`` and
    ``reports_blocked`` cover every attempt, and ``reports_omitted`` says how many are not
    listed — so an attempt left out of the list is never shown as settled, and a report that
    may have reached Visa stays visible beside a different one that can be sent. ``report``
    is the most actionable status of them all. Eligibility is the same
    decision :meth:`VisaSandboxProvider.deliver_owed_report` makes (:func:`undeliverable`),
    and that delivery makes it again on the exact version it writes: this projection
    invites, it never permits. A reversal's report to Visa is a different operation that
    this build cannot make; when one is owed it is named apart (``reversal_report``) and
    never counted as an outcome report.

    Never carries the report's inputs, the processor's codes, a credential, a step, an
    acquisition or anything else from the record: only attempt numbers and the words above.
    Empty for anything that is not a purchase record, and for a record it cannot read — a
    malformed record says nothing about its reports, so nothing is claimed for it, and the
    page that asked still gets the rest of what it asked for.
    """
    if not isinstance(doc, dict) or doc.get("kind", "purchase") != "purchase":
        return {}
    try:
        return _report_projection(doc, time.time() if now is None else now)
    except (TypeError, ValueError, AttributeError, KeyError):
        logger.warning("payments: the report status of %s could not be read", doc.get("id"), exc_info=True)
        return {}


def _report_projection(doc: dict[str, Any], clock: float) -> dict[str, Any]:
    in_flight = doc.get("state") == ledger.DISPATCHING
    current = int(doc.get("attempt") or 1)
    earlier = [e for e in doc.get(ledger.EARLIER_REPORTS) or [] if isinstance(e, dict)]
    entries: list[dict[str, Any]] = []
    for holder in [*earlier, doc]:
        status, reason = _report_entry(holder, attempt_in_flight=in_flight, now=clock)
        entry: dict[str, Any] = {"attempt": int(holder.get("attempt") or current), "current": holder is doc,
                                 "status": status}
        if reason:
            entry["reason"] = reason
        entries.append(entry)
    seen = {e["status"] for e in entries}
    listed = _bounded_reports(entries)
    projection: dict[str, Any] = {
        "report": next((s for s in REPORT_STATUSES if s in seen), "none"),
        "reports": listed,
        "reports_owed": sum(1 for e in entries if e["status"] == "pending"),
        "reports_in_progress": sum(1 for e in entries if e["status"] == "in_progress"),
        "reports_uncertain": sum(1 for e in entries if e["status"] == "uncertain"),
        "reports_blocked": sum(1 for e in entries if e["status"] == "blocked"),
        "reports_total": len(entries),
        "reports_omitted": len(entries) - len(listed),
    }
    if projection["report"] == "blocked":
        projection["report_reason"] = next(e["reason"] for e in entries if e["status"] == "blocked")
    if any(isinstance(e, dict) and e.get("reversalReport") == "not_implemented"
           for e in [*(doc.get("history") or []), doc]):
        projection["reversal_report"] = "not_implemented"
    return projection


def _bounded_reports(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """At most :data:`REPORT_LIST_LIMIT` of ``entries``, in their own order: the current
    attempt, then unresolved attempts by :data:`_LISTING_PRIORITY` (oldest first), then
    settled ones (newest first). What is left out is still counted by the caller."""
    if len(entries) <= REPORT_LIST_LIMIT:
        return entries
    order = {status: rank for rank, status in enumerate(_LISTING_PRIORITY)}
    settled = ("reported", "none")
    others = sorted(
        (i for i, e in enumerate(entries) if not e["current"]),
        key=lambda i: (order[entries[i]["status"]], -i if entries[i]["status"] in settled else i),
    )
    keep = {i for i, e in enumerate(entries) if e["current"]} | set(others[:REPORT_LIST_LIMIT - 1])
    return [e for i, e in enumerate(entries) if i in keep]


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
            else IccSandboxProvider() if chosen == VISA_ICC
            else RefusingProvider()
        )
    return _provider


#: The largest ceremony result the intake reads, as JSON. Visa's is far smaller.
INTAKE_MAX_BYTES = 16_384


async def intake_assurance(*, hold_id: str, intent: str, result: dict[str, Any]) -> dict[str, Any]:
    """The consumer's Visa ceremony result, handed over by the browser. Fail-closed.

    The one way assurance enters the application: the authenticated
    ``POST /api/payments/assurance``, never a tool or the model. The request names only
    the hold — by its id, or by the reference a page is given (:func:`hold_reference`) —
    and the intent; the hold's owner, conversation, amount and expiry are the
    server's own record, read for the caller the request authenticated. Refused, by name
    and with nothing stored, unless the Visa rail is selected, the caller is a verified
    customer bound to the hold's conversation, the hold is live, and Visa's ceremony can be
    verified — which no deployment can do yet (``assurance_ceremony_not_configured``).
    """
    def refused(code: str, message: str) -> dict[str, Any]:
        return {"accepted": False, "code": code, "message": message}

    rail = get_provider()
    if isinstance(rail, IccSandboxProvider):
        return refused("assurance_not_taken_on_icc",
                       "This rail takes no browser ceremony result: its purchase intent is created after approval.")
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
    hold = await _owned_hold(hold_id, principal)
    if not hold or hold.get("userId") != principal.user_id or hold.get("sessionId") != principal.session_id:
        return refused("hold_not_found", "There is no approval waiting in this conversation with that id.")
    hold_id = str(hold["id"])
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
    """:meth:`VisaSandboxProvider.committed_purchase` for the caller, or why it does not apply.

    A record that cannot be read describes money that may be held: ``unknown``, never a
    reason to offer a fresh approval.
    """
    rail = get_provider()
    if not isinstance(rail, VisaSandboxProvider):
        return {"state": "not_applicable"}
    try:
        return await rail.committed_purchase(business_ref)
    except PaymentRefusal as refusal:
        return {"state": "refused", "reason": refusal.code}
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("payments: could not read the payment record for a purchase")
        return {"state": "unknown", "exposure": "POSSIBLE", "reason": "payment_record_unavailable",
                "recoverable": False}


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


async def claim_finalization(business_ref: str, *, attempt: int | None = None, by: str = "recovery") -> dict[str, Any]:
    """:meth:`VisaSandboxProvider.claim_finalization` for the caller.

    ``not_applicable`` on a rail with no payment record to coordinate with — the simulated
    rail takes no money, so nothing can be released under its order. A store failure is a
    refusal: no order is written on a claim that was not made.
    """
    rail = get_provider()
    if not isinstance(rail, VisaSandboxProvider):
        return {"state": "not_applicable"}
    try:
        return await rail.claim_finalization(business_ref, attempt=attempt, by=by)
    except PaymentRefusal as refusal:
        return {"state": "refused", "reason": refusal.code}
    except Exception:  # noqa: BLE001 - not claimed, so not written; the payment's record still says what it holds
        logger.exception("payments: could not claim the right to write a paid order")
        return {"state": "refused", "reason": "payment_record_unavailable"}


async def finish_finalization(
    business_ref: str, claim: dict[str, Any], *, outcome: str, proof: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record how the order write a :func:`claim_finalization` claim covered ended. Best effort:
    a claim left as it is keeps its reversal refused, which is the safe side. ``proof``: see
    :meth:`VisaSandboxProvider.finish_finalization`."""
    if claim.get("state") != "claimed":
        return {"state": "not_applicable"}
    rail = get_provider()
    if not isinstance(rail, VisaSandboxProvider):
        return {"state": "not_applicable"}
    try:
        return await rail.finish_finalization(business_ref, str(claim.get("token") or ""), outcome=outcome,
                                              attempt=claim.get("attempt"), proof=proof)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("payments: could not record how a paid order write ended")
        return {"state": "unrecorded"}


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
