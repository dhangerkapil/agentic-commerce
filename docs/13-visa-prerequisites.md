# Visa prerequisites: what is verified, what is built, and what is still needed

Status at **2026-10-23 18:10 UTC**. This records the prerequisite checks for the Visa Intelligent Commerce
(VIC) integration through Visa's hosted MCP server, what is built, and what the live sandbox checks observed.
Nothing here claims a Visa MCP result: no request has reached Visa's MCP server yet.

**The Visa sandbox rail is implemented in part, and deployed switched off** (the simulated rail is selected in
both applications):

- **Built and tested offline, against fakes on the wire:** server-side token minting with a Key Vault signer;
  Visa's encryption-key validation; the MCP session lifecycle with an explicit `DELETE`; a tool-contract
  registry; a payment ledger written before every step; caller binding and isolation; the assurance gate,
  with evidence bound to its intent and spent once; exclusive use of a purchase instruction by either one
  purchase or one cancellation; a fail-closed assurance intake endpoint; the Cybersource sandbox
  authorization; outcome reporting; lifecycle-checked read-only reconciliation; one owned reversal; an owned,
  manual recovery that writes the order or booking an authorized payment paid for; and manual delivery of an
  owed outcome report that provably never left. The guarantees in [What we built](#what-we-built) are what
  those tests check. They are not observed live.
- **Unfinished engineering**, ours to finish and not something Visa owes: reading an issued credential (it
  waits on an observed `get-transaction-credentials` answer); verifying the passkey ceremony's result (the
  intake refuses until a verifier exists); reporting a reversal to Visa (what `confirmations` expects for one
  is unobserved); reviewing and pinning the tool schemas after discovery, which is also what lets an owed
  report be sent at all; the screens for cancelling or changing an instruction; and screens for the recovery
  and owed-report routes, which are authenticated API routes only.
- **Provider-controlled:** the assigned VIC project and its MLE Key-ID, signer registration, ICC/VPP settings
  for the passkey experience, Appendices B and C with the minimal discovery claims, and a VIC-issued credential
  authorizing through the merchant's Smartpay configuration.

*Unverified* below means the information or behaviour has not been established from the evidence available
to us. It is not proof that anything is missing at Visa.

## Short answer

| Question | Status |
|---|---|
| Is a sandbox MCP signing key registered with Visa for us? | **Unverified.** No assigned MLE Key-ID, signer configuration or registration record was located, so registration could not be checked. Not proved absent at Visa. Our own signing key now exists in Key Vault, ready for registration (fingerprint below). |
| Do we have VIC access (a VIC-enabled Visa Developer Platform project)? | **Unverified.** No assigned project, MLE Key-ID, client or application ID, or VIC credential was located in the sources available to us. Not proved absent at Visa. |
| Will VIC-issued sandbox credentials authorize through our existing Cybersource test setup (the Smartpay test processor)? | **Unverified, and left open in Visa's own reply.** The processor half is now shown: the merchant's Cybersource sandbox accepted a network-token authorization (and its reversal) built by this code from vault-held credentials. A *VIC-issued* token and cryptogram has not been tried, because none can be issued yet. The Smartpay configuration change is complete and is not to be requested again. |

No provider rejection has occurred at Visa: nothing has been sent that Visa could reject. Discovery stops in
our own code, before any request, because a token cannot be minted without the MLE Key-ID.

## What was checked

**Documented requirements** (Visa's written answers and its public toolkit, `github.com/visa/ai` at
`1c544e5c`):

- To connect and list tools, Visa needs only a **registered signing key** and a **valid encrypted token**.
  VIC tools additionally need the VIC API key pair, client and application IDs, and message-level encryption
  (MLE). VTS tools need a separate key pair valid in Visa's certification environment.
- **We generate and keep our own signing key pair, and Visa registers only its public key**, under the
  project's MLE Key-ID. The token is a JWS (`RS256`) signed with that private key, encrypted as a JWE
  (`RSA-OAEP-256`, `A256GCM`) to Visa's published key, with `kid` set to the MLE Key-ID. The signing key's
  Key-ID must equal the MLE Key-ID. A token lasts at most an hour; renewing means a new token and a new session.
