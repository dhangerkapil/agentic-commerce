"""The payment provider boundary: where a consented purchase meets a real payment rail.

Everything above this package decides *whether* a purchase may happen: the later-turn
consent hold, Decision-1's action check, the server's own limits. This package decides
*how* it is paid, and it is the only code in the application allowed to talk to a
payment provider.

Two providers, selected by ``AC_PAYMENT_PROVIDER``:

* ``simulated`` (the default) is what the application always did: the order or booking
  is recorded and no money moves. It says so on every receipt.
* ``visa_sandbox`` is the Visa Intelligent Commerce path through Visa's hosted MCP
  server, with authorization at the Cybersource sandbox. It refuses, before any consent
  is spent, unless every prerequisite is present: an authenticated caller, the customer
  organization's Visa credentials and registered signer, pinned tool schemas, an enrolled
  card, genuine consumer assurance for this exact purchase, and the processor
  credentials. A missing prerequisite is reported by name, never filled in.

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
  from constants. This code accepts assurance only from the consumer's own ceremony,
  bound to the consumer, the card, the instruction and its limits.
* **Sessions are closed explicitly.** Every MCP session ends with an HTTP ``DELETE``,
  and a close that was not acknowledged is recorded as unconfirmed rather than assumed.
* **Payment credentials are never stored.** A network token and cryptogram live in
  memory for the length of one authorization call and nowhere else.

This package is byte-identical in the Shopping and Travel applications. It imports the
host application only through relative imports, and each application keeps its own
database, Key Vault, credentials and telemetry.
"""

from __future__ import annotations

from .provider import (
    PaymentOutcome,
    PaymentRefusal,
    Purchase,
    get_provider,
    reset_provider,
    shutdown,
)
from .readiness import observe, probe, summary
from .settings import payment_settings

__all__ = [
    "PaymentOutcome",
    "PaymentRefusal",
    "Purchase",
    "get_provider",
    "observe",
    "payment_settings",
    "probe",
    "reset_provider",
    "shutdown",
    "summary",
]
