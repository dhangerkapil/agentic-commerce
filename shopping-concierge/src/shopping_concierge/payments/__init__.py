"""The payment provider boundary: where a consented purchase meets a real payment rail.

Everything above this package decides *whether* a purchase may happen: the later-turn
consent hold, Decision-1's action check, the server's own limits. This package decides
*how* it is paid, and it is the only code in the application allowed to talk to a
payment provider.

Three providers, selected by ``AC_PAYMENT_PROVIDER``:

* ``simulated`` (the default) is what the application always did: the order or booking
  is recorded and no money moves. It says so on every receipt.
* ``visa_sandbox`` is the Visa Intelligent Commerce path through Visa's hosted MCP
  server, with authorization at the Cybersource sandbox. It refuses, before any consent
  is spent, unless every prerequisite is present: an authenticated caller, the customer
  organization's Visa credentials and registered signer, pinned tool schemas, an enrolled
  card, genuine consumer assurance for this exact purchase, and the processor
  credentials. A missing prerequisite is reported by name, never filled in.
* ``visa_icc`` is Visa Intelligent Commerce Connect: Visa's agentic tokens through Visa
  Acceptance's REST APIs, with authorization at the
  Visa Acceptance sandbox. It keeps ``visa_sandbox``'s record keeping and runs entirely
  after the customer approved the exact total, with Visa Acceptance's sandbox test card and
  Visa's sandbox test passkey value, both from the vault and both named on every payment.

Rules this package keeps, and why they are not optional:

* **Credentials come from the server, never from the model.** No tool argument selects
  an organization, a consumer, a card or a key. The caller is bound from the request's
  verified identity by middleware, the same way the shopper id is.
* **Nothing that creates, changes or issues is retried.** The MCP layer has no
  idempotency, and neither has the processor. Every such call is recorded in the
  ``payments`` ledger *before* it is sent; a timeout or a lost answer leaves it
  ``unknown``, and an ``unknown`` record blocks another attempt for that purchase until
  a read-only lookup settles it.
* **Assurance is never fabricated.** Visa's public sample builds its assurance block
  from constants. On ``visa_sandbox`` this code accepts assurance only from the consumer's
  own ceremony, through one authenticated intake, bound to the consumer, the card, the
  hold, the instruction, its limits and what it was given for, and spent once. On
  ``visa_icc`` the passkey result is Visa's sandbox test value, which the sandbox
  accepts for testing only: it is read from the vault, sent only to Visa
  Acceptance's test hosts, recorded as ``sandbox_test_value`` with every payment it backs,
  and never presented as the customer's own authentication.
* **Money is never downgraded by what follows it.** A granted authorization stays
  granted, with its processor reference, whatever reporting, auditing or cleanup does
  afterwards; reporting is tracked beside it, not in place of it.
* **A lost record is never made up for by paying again.** The order or booking a payment
  pays for is stored with the payment's ledger claim before anything is sent. If the
  processor authorizes and the row cannot be written, it is written later from that
  record by an owned, manual recovery — not by a new approval, hold or authorization.
  A repeated purchase is refused with the earlier attempt's own outcome, never a blank
  "nothing held".
* **An owed report is delivered by hand, once, and only when it provably never left.**
  Anything whose delivery is uncertain is kept as it is, never sent again, and a retry of
  the purchase never drops an earlier attempt's report. Its owner can see each attempt's
  report status (:func:`report_status`) — never its inputs — whatever the money did.
* **Sessions are closed explicitly.** Every MCP session the server issued an id for ends
  with an HTTP ``DELETE``, even one whose initialize never finished, and "closed" is said
  only when the DELETE was acknowledged; otherwise the close is recorded as unconfirmed.
* **Payment credentials are never stored.** A network token and cryptogram live in
  memory for the length of one authorization call and nowhere else.

This package is byte-identical in the Shopping and Travel applications. It imports the
host application only through relative imports. Each application keeps its own database
and telemetry and reads the customer organization's Key Vault with its own identity.
"""

from __future__ import annotations

from .provider import (
    HOLD_OPEN,
    HOLD_REFERENCE_WINDOW,
    PaymentOutcome,
    PaymentRefusal,
    Purchase,
    claim_finalization,
    committed_purchase,
    current_hold,
    deliver_owed_report,
    finish_finalization,
    get_provider,
    hold_is_current,
    hold_reference,
    intake_assurance,
    keeps_records,
    report_status,
    reset_provider,
    run_to_completion,
    shutdown,
)
from .readiness import observe, probe, summary
from .settings import NO_PAYMENT, payment_disclosure, payment_settings

__all__ = [
    "HOLD_OPEN",
    "HOLD_REFERENCE_WINDOW",
    "NO_PAYMENT",
    "PaymentOutcome",
    "PaymentRefusal",
    "Purchase",
    "claim_finalization",
    "committed_purchase",
    "current_hold",
    "deliver_owed_report",
    "finish_finalization",
    "get_provider",
    "hold_is_current",
    "hold_reference",
    "intake_assurance",
    "keeps_records",
    "observe",
    "payment_disclosure",
    "payment_settings",
    "probe",
    "report_status",
    "reset_provider",
    "run_to_completion",
    "shutdown",
    "summary",
]