- Every session must be ended with an HTTP `DELETE`; the MCP layer has no idempotency, and a timeout is an
  unknown outcome.
- **A contract gap:** the written answers make the VIC and VTS credentials tool-specific, but the toolkit's
  token manager validates all ten token fields, VIC and VTS values included, as non-empty. The answers refer
  to Appendices B and C, which were not in the material supplied to us. So the minimal claims for a
  discovery-only token are not yet established.
- The toolkit's VIC examples call `enroll-card`, `initiate-purchase-instruction`,
  `update-purchase-instruction`, `cancel-purchase-instruction`, `get-transaction-credentials` and
  `confirmations`. `enroll-card` takes a card token provisioned through VTS, so a purchase journey that uses it
  needs either VTS access or a sandbox enrollment reference from Visa. Discovery does not.

**Local checks** (our machine and our Azure configuration; not provider evidence):

- The existing Cybersource sandbox certificates and configuration passed local checks beforehand and are kept
  as they are. Local checks do not establish remote authentication, entitlement or registration.
- A names-only search of every configuration source we can reach (local secret folder, the supplied Visa
  folder, environment variables, this repository, both azd environments, the Caldova Key Vaults, the
  Container Apps and the Foundry project's connections) located **no** assigned VDP project, MLE Key-ID,
  client or application ID, VIC or VTS credential, or record of a registered signer. One Key Vault's data
  plane could not be read. This is a gap in the evidence available to us, not proof that Visa has not
  provisioned the account, and the search is not to be repeated.

**Live results** (public endpoints only, 2026-10-23 02:21Z):

- TLS 1.3 to `sandbox.mcp.visa.com` validated against the public CA store. That authenticates the HTTPS
  origin that publishes Visa's token-encryption key.
- That key (`/.well-known/jwks`) was reachable and valid: one RSA-2048 key, its certificate issued by "Visa
  Sandbox Issuing CA", valid to 2027-09-29. The response carries only that leaf certificate. That is not a
  missing prerequisite: the key came from the validated origin, and the toolkit's extra certificate-pin and CA
  settings are optional.
- No authenticated request, MCP initialization, tool listing, session, key generation, credential issuance or
  payment was performed.

**The blocked live step:** authenticated MCP initialization and tool discovery were not attempted, because no
usable assigned MLE Key-ID or signer configuration, and no evidence of a signer registration, has been
located. Registration is not proved absent at Visa. This is a configuration and evidence prerequisite, not a
rejection by Visa. Once a Key-ID exists, an HTTP 401 from `initialize` would be an authentication failure to
diagnose — token claims, signature, Key-ID, encryption key, clock — and not, by itself, proof that the signer
is unregistered.

Generating our own signing key is not the obstacle: Visa requires us to generate and keep it, and registers
only its public key. What must not be made up is the assigned MLE Key-ID that the token and the signing key
carry, or a registration that has not been confirmed. No key was generated for this check, and none is needed
yet: whether a signer is already registered for the project is confirmed first, and a key pair is generated
only if registration turns out to be outstanding, for the real Key-ID.

## What is needed from Visa

Three account-specific outcomes remain to be established. This does not claim that any of them is missing at
Visa:

1. **The VIC-enabled sandbox project assigned to our onboarding, with usable configuration:** its reference,
   MLE Key-ID, our client and application IDs, and the authorized, secure way to retrieve the VIC credentials
   and MLE material. Existing provisioning is used if it exists; only a demonstrated missing entitlement is
   requested.
2. **A registered sandbox MCP signer:** confirmation of an existing registration for that project and Key-ID,
   with its public-key fingerprint, or registration of the public key we provide for the real Key-ID. We keep
   the private key.
3. **A supported VIC-to-Smartpay sandbox path:** Visa's VIC engineering and acceptance sandbox teams resolve
   the interoperability question their reply left open, including any network-token, cryptogram or ICC/VPP
   enablement, under the existing processor support case. The completed Smartpay change is not repeated.

There is also a narrow documentation gap: **Appendices B and C**, and the **minimal token claims for
discovery** with only a registered signer, which resolve the discrepancy with the toolkit's mandatory VIC and
VTS fields. If the purchase journey uses `enroll-card`, the supported sandbox enrollment reference, or the VTS
route, is clarified then; it is not a discovery requirement.

Outcomes 1 and 2, with an agreed token contract, unlock authenticated discovery. Outcome 3 is needed before an
end-to-end processor result can be claimed. The single consolidated request covering these points, Appendices
B and C and the minimal discovery claims included, is the reviewer's draft `VISA-REQUIREMENTS.md` (kept
outside this repository). It has **not been sent**; the reviewer coordinates it through the existing channel,
and no new support case is opened. The public key to register is the vault key below. That key is
non-exportable, so its private half cannot leave the vault: signing happens inside Key Vault.

