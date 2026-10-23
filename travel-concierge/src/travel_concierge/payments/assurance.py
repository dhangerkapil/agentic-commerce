"""Consumer assurance: the genuine Visa authentication that a real instruction requires.

Consent, authentication and authorization are three different things, and this module is
about the second. The application already establishes consent — the later-turn approval
of an exact total. Visa requires, separately, that the consumer *authenticates* with
Visa's own experience (a passkey, with a one-time passcode as fallback), and that the
result is bound to the consumer, the tokenized card, the purchase instruction and its
limits. Changing or cancelling an instruction needs that again.

What this module refuses to do is the point of it:

* **It never builds assurance.** Visa's public sample builds its ``assuranceData`` from a
  constant with a fresh timestamp. Sending that would claim an authentication that never
  happened. There is no code path here that produces evidence from anything but the
  consumer's own ceremony.
* **Nothing the model says counts.** Not a confirmation string, not a tool argument, not
  the demo identity. Evidence arrives only through :func:`accept_ceremony`, called by the
  authenticated intake endpoint the browser posts to (``POST /api/payments/assurance``),
  and never by a tool. The intake binds it to the server's own record of the hold.
* **Evidence says what it is for, and is spent once.** ``intent`` is ``create`` (a new
  instruction for one hold) or ``cancel`` (one existing instruction, named by
  ``instruction_ref``). A check refuses evidence for any other hold, amount, merchant,
  card, instruction, owner or intent, and the provider spends it atomically before the
  call it authorizes is sent.
* **The ceremony is not available in this deployment.** Visa's passkey experience needs
  ICC/VPP settings for the application (a client application id and an API key for the
  iframe) — Visa's to issue — and a verifier for its result, which is engineering not yet
  written because the result's format has not been seen. :func:`accept_ceremony` therefore
  refuses with ``assurance_ceremony_not_configured``, and every purchase that needs
  assurance stops before any consent is spent.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from .principal import PaymentPrincipal, same_owner

SOURCE_VISA_PASSKEY = "visa_passkey"
#: What the consumer authenticated for: a new instruction for one hold, or cancelling one.
INTENT_CREATE = "create"
INTENT_CANCEL = "cancel"
INTENTS = frozenset({INTENT_CREATE, INTENT_CANCEL})


class AssuranceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class AssuranceEvidence:
    evidence_id: str
    owner: dict[str, str]
    #: The consent hold this ceremony approved.
    hold_id: str
    amount: str
    currency: str
    merchant_name: str
    #: The tokenized card the consumer authenticated for.
    enrollment_ref: str
    received_at: float
    expires_at: float
    source: str
    #: What Visa's experience returned, passed through to Visa as ``assuranceData``.
    verification: list[dict[str, Any]] = field(repr=False)
    #: :data:`INTENT_CREATE` or :data:`INTENT_CANCEL`. No default that a check would accept.
    intent: str = ""
    #: For ``cancel``, Visa's id of the instruction the consumer authenticated to cancel.
    instruction_ref: str = ""
    #: The instruction this evidence was spent on; evidence is single-use.
    used_by: str = ""

    def record(self) -> dict[str, Any]:
        return {"id": f"assure-{self.evidence_id}", "kind": "assurance", **asdict(self)}


def from_record(doc: dict[str, Any]) -> AssuranceEvidence:
    fields = {k: doc[k] for k in AssuranceEvidence.__dataclass_fields__ if k in doc}
    return AssuranceEvidence(**fields)


def ceremony_verifier_written() -> bool:
    """Whether this build can verify the ceremony's result and bind it to a hold.

    False: no verifier is written, because no ceremony result has been observed to write
    one against. This is our engineering and only that. It says nothing about whether the
    application's ICC/VPP settings exist at Visa, which nothing in this build can read.
    """
    return False


def ceremony_configured() -> bool:
    """Whether this deployment can run and verify Visa's consumer authentication.

    Needs the application's ICC/VPP settings, which Visa issues and this build cannot
    observe, and our verifier for the ceremony's result, which is where those settings
    would be read and checked. False while the verifier is unwritten, whatever the settings
    are — so a false here is never evidence that Visa's settings are missing. There is
    deliberately no configuration switch that makes this true without them.
    """
    return ceremony_verifier_written()


def accept_ceremony(
    principal: PaymentPrincipal,
    *,
    hold: dict[str, Any],
    intent: str,
    result: dict[str, Any],
    instruction: dict[str, Any] | None = None,
    now: float | None = None,
) -> AssuranceEvidence:
    """Evidence from the consumer's own Visa ceremony, bound to one hold and one intent.

    The only constructor production code has, reached only through the intake endpoint.
    ``hold`` (and, to cancel, ``instruction``) are the server's own records, read for the
    caller; nothing in ``result`` may name a hold, amount, merchant, card or person.
    Refuses while the ceremony cannot be verified.
    """
    if principal.refusal():
        raise AssuranceError(principal.refusal(), "assurance needs a verified, bound consumer")
    if intent not in INTENTS:
        raise AssuranceError("assurance_wrong_intent", "the ceremony must be for creating or cancelling an instruction")
    if intent == INTENT_CANCEL and not (instruction or {}).get("instructionId"):
        raise AssuranceError("assurance_wrong_instruction", "there is no instruction to cancel for this hold")
    if not ceremony_configured():
        raise AssuranceError(
            "assurance_ceremony_not_configured",
            "Visa's consumer authentication is not configured for this application, so no "
            "assurance can be accepted.",
        )
    raise AssuranceError(  # pragma: no cover - unreachable until a verifier exists
        "assurance_unverifiable", "no verifier for Visa's ceremony result is implemented"
    )


def _genuine_and_owned(evidence: AssuranceEvidence | None, principal: PaymentPrincipal, missing: str) -> AssuranceEvidence:
    if evidence is None:
        raise AssuranceError("payment_assurance_required", missing)
    if evidence.source != SOURCE_VISA_PASSKEY or not evidence.verification:
        raise AssuranceError("assurance_not_genuine", "the evidence did not come from Visa's ceremony")
    if not same_owner(evidence.owner, principal):
        raise AssuranceError("assurance_wrong_owner", "the evidence belongs to another consumer or conversation")
    return evidence


def check_for_instruction(
    evidence: AssuranceEvidence | None,
    *,
    principal: PaymentPrincipal,
    hold_id: str,
    amount: str,
    currency: str,
    merchant_name: str,
    enrollment_ref: str,
    now: float | None = None,
) -> AssuranceEvidence:
    """The evidence, if it may create the instruction for this exact purchase."""
    when = now if now is not None else time.time()
    evidence = _genuine_and_owned(evidence, principal, "no Visa authentication for this purchase")
    if evidence.intent != INTENT_CREATE or evidence.instruction_ref:
        raise AssuranceError("assurance_wrong_intent", "the evidence was not given to create an instruction")
    if evidence.hold_id != hold_id:
        raise AssuranceError("assurance_wrong_hold", "the evidence approved a different hold")
    if (evidence.amount, evidence.currency) != (amount, currency):
        raise AssuranceError("assurance_wrong_amount", "the evidence approved a different amount")
    if evidence.merchant_name != merchant_name:
        raise AssuranceError("assurance_wrong_merchant", "the evidence approved a different merchant")
    if evidence.enrollment_ref != enrollment_ref:
        raise AssuranceError("assurance_wrong_card", "the evidence approved a different card")
    if when >= evidence.expires_at:
        raise AssuranceError("assurance_expired", "the evidence has expired")
    if evidence.used_by:
        raise AssuranceError("assurance_already_used", "the evidence was already spent on an instruction")
    return evidence


def check_fresh_for_change(
    evidence: AssuranceEvidence | None,
    *,
    principal: PaymentPrincipal,
    instruction: dict[str, Any],
    intent: str = INTENT_CANCEL,
    now: float | None = None,
) -> AssuranceEvidence:
    """Evidence for changing or cancelling ``instruction``: given for that intent and that
    instruction — its hold, card, amount and merchant — after it was created, unspent."""
    when = now if now is not None else time.time()
    evidence = _genuine_and_owned(evidence, principal, "changing an instruction needs fresh authentication")
    if intent not in INTENTS - {INTENT_CREATE} or evidence.intent != intent:
        raise AssuranceError("assurance_wrong_intent", "the evidence was not given for this change")
    if not evidence.instruction_ref or evidence.instruction_ref != str(instruction.get("instructionId") or ""):
        raise AssuranceError("assurance_wrong_instruction", "the evidence names a different instruction")
    if evidence.hold_id != str(instruction.get("holdId") or ""):
        raise AssuranceError("assurance_wrong_hold", "the evidence approved a different hold")
    if evidence.enrollment_ref != str(instruction.get("enrollmentRef") or ""):
        raise AssuranceError("assurance_wrong_card", "the evidence approved a different card")
    limits = instruction.get("limits") or {}
    if (evidence.amount, evidence.currency) != (limits.get("amount"), limits.get("currency")):
        raise AssuranceError("assurance_wrong_amount", "the evidence approved a different amount")
    if evidence.merchant_name != limits.get("merchant"):
        raise AssuranceError("assurance_wrong_merchant", "the evidence approved a different merchant")
    if evidence.received_at <= float(instruction.get("createdAt") or 0):
        raise AssuranceError("assurance_not_fresh", "the evidence predates the instruction")
    if evidence.used_by or when >= evidence.expires_at:
        raise AssuranceError("assurance_not_fresh", "the evidence is spent or expired")
    return evidence


def new_evidence_id() -> str:
    return uuid.uuid4().hex
