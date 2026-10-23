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
  the demo identity. Evidence arrives only through :func:`accept_ceremony`, called by an
  authenticated HTTP endpoint the browser posts to, and never by a tool.
* **The ceremony is not available in this deployment.** Visa's passkey experience needs
  ICC/VPP settings for the application (a client application id and an API key for the
  iframe) and a way to verify its result; neither is configured. :func:`accept_ceremony`
  therefore refuses with ``assurance_ceremony_not_configured``, and every purchase that
  needs assurance stops before any consent is spent.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from .principal import PaymentPrincipal, same_owner

SOURCE_VISA_PASSKEY = "visa_passkey"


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
    #: The instruction this evidence was spent on; evidence is single-use.
    used_by: str = ""

    def record(self) -> dict[str, Any]:
        return {"id": f"assure-{self.evidence_id}", "kind": "assurance", **asdict(self)}


def from_record(doc: dict[str, Any]) -> AssuranceEvidence:
    fields = {k: doc[k] for k in AssuranceEvidence.__dataclass_fields__ if k in doc}
    return AssuranceEvidence(**fields)


def ceremony_configured() -> bool:
    """Whether this deployment can run and verify Visa's consumer authentication.

    False until the application's ICC/VPP settings and a verification method for the
    ceremony's result exist. There is deliberately no configuration switch that makes
    this true without them.
    """
    return False


def accept_ceremony(
    principal: PaymentPrincipal, *, hold: dict[str, Any], result: dict[str, Any], now: float | None = None,
) -> AssuranceEvidence:
    """Evidence from the consumer's own Visa ceremony, bound to one hold. The only constructor
    production code has. Refuses while the ceremony cannot be verified."""
    if principal.refusal():
        raise AssuranceError(principal.refusal(), "assurance needs a verified, bound consumer")
    if not ceremony_configured():
        raise AssuranceError(
            "assurance_ceremony_not_configured",
            "Visa's consumer authentication is not configured for this application, so no "
            "assurance can be accepted.",
        )
    raise AssuranceError(  # pragma: no cover - unreachable until a verifier exists
        "assurance_unverifiable", "no verifier for Visa's ceremony result is implemented"
    )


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
    if evidence is None:
        raise AssuranceError("payment_assurance_required", "no Visa authentication for this purchase")
    if evidence.source != SOURCE_VISA_PASSKEY or not evidence.verification:
        raise AssuranceError("assurance_not_genuine", "the evidence did not come from Visa's ceremony")
    if not same_owner(evidence.owner, principal):
        raise AssuranceError("assurance_wrong_owner", "the evidence belongs to another consumer or conversation")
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
    instruction_created_at: float,
    now: float | None = None,
) -> AssuranceEvidence:
    """Evidence for changing or cancelling an instruction: new, unspent, after its creation."""
    when = now if now is not None else time.time()
    if evidence is None:
        raise AssuranceError("payment_assurance_required", "changing an instruction needs fresh authentication")
    if evidence.source != SOURCE_VISA_PASSKEY or not evidence.verification:
        raise AssuranceError("assurance_not_genuine", "the evidence did not come from Visa's ceremony")
    if not same_owner(evidence.owner, principal):
        raise AssuranceError("assurance_wrong_owner", "the evidence belongs to another consumer or conversation")
    if evidence.received_at <= instruction_created_at:
        raise AssuranceError("assurance_not_fresh", "the evidence predates the instruction")
    if evidence.used_by or when >= evidence.expires_at:
        raise AssuranceError("assurance_not_fresh", "the evidence is spent or expired")
    return evidence


def new_evidence_id() -> str:
    return uuid.uuid4().hex