## Live checks, 23 October 2026 (UTC)

| Check | Time | Observed |
|---|---|---|
| Visa's encryption key, `https://sandbox.mcp.visa.com/.well-known/jwks` | 06:02 | Fetched over public-CA HTTPS and validated by the code that mints tokens: kid `4e31087e-7493-4f17-8417-9d3cbb64db9e`, leaf certificate SHA-256 `0a23e6460aa22577a45b8496d0c0599289e9b650bccefd3a85984d35818d8e48`, valid until 2027-09-29. |
| Organization vault and signing key | 05:56–05:57 | Vault `ac-commerce-kv-58b7` (RBAC, Entra-only, public network access permitted by the Caldova subscription). Key `visa-caldova-mcp-signer`: RSA-2048, sign and verify only, non-exportable. **Public-key (SPKI) SHA-256 `5fa68d873afc36aa68df3ef56ff3d9d9e46d24f6cd229ec5e9ad234c2ec83783`**. One signature from it verified locally. |
| Organization credentials in the vault | 06:02 | Consumer-id key and the existing Cybersource sandbox credentials present (loaded without printing; the processor credentials parse and pass their certificate checks). All nine `visa-caldova-*` Visa items absent: nothing was located to load. |
| Discovery (`initialize`, `tools/list`, `DELETE`) | 06:03 | **Not sent.** Token minting refuses: `missing bundle items for a discovery token: mle-key-id`. |
| Cybersource sandbox, processor leg only | 06:05 | Network-token authorization, capture off, reference `ac-proc-20261023060510-1775`: HTTP 201 `AUTHORIZED` (processor response 100), then reversed once: HTTP 201 `REVERSED`. Cybersource's documented rejection trigger under its own reference: HTTP 400 `INVALID_REQUEST/INVALID_DATA`, classified "not authorized, nothing held". The card and cryptogram were Cybersource's documented sandbox test values, **not VIC-issued**: this shows the processor leg only, not VIC interoperability. |

Provisioning is reproducible from [`scripts/provision_payment_vault.sh`](../scripts/provision_payment_vault.sh)
(dry run by default). The deployment selects the simulated rail. Switching to the Visa sandbox rail is one azd
variable, `AC_PAYMENT_PROVIDER=visa_sandbox`, and is pointless until the provider items above exist and the
unfinished engineering is done: every purchase would be refused before the shopper's approval is used, which
the trust panel then says, naming each item that is not ready, its state and who owns it.

The vault holds two kinds of secret, and they are treated differently. The signing key is non-exportable:
its private half never leaves Key Vault. Every other value — the organization's Visa credentials once they
exist, the consumer-id key, the Cybersource sandbox credentials — is read by the API's own managed identity
into the trusted backend's memory for the call that needs it. None is written to a log, the ledger, the model
or the browser. One vault for the customer organization, shared by both applications, is an engineering
choice; Visa has not stated a vault or registration-count requirement.

## What we built

All of the following is implemented in `src/<package>/payments/` (byte-identical in both applications) and
covered by `tests/test_payments.py` and the checkout or booking integration tests, against fakes on the wire.
Those tests include the reviewer's offline reproductions of 23 October, rerun against this code with sockets
denied. Tests prove the code's rules. They are not evidence that Visa's sandbox behaves as assumed, and none of
these paths has run against Visa.

- A trusted Azure backend that signs with our key inside Key Vault, mints the tokens server-side (toolkit
  claims, scoped to their purpose: a discovery token carries the Key-ID and no API secret), and keeps keys,
  tokens and issued credentials out of the model's context, the browser and every log. A token lives 120 to
  3600 seconds. The floor is ours: a token counts as expired 60 seconds early, so a shorter one would expire
  as it was issued.
- **Session cleanup, keyed on the session id Visa issued, not on how far opening got.** An id that arrived in
  the headers of an `initialize` that was then cancelled, or whose body was lost, is still `DELETE`d. The
  `DELETE` is bounded (10 seconds) and keeps running when its caller is cancelled; shutdown waits for it
  rather than sending another. The record says `closed`, and the turn says the session was closed, only when
  Visa acknowledged the `DELETE` with a 2xx. A 404, a 405, an error or no answer is recorded as such
  (`close_unconfirmed` and similar). An `initialize` lost before any id arrived is `open_unknown`, because a
  session may exist that cannot be named. A later close never relabels either as "nothing was opened". The
  public sample sends no `DELETE` at all: the MCP SDK's `close()` only stops the local transport.
- **No replay after an uncertain outcome.** Nothing that creates, changes, issues or reports is retried, and
  nothing is replayed after a 401; only read-only listings and lookups retry, within bounds. A call counts
  as not executed — the one result that lets a purchase be tried again — only when the protocol proves it:
  it was never sent (no connection), it got an HTTP 401, or it got a JSON-RPC parse, invalid-request,
  unknown-method or invalid-parameters error. Every other HTTP status (408, 409, 422 and 429 included) and every
  tool error (`isError`) is unknown and blocks every repeat. The public sample retries any tool on an
  authentication error; that pattern is not reused.
- **A ledger written before every step is sent,** with the attempt's own reference, a request fingerprint and
  the provider's correlation. Each attempt carries `<business reference>-a<attempt>` to Visa (as
  `transactionReferenceId`) and to Cybersource (as the merchant reference), so a processor record can be tied
  to exactly one attempt.
- **Money moves only forward, and reporting is tracked beside it.** The processor's answer is recorded before
  the outcome report is attempted. Nothing after it — reporting, auditing, cleanup, or a store write that fails
  — changes it: a granted authorization stays `authorized`/`HELD` with its processor reference. Whether Visa was
  told is a separate `report` field (`pending`, `reported`, `not_reported`, `report_unknown`,
  `report_tool_error`). A purchase is attempted again only after a decline, a proven non-execution or an
  authoritative reversal. Any record whose authorization steps show money held, or possibly held, blocks a new
  attempt, whatever its state word says.
- **An authorized payment and its order (or booking) are not one transaction, and the gap has an owned
  recovery.** The exact purchase and consent the order will be written from are stored with the payment's
  ledger claim, in the same write, before anything is sent. After the hold is redeemed, the payment and the
  insert run as one unit that a cancelled turn — a closed browser, a stream deadline — cannot split; that
  protects against cancellation only. The insert is tried three times within the turn, insert-if-absent, so a
  write that landed before an error is recognised rather than duplicated. If the store still fails, or the
  process stops between the authorization and the insert, the payment stays authorized and held, the turn
  reads as unknown (never "not placed"), and the customer is told not to confirm again or start over. The order
  or booking is then written by an owned recovery route (`POST /api/payments/recover`, authenticated, for the
  caller's own cart or itinerary) from the stored record: insert-if-absent, with no new approval, hold or
  authorization, and an unknown payment is left unknown. Nothing runs the recovery on a timer, and nothing
  reverses an authorization automatically: the owned reversal below is a separate, deliberate provider
  operation whose own outcome can be unresolved.
- **A refused repeat keeps the earlier attempt's money in view.** A repeated purchase sends nothing new, and
  its answer carries the earlier attempt's own status, exposure and references — unknown with what it may
  hold, or authorized and held — so the customer is never told "nothing is held, start a new checkout" while
  an earlier attempt may hold money.
- **Reconciliation, read-only, settled only on consistent lifecycle evidence.** An unknown authorization is
  settled as `authorized` only when all of these hold:
  1. a transaction ID the attempt already received, if it is a valid ID, is retrieved, and the record returned
     names that same ID;
  2. the search by the attempt's exact reference answered;
  3. **exactly one** record matches the attempt in every respect: this attempt's exact reference and our
     merchant ID; an `ics_auth` application that succeeded; the purchase's total and currency; no reversal,
     void, refund or capture on the record; no partial authorized amount — and it is the known transaction
     when there is one;
  4. no other record carries the attempt's reference or names the matching authorization. A related reversal,
     void, refund or capture leaves it unresolved (`related_lifecycle_record`); any other related record is
     ambiguity (`ambiguous_related_records`);
  5. the authorization's own Transaction Details record — read by ID when only the search found it — names
     the same ID, still matches every criterion, and links to no related transaction
     (`_links.relatedTransactions`).

  Anything else leaves the purchase unresolved, with the reason and each rejected record's mismatches noted.
  An empty search settles nothing, because indexes lag. An unknown credential issuance, where no
  authorization was ever sent, is never settled from processor records. Not verified against the sandbox:
  how soon Transaction Search and the Details links reflect a later reversal or capture.
- **One owned reversal.** It is sent at most once per authorization, unless an earlier try is proved never to
  have been sent. It moves the purchase to `reversed` only on the processor's answer that it is reversed.
  Reporting that reversal to Visa is unfinished engineering; it is recorded as owed.
- Caller isolation: tenant, organization, application, person and conversation bound from the verified
  identity; demo identities refused; no tool argument can select who pays or with what.
- **Assurance, never fabricated.** The public sample's constant `assuranceData` has no constructor here.
  Evidence can enter only through the authenticated intake (`POST /api/payments/assurance`), which takes the
  hold's amount, owner and expiry from the server's own record. The intake refuses every request by name
  until the ceremony can be verified. Evidence states what it is for: `create` an instruction for one hold, or
  `cancel` one named instruction. A check refuses any other hold, amount, merchant, card, instruction, owner
  or intent. The evidence is spent atomically before the call it authorizes is sent, and a cancellation moves
  the instruction to `cancelling` only if nobody changed it in the meantime, so two cannot both be sent. A
  purchase takes the instruction the same way (`active` → `in_use`) immediately before it requests a
  credential, so a purchase and a cancellation cannot both use it: whichever write lands first wins, the other
  sends nothing, and neither final write lands over a state the other reached. An instruction or cancellation
  whose answer is a tool error or unknown is never retried.
- Outcome reporting to Visa (`confirmations`) with only the processor's own fields, for approvals and
  declines. The report's inputs are stored with the money, from an allowlist that excludes any credential. A
  report that provably never left — `pending`, or `not_reported` with its one step refused before execution —
  can be delivered by hand, once, through `POST /api/payments/report` (authenticated, for the caller's own
  purchase, claimed atomically so two deliveries cannot both send). A report whose delivery is uncertain
  (`report_unknown`, `report_tool_error`, or a step that may have left) is never sent again. Nothing schedules
  it, and it sends nothing until the `confirmations` schema has been observed and pinned. A retry of the
  purchase — after a decline, say — keeps the earlier attempt's report, owed or uncertain, addressable by
  attempt (`earlierReports`), so it is neither dropped nor confused with the new attempt's; delivery is
  refused while an attempt is in flight on the record. A report for an
  authorization known only from reconciliation carries what the attempt can name itself; the processor's own
  codes, never received, are left out rather than invented. Whether Visa accepts such a report is unverified.
- **Engineering policy, not a Visa requirement:** we may also pin Visa's token-encryption certificate (its
  fingerprint or issuing CA, which the toolkit supports as an option) and alert when it rotates. That is our
  own hardening choice (`AC_VISA_JWKS_CERT_SHA256`, unset). Visa has not stated it as a prerequisite, and not
  pinning says nothing about our enablement.

**Not finished.** The unfinished engineering listed at the top is shown on the trust panel as `engineering`
items, each with its state: credential reader, ceremony verifier, reversal reporting and tool schemas
(`missing here`), and owed report delivery (`unverified`: built and tested offline, never sent to Visa).
Visa-owned items this build cannot observe — signer registration, the ICC/VPP settings for consumer
authentication, VIC to Smartpay — read `unverified`, never `missing`: our unwritten verifier is not evidence
that Visa's settings are absent. Card enrollment (`enroll-card`) and changing an instruction are not built,
because they wait on Visa material. Cancelling an instruction is implemented in the provider but not offered in
the UI, since no instruction can exist before the ceremony does. A paid order or booking is never voided
automatically; the same-turn guard flags it for reconciliation instead of deleting it.

**Correction (2026-10-23, morning).** An earlier version of this page called generating our own signing key an
invented credential, listed a certificate pin for Visa's token-encryption key as a Visa prerequisite, and read
missing evidence as missing provisioning. All three are corrected above.

**Correction (2026-10-23, 09:30 UTC).** The version reviewed at 06:57 UTC overstated what was finished and
what was guaranteed:

- It called the integration implemented without naming the unfinished engineering.
- It promised a `DELETE` for every session and no replay of an uncertain call. The code fell short of both
  promises: it treated every 4xx and every tool error as safely failed, could skip the `DELETE` for an
  `initialize` cancelled after its session id arrived, and said "closed" for unconfirmed closes.
- It could file a granted authorization as `failed_safe` after a reporting failure and let it be attempted
  again.
- It settled reconciliation on any single record with reason code 100.
- It described every vault secret as never leaving the vault; only the signing key cannot.
- It presented one vault per organization as a Visa rule; it is an engineering choice.

The code was corrected, with offline regression tests for each case, and this page now describes what those
tests check. An independent code review of the corrections then found one more defect. A turn cancelled after
the processor authorized could stop the order (or booking) from being written, leaving money held with no
order. The payment and its insert now run as one unit that finishes behind a cancelled turn, with a
regression test in each application.

**Correction (2026-10-23, 18:10 UTC).** The version reviewed at 16:51 UTC still overstated what was finished and
what was guaranteed, and the reviewer reproduced five defects offline:

- A purchase could read its instruction as active, lose the race to a cancellation that finished first, and
  then request a credential, authorize, and overwrite `cancelled` with `used`.
- A repeated purchase refused by the ledger was reported as `not_sent`/`NONE`, and checkout then told the
  shopper nothing was held and to start a new checkout, while the earlier attempt was unknown or authorized.
- Reconciliation settled an exact authorization as `authorized` although a successful same-attempt reversal of
  it was among the records, and it did not require a retrieved record to name the transaction asked for.
- An ordinary order-insert failure after the authorization left money held with no order and nothing that
  could write it; this page called process death "the one case left" and implied the reversal would release
  the hold.
- An owed outcome report could not be delivered at all; and the trust panel derived a Visa-owned `missing`
  from our own unwritten verifier.

Each is now fixed as described above, with offline regression tests in both applications and the reviewer's
own reproductions rerun. An independent code review of these fixes found one more defect: a retry after a
decline dropped the decline's still-owed report from everything that tracks or delivers reports. Earlier
attempts' reports are now carried by attempt, with a regression test that fails without the fix. The
fail-closed engineering that does not need Visa is not finished: the items under *Unfinished engineering*
remain.