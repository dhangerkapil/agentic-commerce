# Visa prerequisites: what is verified, what is built, and what is still needed

Status at **2026-10-24 14:55 UTC**. This records the prerequisite checks for the Visa Intelligent Commerce
(VIC) integration through Visa's hosted MCP server, what is built, and what the live sandbox checks observed.
Nothing here claims a Visa MCP result: no request has reached Visa's MCP server yet.

**The Visa sandbox rail is implemented in part, and deployed switched off** (the simulated rail is selected in
both applications):

- **Built and tested offline, against fakes on the wire:** server-side token minting with a Key Vault signer;
  Visa's encryption-key validation; the MCP session lifecycle with an explicit `DELETE`; a tool-contract
  registry; a payment ledger written before every step, in which each writer holds exactly the version its own
  write produced; caller binding and isolation; the assurance gate, with evidence bound to its intent and
  spent once; exclusive use of a purchase instruction by either one purchase or one cancellation; a
  fail-closed assurance intake endpoint; the Cybersource sandbox authorization; outcome reporting under one
  acquisition shared by every path; read-only reconciliation that settles only on consistent evidence; one
  owned reversal, which reads the order or booking first and is refused while one may be, or is, on file, and
  for any purchase with an attempt that does not carry the claim-first protocol's stamp, which no earlier
  build wrote; fence compatibility — a record that would hold an order's or booking's key for good is never
  read as a purchase, deleted or left to expire, and a release proof is relied on only when its fence reads
  back as it says; a payment on the Visa rail that proceeds only when the store answers that its order or
  booking key is empty, and is otherwise refused before anything is redeemed, recorded, read from the vault
  or sent; an offline fence producer, reachable from nowhere in the application, that refuses a durable
  store, decides only on authority it still holds, records a purchase as the payment's only when every
  binding ties it to that payment record and attempt, and gives no claim back; a finalization claim, taken
  over or not, given back only on its own fence's exact proof, read back from the store, of a kind this build
  accepts — and it accepts none; every payment attempt those paths compare named exactly, never rounded or
  truncated into another; an offline fence replacement, reachable from nowhere in the application and refusing
  a durable store, that puts a later attempt's exact purchase in the place of an earlier attempt's fence once
  that attempt was given back on it and reversed — conditional on the fence's version, never expiring, and
  carrying the fence's provenance; an
  owned, manual recovery that writes the order or booking an authorized payment paid for; manual delivery of
  an owed outcome report that provably never left, with a read-only, owner-scoped report status — a bounded
  list of attempts, and counts over every attempt; and, in the web UI, a pause over any payment the server
  reports held or unresolved with nothing written for it, manual controls for recovery, owed reports and a
  status re-read, and a fail-closed instruction-cancellation control that names its approval by a one-way
  reference, never by the hold's id. The UI is checked by Node + happy-dom DOM integration tests against a
  scripted server, not in a browser. The guarantees in [What we built](#what-we-built) are what those tests
  check, including the reviewer's own reproductions. None is observed live, and the
  [limits](#limits-of-what-the-tests-show) are part of the statement.
- **Unfinished engineering**, ours to finish and not something Visa owes. Each item names the contract it
  waits on — none of which may be invented — and the work that does not wait:

  | Item | Waits on | Built without it | Still open without it |
  |---|---|---|---|
  | Reading an issued credential | An observed `get-transaction-credentials` answer: its credential fields and their encryption | The request, its ledger step, the instruction's exclusive use, a fail-closed parse (`CREDENTIAL_FORMAT_PINNED` is off, so preflight refuses) and the processor leg that uses the credential | — |
  | Verifying the passkey ceremony's result | An observed ceremony result, and the ICC/VPP settings it is checked against | The authenticated intake, binding evidence to its intent, hold and owner, and spending it once; the intake refuses every result | — |
  | Running Visa's ceremony in the browser | Visa's browser integration for the ceremony (the ICC/VPP experience) | The fail-closed cancellation control, which sends nothing without a ceremony result, and names its approval by `hold_reference` — a one-way reference to the caller's own pending hold, given only to its owner in its conversation | — |
  | Reporting a reversal to Visa | What `confirmations` expects for a reversal (unobserved) | The reversal itself; the debt is recorded (`reversalReport`) and shown apart from outcome reports | — |
  | Pinning the tool schemas | Discovery, which needs the assigned MLE Key-ID (provider-controlled) | The contract registry and pin check; owed reports are refused until `confirmations` is pinned | — |
  | Changing an instruction | The update tool's schema and its assurance semantics | Nothing | Its own owner-scoped route; the page can already name its hold (`hold_reference`) |

  Independent of anything Visa supplies, and also open: the build is deployed (`439de45`, 2026-10-24, simulated rail;
  see the runbook), but observing the new controls — and the restore, *New conversation* and trust-test guard,
  which applies on the simulated rail too — in a real browser, a durable-store restart test against
  Cosmos DB, and a proof-producing way to release an authorization after an ambiguous order write — the same
  fence would let a purchase from before finalization claims existed be released, which this build refuses.
  Its conservative half, its compatibility half, an offline producer, the return of a claim — taken over
  or not — on its fence's exact proof, and the offline replacement of a fence by a later attempt's exact
  purchase are built; nothing in the application calls the producer or the replacement, both run only against
  the in-memory store, and with `RELEASE_PROOFS` empty no claim is given back on its proofs. Still open
  before it can be switched on: a reviewed way for the application to reach them, acceptance against Cosmos
  DB, and every build that touches the store recognising fences and refusing to pay on a key it cannot read: see
  [Releasing an authorization after an ambiguous write](#releasing-an-authorization-after-an-ambiguous-write).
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
carry, or a registration that has not been confirmed. *Historical, as of this 02:21Z check:* no key had been
generated, and the plan was to generate one only if registration turned out to be outstanding. That is
superseded. Our signing key was prepared in Key Vault later the same day (`visa-caldova-mcp-signer`, 05:56–05:57Z;
fingerprint under [Live checks](#live-checks-23-october-2026-utc)), and its public key is the one offered for
registration for the real Key-ID. No replacement key is needed.

## What is needed from Visa

The final list for the 29 October meeting has four follow-ups. This does not claim that any of them is
missing at Visa. One step comes first and is ours, not a request: recovering the assigned MLE Key-ID and the
project references from the team's existing setup, where earlier REST API work was reported. That recovery
was assigned separately, and its owner has stopped with the result *not recovered*, pending authoritative
access to the intended account and project or an assigned MLE reference. That result does not show that no
project or Key-ID exists, and the Key-ID's project and signer binding stays unverified. The registration
request must carry that real Key-ID and our public key; neither is invented here, and Visa is
not asked to repeat its provisioning checklist or to send secrets by email.

1. **Sandbox signer registration:** once we supply our prepared public key (fingerprint below) and the
   matching Key-ID, Visa completes the sandbox registration and confirms when it is effective. We keep the
   private key.
2. **Appendices B and C:** the appendices Visa's reply refers to, and in particular the exact minimum
   encrypted-token claims for discovery without VIC or VTS credentials; the public sample we inspected still
   requires those fields.
3. **The reported enrollment error:** an update on the correct sandbox test instrument or
   application-registration configuration for the enrollment error a teammate reported on 7 October ("Card
   can currently not be used with issuer for tokenization"), because the demo needs a genuine passkey or OTP
   flow. It is a historical report, not a failure reproduced in these applications.
4. **VIC-to-Smartpay compatibility:** Visa's VIC engineering and acceptance sandbox teams confirm the
   supported mapping of VIC-issued network tokens and cryptograms into Cybersource, and any specific
   remaining enablement for the existing Smartpay test account, under the existing processor support case.
   The completed Smartpay configuration change is not repeated.

The recovered Key-ID with requests 1 and 2 unlocks authenticated discovery; 3 and 4 are needed before a
genuine ceremony and an end-to-end processor result can be claimed. The list is `VISA-REQUIREMENTS.md`,
finalized on 24 October for the 29 October meeting and kept outside this repository. **The user sends it,
by email**; Codex prepared it, and nothing has been sent from this repository. No new support case is opened
and no second request is drafted. The public key to register is the vault key below. That key is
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
  to exactly one attempt. Every write is conditional on the version its writer holds, and afterwards the
  writer holds the version the store returned for that write — never one read back later, which can be
  another actor's. A write that fails publishes nothing: changes are made to a copy and adopted only once
  stored, so a later write cannot carry an unsent step.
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
  authorization, and an unknown payment is left unknown. A held payment whose record carries no stored order
  (one from before these records existed) is still described as held, never as an approval to replace; its
  order needs follow-up. Nothing runs the recovery on a timer, and nothing reverses an authorization
  automatically: the owned reversal below is a separate, deliberate provider operation whose own outcome can be
  unresolved.
- **Writing the paid order and releasing its authorization are decided on the payment's record.** Every
  writer of the order — the checkout or booking itself, and the recovery — first claims finalization on the
  payment's own record, by a write conditional on the version it read and bound to the attempt that paid; the
  claim is refused once any reversal step exists. Each attempt carries a stamp saying it was made under this
  protocol (`writerFence`: the protocol, the attempt and its claim id), written by the same conditional write
  that creates the attempt, before anything is sent; nothing else writes it. The reversal refuses while a
  claim for the current attempt is held, uncertain or recorded — or in a state it does not know — and writes
  its own step conditionally, so whichever lands first decides and the other changes nothing. Where no claim
  for the current attempt says anything, the reversal reads the order or booking itself first: one on file,
  legacy or not, keeps the money held (`order_recorded`), and one that cannot be read keeps it held too
  (`business_record_unverified`). One read as absent is released only if every attempt of the purchase, from
  the first, carries its own stamp: a purchase with an attempt made before the protocol is refused
  (`legacy_writer_unfenced`), before the processor's credentials are read and before anything is written or
  sent, because that build's writer takes no claim and may still land the order after the read. A claim is
  given back only by its holder, and only with a proof of a kind this build accepts, borne out by the fence it
  names, read back at that moment; none is accepted, so an `absent` is recorded as `uncertain`
  (`release_unproven`), and the reversal checks a release's proof again, against its fence, rather than
  trusting the record (`release_unproven`). A read that finds no order
  after inserts that raised is not that proof — one of those writes may still be applied — so it leaves the
  claim `uncertain`, the reversal refused and the money held, for the ordinary insert and the recovery alike.
  A writer that took over another's claim never gives it back on what it found: only on such a proof, whose
  fence stops the writer it took over as well. A late "order recorded" is bound to the
  attempt its claim was for, and is never written onto another attempt.
- **A fence is never a purchase, and nothing frees its key; nothing creates one yet.** A fence
  (`payments/fence.py`) is a typed record, `recordType: purchase-fence/1`, at an order's or booking's own key.
  It names the container, the purchase, the owner, the payment attempt and the finalization claim's token, and
  carries `ttl` -1, which Cosmos DB never expires whatever the container's default
  ([time to live](https://learn.microsoft.com/azure/cosmos-db/time-to-live#examples)). Every reader of orders
  and bookings leaves it out: the order and booking lookups, Shopping's history, the turn outcome and a
  reloaded page, the cart and trip edit guards, and the resume and recovery paths — and with them the sale
  events the KPIs count. A writer whose insert meets one — a late writer of the fenced attempt, or a later
  attempt — reports `order_fenced` or `booking_fenced`: nothing written and none can be, never "already
  ordered" and never a receipt; a writer that holds a finalization claim leaves it `uncertain`, with the
  money held. On a rail that
  keeps payment records, a payment whose key holds a fence is refused before anything is redeemed or sent
  (`order_place_fenced`, `booking_place_fenced`), and so is one whose key holds anything else or cannot be
  read (below). The recovery refuses a fenced key without claiming anything. Nothing deletes a fence or a record carrying
  fence lineage: not the consent guardrail's voids in either application, nor Shopping's cleanup of an order a
  reversal overtook. Each of those deletes is now conditional on the version read (`If-Match`), so a fence
  that took a row's place after the read is not removed on that older read. The reversal refuses on a fence
  its own verified release does not name (`business_record_fenced`). A release proof is relied on — by the
  release and again by the reversal — only when the fence it names reads back now with the same container,
  key, owner, attempt, claim token and version, and never expiring: its kind alone is not enough. Only the
  offline producer below creates a fence; nothing replaces one, and no proof is accepted (`RELEASE_PROOFS` is
  empty).
- **An offline fence producer, reachable from nowhere in the application.** `payments/fence_producer.py` runs
  steps 1 to 3 of the design below. `start` takes the attempt's finalization claim — fresh, or by taking over
  exactly the writer's claim its caller names by token, conditional on the version read, and never another
  producer call's — and records the stage it is about to reach (`creating`) in that same write. It then sends
  one insert-if-absent create of the fence (`ttl` -1), reads the key once, and records what it found, under
  its own claim by a conditional write. Its own fence, read back with its full provenance at a version, is
  `proven`, and the proof derived from that row is kept. A row at the key is this payment's own order or
  booking only when it is a genuine one — confirmed, at exactly that key and owner, naming its reference, the
  cart or trip it was bought for and the approval — and every binding ties it to this payment record and
  attempt. Each binding is read from the row and from the payment record, the authority, and must be present
  on both sides and equal: the approval (the row's `confirmationId`; the record's kept `confirmationId`, else its
  `holdId`); the reference, and the cart or trip (the row's; those the record kept for this attempt, which every
  checkout and booking keeps before anything is sent); the rail (the row's `payment.provider`, with
  `payment.simulated` false; the record's `provider`); the payment record (the row's `payment.references.ledger`; the
  record's `id`); the attempt (the row's `payment.references.attempt`; the attempt the claim is for); and the
  payment's state (the row's `payment.status`, which must be `authorized`, as every writer here writes it on an
  order or booking; the record's own state is required to be authorized before every stage). An absent value
  binds nothing, on either side: it is never a wildcard. No earlier form is accepted — a row whose writer named
  no payment record or attempt, a record that kept no reference or cart or trip, and a row whose payment says
  only that it was not simulated all fail to prove this attempt's purchase. Nor is a row's description of its
  payment reconciled from the record: no writer here describes an order's payment as anything but
  authorized, so a row that does is not provably one of theirs. Only a bound row is recorded as written: the
  reversal is then refused for good and the money stays held. A genuine purchase that is not bound — it names
  something else, or does not name enough — is `purchase_conflict`, with the bindings it lacked or contradicted kept
  on the claim for follow-up. A row that is not a genuine purchase at all is `occupant_unrecognized`, which names
  no purchase and makes no receipt. These, a fence with other provenance or a malformed one, and a fence that
  vanished after it was created, all end the attempt's fencing with the money held. A lost reply, a key that
  cannot be read, a write that does not answer, or nothing at the key leaves the call `uncertain`: it returns
  its token, and whatever claim and stage were stored stay for `resume`.
  `resume` continues only under the same token, claim, attempt and key, and re-sends the same
  insert-if-absent create, which cannot make a second fence. After every await — the create, the key's read —
  the producer reads the payment record again, and goes on only while that record is still one it may act on
  and the claim is still its own: the same token, still inserting, for the same attempt and key, at the stage
  the call began from. A stage is then written conditional on the version read. So a claim taken over while
  the key was read records nothing and vouches for nothing: a proven fence checked again is reported proven
  only after that read, and an unknown outcome hands back its token only while the claim is still the
  producer's. That read needs no write: a claim's token is never reused, so the same token still inserting
  means the claim was the producer's throughout. A stage another continuation already moved on is never
  written over.
  It never sends anything to Visa or the processor, gives no claim back and reverses nothing; it refuses a
  store that says it is durable — Cosmos DB — and any rail but the Visa rail; no route, planner, tool,
  provider flow or scheduler imports it, and no setting turns it on. Its proof is one the release verifier
  accepts, and the claim it holds — taken over, the ordinary case, or fresh — is given back on it only as the
  next item describes, which in this build is never: `RELEASE_PROOFS` is empty.
- **A claim is given back only on its own fence's exact proof** — step 4 of the procedure below, built and
  gated (`c9dd53b`). Ending a claim `absent` with a `proof` gives it back only while the caller still holds it — by
  its token, inserting, for the record's current attempt — with the record still authorized and no reversal
  under way, and only on a proof of a kind `RELEASE_PROOFS` accepts, borne out by the fence read at the key
  then: this container, key and owner, this attempt and this claim's token, at the proof's version, never
  expiring. A claim that took over another is given back on that proof as a fresh one is, because the fence
  stops the writer it took over as it stops any other: every writer of the key inserts if absent. The release
  is written conditional on the version read before the fence was read, so a takeover, or a record moving
  on, during that read gives nothing back, and the record is decided again. It keeps everything the claim
  held — the takeover's record, the producer's stage — and stores the proof. A fence that cannot be read
  decides nothing: the claim is left as it was, and `unchanged` is returned. Anything else — no proof, the gate
  closed, a proof naming anything else, a fence gone, rewritten, able to expire, someone else's or malformed, a
  record no longer authorized, a reversal under way, a claim made for another attempt or naming none — ends
  the claim `uncertain`, saying why, and nothing gives such a claim back. A write whose reply is lost is
  answered `unrecorded`, never as released; called again with the same token and proof, it finds the release
  that landed, writing nothing more — a readback of that earlier local release, needing the same proof field
  for field, not a fresh proof: the fence is not read again and no money moves — or makes it. A claim given
  back is a local record, not money: the authorization stays authorized and held, the fence stays as it was,
  and nothing is read from the vault or sent; the reversal is not invoked. No route, planner, tool, writer or scheduler supplies a proof, and
  `RELEASE_PROOFS` is empty, so nothing is given back in this build.
- **Every attempt is named exactly** (`0320d93`, the 11:21 UTC review). Wherever the release, the reversal, a
  claim or the producer compares one payment attempt with another — the attempt a caller names, the payment
  record's current attempt, a claim's, a release proof's, a fence's, and each attempt's writer stamp — it is
  read by one rule, `fence.attempt_number`: an int (never a bool), a float whose value is whole and finite
  (1.0 names 1, as a JSON number may come back), or the int's canonical decimal text ("1", as the payment
  references write it). Nothing else names an attempt — 1.5, NaN and infinity, "1.5", "01", " 1", "+1",
  another script's digits, zero, negatives, a missing field, `None` and every other type — and nothing is
  rounded, truncated or read leniently: two values name the same attempt only when they are the same number,
  and the rule never raises. A caller naming no attempt is refused before anything is written
  (`attempt_invalid`). A payment record or a held claim naming none is refused as well
  (`record_attempt_invalid`, `claim_attempt_invalid`) — a missing record attempt is no longer taken as 1 —
  except that a claim being given back on a proof ends `uncertain`, saying so. The reversal refuses either
  before the processor's credentials are read; a writer stamp naming no attempt vouches for none, so a record
  without a claim whose attempt names none is refused as unfenced; and the producer refuses, or stops as on a
  claim no longer its own. A fence document is built only for an attempt so named.
- **A payment proceeds only on an order or booking key known to be empty.** On the Visa rail, the one rail
  that keeps payment records, the confirm step reads the purchase's key once: before the rail reads any
  credential, before the approval is redeemed, before anything is recorded on the cart or itinerary or in a
  payment record, and before anything is sent. It goes on only when the store answers that nothing is there.
  A fence is refused as before (`order_place_fenced`, `booking_place_fenced`); any other record — an order or
  booking, or a record that is neither — is `order_place_occupied` or `booking_place_occupied`; a read that
  fails, or answers with something that is not a record, is `order_place_unverified` or
  `booking_place_unverified`. Nothing reads the key again or retries. Each refusal says only that this
  approval was not used and nothing was sent for it, and none says that nothing is charged or that no order or
  booking exists: an earlier payment for the same cart or trip, held or of unknown outcome, stays exactly as
  its record says, the outcome still reads unresolved, and once the key can be read that payment's own refusal
  is reported, as before. The fenced refusal no longer says that an earlier payment was released or that
  nothing was charged: the check now comes before the rail's checks of earlier payments, and a fence does not
  imply a release. The step counts as refused before the redeem. A fence that lands after the check is still
  met by the insert, after the payment, which refuses it and leaves the money held — the backstop. The
  simulated rail takes no money and keeps no payment record; it has no check before paying, as before.
  REJECTED: reading the key again before refusing, an automatic retry the review ruled out — the shopper
  confirms again once the order or booking status can be checked; treating an order at the key as "already ordered" and repairing the cart from it, which
  would trust a record this check does not validate — the status check reads the order and answers that;
  reading the payment record to word the refusal, a second read on a store that has just failed.
- **An order on file is described with its payment as the payment's record says it stands now.** A receipt
  returned for an existing order or booking — by the recovery route, by a repeated confirmation, by a reloaded
  page or by a turn that reads it back — reads the payment's own record on a rail that keeps one. An order
  whose authorization was reversed, or whose payment is unresolved or cannot be read, is not reported as a
  committed, paid order (`payment_reversed`, `payment_unresolved`); neither record is rewritten to agree with
  the other.
- **A spent approval whose payment record cannot be found stays unresolved.** On a rail that keeps payment
  records, the cart (or itinerary) records, before the approval is redeemed, that it is redeemed for a
  payment; if that cannot be written, nothing is redeemed or sent. A repeated confirmation whose payment
  record then reads as absent, or cannot be read, is answered `payment_previous_attempt_unresolved` — funds may
  be held, nothing new was sent — and never "request checkout again": absence is not proof that nothing was
  sent. An approval with no such record, which simply lapsed, is still refused as expired.
- **A refused repeat keeps the earlier attempt's money in view.** A repeated purchase sends nothing new, and
  its answer carries the earlier attempt's own status, exposure and references — unknown with what it may
  hold, or authorized and held — so the customer is never told "nothing is held, start a new checkout" while
  an earlier attempt may hold money.
- **Reconciliation, read-only, settled only on consistent lifecycle evidence.** An unknown authorization is
  settled as `authorized` only when all of these hold:
  1. a transaction ID the attempt already received, if it is a valid ID, is retrieved, and the record returned
     names that same ID;
  2. the search by the attempt's exact reference answered;
  3. **exactly one** transaction matches the attempt in every respect: this attempt's exact reference and our
     merchant ID; an `ics_auth` application whose result fields all agree it succeeded (`rCode` 1, reason code
     100, reply flag `SOK`, each where present, at least one code present, and no record-level code saying
     otherwise); no status the record states — its own `status`, its `applicationInformation.status`, or any
     application's `status` — reporting a reversal, void, refund, credit, capture or settlement, and none
     reporting a failure or review outside the authorization's own result; no application that reverses,
     voids, credits or bills; the purchase's total and currency; no partial authorized amount — and it is the
     known transaction when there is one;
  4. every record of that transaction agrees: the retrieved record and the search's own copies alike. One that
     says otherwise — authorized in one, reversed in another — is a contradiction, kept as such
     (`conflicting_records`);
  5. no other record carries the attempt's reference or names the matching authorization. A related reversal,
     void, refund or capture leaves it unresolved (`related_lifecycle_record`); any other related record is
     ambiguity (`ambiguous_related_records`);
  6. the authorization's own Transaction Details record — read by ID when only the search found it — names
     the same ID, still matches every criterion, and links to no related transaction
     (`_links.relatedTransactions`).

  Anything else leaves the purchase unresolved, with the reason and each rejected record's mismatches noted.
  An empty search settles nothing, because indexes lag. An unknown credential issuance, where no
  authorization was ever sent, is never settled from processor records. Not verified against the sandbox:
  how soon Transaction Search and the Details links reflect a later reversal or capture.
- **One owned reversal.** It is sent at most once per authorization, unless an earlier try is proved never to
  have been sent, and it is refused while the order it paid for may be written, or may still be written by a
  writer this record cannot exclude (see above). It moves the
  purchase to `reversed` only on the processor's answer that it is reversed. Reporting that reversal to Visa is
  unfinished engineering; it is recorded as owed.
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
  report is sent only under one acquisition shared by every path — inline after the authorization, and by hand
  for the current attempt or an earlier one — taken by a write conditional on the exact version its actor
  holds, with the step recorded on the version that write produced before anything is sent; an actor
  overtaken by another write sends nothing. A report that provably never left — `pending`, `not_reported`, or
  taken by an actor that never recorded a step — can be delivered by hand, once, through
  `POST /api/payments/report` (authenticated, for the caller's own purchase). A step whose write failed is
  never published by a later write, and one that landed with its answer lost is closed, by the actor's own
  client reference, as never sent. A report whose delivery is uncertain (`report_unknown`,
  `report_tool_error`, or a step that may have left) is never sent again. Nothing schedules it, and it sends
  nothing until the `confirmations` schema has been observed and pinned. A retry of the purchase — after a
  decline, say — keeps the earlier attempt's report, owed or uncertain, addressable by attempt
  (`earlierReports`), so it is neither dropped nor confused with the new attempt's; delivery is refused while
  an attempt is in flight on the record. A report for an
  authorization known only from reconciliation carries what the attempt can name itself; the processor's own
  codes, never received, are left out rather than invented. Whether Visa accepts such a report is unverified.
- **Report status, for the purchase's owner.** Every payment record a page reads — a restored payment with no
  order or booking, and every receipt on a rail that keeps payment records — now carries, besides its
  money, the purchase's `reference` and the status of each attempt's report: `pending` (owed, provably
  never sent, deliverable by hand now), `in_progress` (taken by a delivery that has not recorded its answer,
  for up to two minutes), `uncertain` (may have reached Visa: never sent again), `blocked` (owed, but not
  deliverable by hand now, with the reason), `reported` or `none`, current and earlier attempts named apart.
  The list of attempts is bounded at ten: the current attempt always, then attempts not yet settled (oldest
  first), then settled ones (newest first). The counts are not bounded — `reports_owed`,
  `reports_in_progress`, `reports_uncertain`, `reports_blocked`, `reports_total`, and `reports_omitted` for
  the attempts the list leaves out — so an attempt that is not listed is counted, never shown as settled,
  and a report that may have reached Visa stays visible beside a different one that can be sent. The summary
  word `report` is the most actionable status of all of them, so `pending` leads it whenever any report can
  be sent; the counts say what else stands.
  It is the decision `deliver_owed_report` makes (`undeliverable`), read earlier, and the delivery makes it
  again on the exact version it writes, so the status only invites. It never carries a report's inputs, an
  authorization code, a step, an acquisition or the record. A reversal Visa is owed a report of is named
  separately (`reversal_report: not_implemented`) and never counted as an outcome report.
- **Manual follow-up in the web UI, on a rail that keeps payment records.** When a turn's refusal or the
  server's own record shows a payment held with no order recorded, or not settled, the page shows what is
  known — held, or *funds may be held* — beside the existing unresolved-outcome lock, never instead of it, and
  **pauses**: the composer, sending, *New conversation* (which deletes nothing and keeps the conversation),
  adding to the cart or booking, the approval, suggestions and the trust test are all refused, whether or
  not this browser holds any record of an approval. A completed order or booking whose payment is held as it
  should be is never paused. What the page knows is ordered by when it learned it: a later read with no
  payment record settles nothing; a record of the same purchase read after a turn supersedes that turn's
  refusal — a decline lifts the pause — while a record about another cart or itinerary, or a read answering
  after a newer one, settles nothing and replaces nothing on screen. That order spans every kind of
  evidence about the purchase's payment: a read asked for before the newest one that carried a payment record
  or a receipt for the same purchase is not taken at all — its receipt included, even when the newer read
  carried the payment record and no receipt — and a receipt learned before a newer record of the same purchase
  no longer decides the pause or the report, and shows its money as that record says. A newer receipt or a
  decline is still taken. Until the conversation's saved state has
  actually been read back — including after the page stops waiting for it — *New conversation* and the trust
  test wait, so a slow read cannot be outrun by starting over. That wait applies on every rail, the
  simulated one included. The page offers explicit, one-request controls for the existing routes, each naming exactly
  that purchase: recording the order from the payment record (`POST /api/payments/recover`), sending an owed
  outcome report (`POST /api/payments/report`) — after a held payment, an ordinary paid receipt or a decline,
  when the record says one is owed — and reading the record again, which sends nothing. Beside it, the page
  says what else stands, from the counts: reports that may already have reached Visa, being delivered, or
  owed but not deliverable now. A report answer is
  read by what it says happened: no reason with `report_unknown` or `report_tool_error`, and a lost or
  unreadable answer, are told as *may have reached Visa*, never as unsent, and the report is offered again
  only if a record read after that answer says it never left. No control confirms, approves or pays. The
  instruction-cancellation control hands Visa's ceremony result to `POST /api/payments/assurance` (intent
  `cancel`) only once a ceremony has produced one: this build has no ceremony, so it sends nothing and says
  why. It names the approval by `hold_reference`, which the approval card now carries — on the turn that
  asked and on a reload — for the hold's owner in its own conversation only: a one-way SHA-256 reference to
  the hold, not its id. The intake looks for a reference only among the caller's own twenty newest holds in
  that conversation and accepts it — or a raw id — only for the hold that can still be approved: the newest
  record for its cart or itinerary decides, so a replaced quote, or one whose approval was withdrawn,
  declined or already used, names nothing, even where the sweep that retires replaced holds failed. It then checks the
  hold exactly as it checks an id; a reference authorizes nothing alone. These controls are checked by Node + happy-dom DOM integration tests against a scripted server, not in
  a browser and not in a deployment.
- **A closed approval stays closed, on every rail.** Whether an approval is waiting for a cart or an
  itinerary is decided by the newest record for it, by every reader: the approval card on a reload, the
  assurance intake, the live agent's routing and the transaction specialist's context, the offline planner's
  answer to a bare "yes", and the confirm step itself, which refuses any other hold
  (`confirmation_superseded`). A later quote replaces an earlier one; a withdrawal, a decline or a
  redemption newer than a quote closes it. The decision is kept. Withdrawing an approval in Shopping, and
  declining one in Travel's offline planner, writes a closing record first; Shopping then deletes the hold,
  and Travel marks its open holds declined. Either is said to have happened only once it is recorded:
  Shopping's withdrawal fails if its record cannot be written, and Travel's decline counts as recorded once
  the closing record or the newest hold's own declined mark is confirmed written — either closes the trip's
  approval — and otherwise says the decline may not have been recorded, not "Nothing booked", as it does when
  the trip's holds cannot even be read. Redeeming an
  approval writes a closing record as the first step of the protected payment-and-order unit, in both
  applications, whether the order or booking is then written or the payment does not complete, and a turn
  cancelled while it is written still completes that unit. The re-quote sweep deletes only open holds. So
  when the sweep could not delete an earlier quote, removing the quote that replaced it — by withdrawing it
  or by using it — no longer brings the earlier one back. If a redemption's closing record could not be
  written, an ordered cart or a booked trip still offers no approval to the reload (which shows the receipt),
  routing, the specialist's context, the offline planner or a withdrawal; the assurance intake would still
  resolve the earlier quote, and the confirm step refuses it, as it refuses any other approval presented for
  a purchase already made: as already ordered or already booked, naming it, before anything is spent. Travel
  now checks this before reading the hold, as Shopping already did for an ordered cart. A Shopping withdrawal
  that names an approval acts only on this conversation's open one — the newest record for its cart,
  unexpired; any other name withdraws nothing and says so. A withdrawal that finds the hold already gone says
  it may have just been used, rather than "Nothing was ordered". Travel's live agent still has no tool to
  decline: after "no" there, the hold stays open until it expires, as it did before. Checked offline,
  through the real routes, in both applications.
- **Engineering policy, not a Visa requirement:** we may also pin Visa's token-encryption certificate (its
  fingerprint or issuing CA, which the toolkit supports as an option) and alert when it rotates. That is our
  own hardening choice (`AC_VISA_JWKS_CERT_SHA256`, unset). Visa has not stated it as a prerequisite, and not
  pinning says nothing about our enablement.

**Not finished.** The unfinished engineering listed at the top is shown on the trust panel as `engineering`
items, each with its state: credential reader, ceremony verifier, reversal reporting and tool schemas
(`missing here`), and owed report delivery (`unverified`: built and tested offline, never sent to Visa).
Visa-owned items this build cannot observe — signer registration, the ICC/VPP settings for consumer
authentication, VIC to Smartpay — read `unverified`, never `missing`: our unwritten verifier is not evidence
that Visa's settings are absent. Card enrollment (`enroll-card`) and changing an instruction are not built:
each waits on its tool's schema, which discovery has not returned. Cancelling an instruction is implemented in the provider and has a
fail-closed control in the UI, which sends nothing until a Visa ceremony can produce a result: no instruction
can exist before the ceremony does. A paid order or booking is never voided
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

Each was corrected, with offline regression tests in both applications and the reviewer's own reproductions
rerun. An independent code review of these fixes found one more defect: a retry after a decline dropped the
decline's still-owed report from everything that tracks or delivers reports. Earlier attempts' reports are now
carried by attempt, with a regression test that fails without the fix. The 19:08 UTC review then reproduced
residuals in the reporting, recovery and reconciliation corrections; they are listed next.

**Correction (2026-10-23, 20:10 UTC).** The version reviewed at 19:08 UTC said each of those defects was fixed.
The reviewer reproduced five residuals offline:

- An outcome report could be sent twice. A writer that read the record back after its own write could adopt
  another actor's newer version as its own, so the inline report and a manual delivery could each send it.
  With a retry in between, a delivery for the first attempt could adopt the second attempt's record and send
  the first attempt's decline, which then stayed owed and could be sent again.
- A recovery could write the order (or booking) as authorized and held after the reversal of its authorization
  had completed; a reversal being sent, unknown or completed did not stop it.
- A held payment from before the stored recovery records was answered with an invitation to request checkout
  (or booking) again; and a failure reading the record at the very start of a purchase escaped before a repeat
  could be answered.
- Reconciliation settled `authorized` when the search's copy of the same transaction said it was reversed,
  when the Details record's status said declined, or when `rCode` 0 or reply flag `DDECLINE` came with reason
  code 100.
- A step write that failed still changed the record in memory, and a later report write stored that unsent
  step as dispatching. Manual delivery was then barred for good, although no report had been sent.

Each is corrected in the code as described above. An independent code review of the corrections then found two
more defects, each corrected with a regression test in both applications that fails without the fix:

- A recovery that took over the claim of a writer still inserting could give the claim back after finding no
  order, so a reversal could go ahead and the first writer's order land after it.
- A report given back late was written onto a new attempt already under way, whose own next write then failed,
  leaving that purchase's record in flight for good while the shopper was told nothing had been sent.

The reviewer's tests from the 19:08 UTC review, reproductions included, pass against the corrected tree in both
applications, and regression tests for each case are in both applications' own suites. The 20:56 UTC review
then reproduced three more defects and did not accept the late-write window as a documented caveat; they are
listed next.

**Correction (2026-10-23, 22:00 UTC).** The version reviewed at 20:56 UTC described order finalization and the
release of its authorization as mutually exclusive, and every status as checked. The reviewer reproduced, in
both applications:

- An order (or booking) written before finalization claims existed carries no claim, so the reversal released
  its authorization; the recovery then returned that order as committed with a stale "authorized" receipt.
- A repeated confirmation whose payment record read back as absent was told to request checkout (or booking)
  again, although the spent approval may have paid.
- Reconciliation settled `authorized` when the authorization application's own status said `REVERSED` or
  `CAPTURED` beside success codes.

It also did not accept the disclosed window — an insert that raised, a read that found no order, and the claim
given back — as durable recovery. All four are corrected as described above: the reversal reads the order or
booking first; every existing receipt reads the payment's own record; the cart (or itinerary) records a
real-rail redemption before it happens, so an absent payment record stays unresolved; every status location
is checked; and an insert that raised never gives its claim back. The reviewer's 20:56 UTC test files pass
against the corrected tree, with one exception kept as reported: their earlier case
`test_reversal_completed_during_recovery_does_not_create_paid_order` (and its booking twin) asserts, as its
setup, that a reversal succeeds after every in-turn insert raised and a read found nothing. That release is
exactly what the 20:56 UTC review ruled out, so the reversal is now refused (`order_being_recorded`) and that
fixture fails at its own setup assertion, before its recovery returns — that run shows nothing about the order
afterwards. Separate passing tests show the rest: the authorization stays held after such a write, and a later
recovery writes the order once, without paying again. What the tests do not show is listed under
[Limits of what the tests show](#limits-of-what-the-tests-show).

**Correction (2026-10-24, 00:18 UTC).** The version reviewed at 22:34 UTC called the manual follow-up UI built, and
said none of the remaining engineering could be built from the material supplied. The reviewer reproduced, in
both applications, with Node + happy-dom DOM tests against a scripted server:

- A payment the server reported held with no order (or booking) recorded, or unresolved, did not pause the
  page when the browser held no record of an approval: the composer and *New conversation* stayed enabled,
  and *New conversation* deleted the conversation and started another.
- The report route's own answer for a report that may have reached Visa — `delivered: false`,
  `report_unknown`, no reason — was shown as "Not sent … Nothing new was sent", with the report still
  offered; a lost answer was also told as "nothing new was sent".
- Nothing offered an owed report after an ordinary paid receipt or a decline: no read told the page that a
  report was owed.
- A later read with no payment record dropped a known held or unknown payment, and put the checkout (or
  booking) request back.
- A decline read after a turn's held refusal did not supersede that refusal.

All five are corrected as described above, and the remaining engineering is now listed item by item with
the contract each waits on. Our own code review then found two ways around the fixes, both corrected and
covered by checks that fail without them: *New conversation* during the restore read (or after the page
stopped waiting for it) deleted the conversation before the read could report the held payment; and a read
answering after a newer one replaced the newer receipt, lifting or imposing the pause. The reviewer's fixture files pass in both applications, with one exception kept
as they ruled it: their earlier recovery fixture, whose server keeps answering "held, no order" after the
recovery says the order was written. The page keeps the held follow-up there, because a read that still
shows no order is not proof that the uncertainty is settled.

**Correction (2026-10-24, 02:14 UTC).** The version reviewed at 00:29 UTC said a read answering after a newer
one replaced nothing on screen, promised one report-status entry for every attempt, and said the new guard
left ordinary simulated behaviour unaffected. The reviewer reproduced, in both applications:

- A newer read of the purchase's payment record — possibly held, its report already delivered, and no
  receipt, because that read did not see the order — followed by an older read's receipt, authorized with a
  report owed. The older answer arrived last and won: the page's ordering compared it only with the receipt
  and turn it was showing, not with the newer payment record, so it lifted the *funds may be held* pause and
  offered the already-delivered report again (Node + happy-dom DOM tests against a scripted server; a
  visibility boundary in the fixture, not an observed Cosmos DB event).
- With twelve attempts, the report status listed the first nine and the current one, and its summary led
  with the current `pending`, so an earlier attempt's `report_unknown` disappeared beside a report that could
  be sent.

Both are corrected as described above, and offline checks that fail without each fix cover them. Our own
code review of the corrections then found two more, both corrected and covered the same way: a status
check that outran the restore read, with nothing yet on screen, set nothing up, so the older restore read
then showed its stale cart without the receipt — in one case offering a new checkout over a cart the
check had found ordered; and the compact receipt banner still showed the older receipt's money beside the
newer record. The approval card now also names its hold for the cancellation control (`hold_reference`);
that is new plumbing, not a correction. The reviewer's adoption fixture passes in both applications except one
assertion they ruled diagnostic: an older read that finds the order on file still releases this tab's
approval record — the order exists, and the payment's pause stays, decided by the newer record. Their
ordering fixture passes in full.

**Correction (2026-10-24, 05:03 UTC).** The version reviewed at 02:26 UTC let a withdrawn re-quote bring
back the quote it replaced. The reviewer reproduced it in Shopping, offline, through the real routes: a
quote; a re-quote whose sweep of the first quote failed (stubbed to the sweep's own answer, nothing
retired); the shopper's "no", which deleted the re-quote; a reload, which restored the first quote — USD
303.75 — and its reference, although the cancellation's own answer had no approval waiting. It is a local
quote-lifecycle defect, not an observed Cosmos DB event or a payment replay. The same surviving hold was also
what the offline bare-"yes" gate and the live specialist's context would have offered next, and the confirm
step would have accepted it. Every reader now decides by the newest record for the cart or itinerary, and
the decision is kept, as described above. Travel's decline already kept the declined hold; its readers had
the same gap when the decline's marking of the earlier hold failed. The reviewer's test passes in both
applications as written, with only its path to this repository changed; with the withdrawal's closing record
disabled, it fails as before.

Our own review of that fix, before it was committed, found the same mechanism after a redemption.
Redeeming deletes the hold it redeems, so with the sweep failed, ordering or booking on the re-quote — or a
payment declined after the redeem — again left the first quote as the newest record. After an order or a
booking, the readers that do not look at the cart's or trip's status offered it: live routing and the
specialist's context; Shopping's withdrawal, which then said "Nothing was ordered"; and Travel's offline
planner, whose bare "yes" spent it — only the booking's derived id stopped a second booking — and whose
"no" said "Nothing booked". After a declined payment, a reload restored it as the approval waiting. A
redemption now writes a closing record too, and an ordered cart or booked trip offers no approval to routing,
the specialist's context, the offline planner or a withdrawal. Both were checked offline in both
applications, each with the change disabled as a control.

Codex's hourly review at 03:35 UTC, run on snapshots of this work while it was still in progress, found three
more, reproduced them offline, and found them still present in `d15125e`'s source. A Shopping withdrawal
that named an approval other than this conversation's open one — in its test, a name matching no hold —
fell back to the current cart and withdrew that approval instead. The redemption's closing record was
awaited between the redeem and the protected payment-and-order unit, so a turn cancelled while it waited
left the approval spent and nothing started; no payment was involved in that test. And Travel's offline
decline was reported honoured when its mark on the newest hold failed, after which a reload showed the
approval again and a bare "yes" booked it. All three are fixed in `f2427e5`, as described above, and that
review's own fixtures pass against it, with only their paths changed — including its fixture for the
ordered-cart withdrawal message, which `d15125e` had already corrected in source. Its next hourly review, at
04:36 UTC, verified those fixes on `f2427e5`'s source and found one narrower case: the decline's own read of the
trip's holds turned a store failure into "no holds", so "no" was again reported honoured with nothing
written. In `11ffe70` a read that fails is reported as the decline not confirmed, and that review's fixture
passes against it.

The 02:26 UTC review also corrected three statements: the handoff said the raw hold id never leaves the process,
although the live model is given it and its reply is not redacted; this page's paragraph saying no signing
key was needed yet read as current, although our signer is prepared; and this page said the reviewer
coordinates the Visa list, which the user sends. The list itself was then revised by Codex against the full
email chain, on 24 October at 03:02 UTC; [What is needed from Visa](#what-is-needed-from-visa) summarizes it
as it now stands: four follow-ups, after a Key-ID recovery that is ours.

**Correction (2026-10-24, 06:04 UTC).** The version reviewed at 05:07 UTC let the reversal release a purchase
from before order writers took claims once a read found its order or booking absent. That build's writer takes
no claim, so the payment record's conditional step cannot exclude it, and its insert can land after the read;
the review confirmed this from the source as a race, not as an observed event. The same version let a claim
given back on an `absent` asserted by hand release the money: no production writer asserts it, but nothing
checked that anything had produced it. In `a683b67` both are refused, as described above, and neither is
lifted by an empty read, by time passing, by a restart, or by a claim taken on the old attempt and given back.
The two fixtures that released on a hand-written `absent` were rewritten: one now shows that such an
`absent` releases nothing, the other moves the record to its second attempt directly. The fixture that
releases under the protocol — an attempt no writer has claimed yet — now asserts the stamp it relies on; the
other tests that reverse rely on the same stamp, as a negative control that removes it shows. This is
the conservative half of the release mechanism; the mechanism itself is designed below, and not built.

**Correction (2026-10-24, 07:18 UTC).** The review at 06:08 UTC accepted `a683b67`'s conservative guard within its
offline and rollout scope, and asked for the fence's compatibility code next, not another design. `4d0ad78`
builds it, as described above and under (a)–(c) below; the producer, replacement and `RELEASE_PROOFS` stay
disabled. The review also noted that the gate accepted a proof by its kind alone; a proof is now relied on only
when its fence reads back as it says. Two accepted tests that registered a stand-in kind were rewritten onto a
fence planted the way the producer would create it: the one showing that a release keeps and re-checks its
proof, and the fourth case of the legacy-landing test, now a test of its own because a fence also stops the old
writer's insert outright. Three test doubles in the consent-gate tests now forward the conditional delete's
keyword; no assertion changed.

**Correction (2026-10-24, 08:16 UTC).** The review at 07:13 UTC accepted `4d0ad78`'s fence compatibility within its
offline, disabled-producer scope, and asked for the producer next. `14fca8e` builds it offline, as described
above and under (d) below, with release, replacement and `RELEASE_PROOFS` still disabled. The provider's opening
description still said a claim was given back once every insert failed and a read found no row; `ed316ef`
(such a claim stays uncertain) and `a683b67` (a claim is given back only on a proof) had already stopped that,
and the description now says what the code does. The in-memory store kept an expiring row's old
deadline when the row was rewritten never to expire; it now drops it, as Cosmos DB does for an item rewritten
with `ttl` -1 ([time to live](https://learn.microsoft.com/azure/cosmos-db/time-to-live)).

**Correction (2026-10-24, 09:28 UTC).** The review at 08:20 UTC found two defects in `14fca8e`'s producer, in
both applications, and asked for the check before paying next. A continuation re-checking a proven fence
returned `proven` with its old token after a recovery had legitimately taken the claim over during the key's
read; and a row naming only the payment's approval — no reference, no cart or trip — was recorded as this
payment's order, its finalization marked recorded. `563e8a1` reads the claim again after every await and
records only a genuine, exactly matching purchase, as described above, and the check before paying now fails
closed (item (e) below). One accepted producer fixture, `_order()`, built the same bare row the review
flagged; it now builds the row the writers insert, and the tests using it assert what they asserted before.
The accepted app test that asserted the best-effort behaviour — a key that cannot be read before paying lets
the payment go ahead — now asserts the refusal, in both applications.

**Correction (2026-10-24, 10:08 UTC).** The review at 09:23 UTC verified both of those corrections and the
check before paying, and found the claim above — "records only a genuine, exactly matching purchase" — too
broad. `563e8a1` compared the row's payment record and attempt only where the row named them, so an absent
reference matched anything: a correctly keyed, confirmed row naming the payment's approval, reference and cart
or trip, whose payment said only that it was not simulated, was recorded as this payment's purchase. The
reference and the cart or trip were likewise compared only where the record kept them. `a6ce4e6` binds the row to
the payment record and attempt explicitly, as described above: every binding present on both sides and
equal, and an absent value never a wildcard. The review's five variants — a payment saying only that it was
not simulated, one naming no payment record, one naming no attempt, one naming an unrelated rail, and one
described as of unknown outcome — are all conflicts now, with the money held and nothing recorded; the review allowed either reconciling such a stale description from the record or
refusing it, and this build refuses it. The accepted test of a late insert that is this payment's own now
authorizes with the record a real checkout or booking keeps — the minimal one it used kept no reference or
cart or trip, which no longer binds — and asserts what it did before.

**Correction (2026-10-24, 11:18 UTC).** The review at 10:15 UTC accepted that binding within its offline scope
and asked for the next documented step: giving a taken-over claim back on its proof (step 4 below), which
`finish_finalization` refused for every claim that had taken over another, before checking any proof.
`c9dd53b` gives a claim back on its own fence's exact proof whether or not it took another over, as described
above. The accepted tests that asserted the old rule were rewritten: the producer's test that a claim it took
over is never given back, even on its own proof, now gives such a claim back on that proof, with the gate
opened for the test; and the test that a writer which took a claim over never gives it back now asserts that
it does not on what it found — no proof — with the gate closed or opened. One accepted verifier case changed:
a fence that cannot be read used to end the claim `uncertain`; it now leaves the claim as it was (`unchanged`,
`fence_unreadable`), so a later call can read the fence again, as the producer already leaves an unknown read
to be found again. Ended `uncertain`, a proven fence's claim could never be given back. Production's
`RELEASE_PROOFS` stays empty, so this build gives no claim back.

**Correction (2026-10-24, 12:45 UTC).** The review at 11:21 UTC found that the claim return took a fractional
attempt for the current one: `fence._whole` read an attempt with `int()`, which truncates, so a proof naming
attempt 1.5 — or a stored fence naming it, with the proof at that fence's version — was taken for attempt 1,
and `finish_finalization` gave the claim on attempt 1 back. That was with the gate opened in the review's test
only: no money moved and nothing was sent. The helper predates `c9dd53b`, which made it a release
boundary. `0320d93` replaces it with the one exact rule above, applied wherever these paths compare an attempt.
The same truncation had a second copy, `ledger._whole`, behind the reversal's writer-stamp check, where a
stamp, a record or an earlier attempt naming 2.5 or 1.5 vouched for attempt 2 or 1; it uses the same rule
now. So do the provider's and the producer's own readings of the caller's, the record's and a claim's
attempt, which truncated too, raised on text such as "1.5", and took a missing record attempt as 1. A
whole-valued float such as 1.0 still names its attempt — it is exactly that number — and a bool, as before,
never does. No accepted test's assertions changed; the writer-stamp test gained three cases. Also corrected:
`ledger.py`'s module docstring, which still said a taken-over claim is never given back, and two places in
`provider.py` that called `RELEASE_PROOFS` kinds the build "produces" rather than accepts. Production's
`RELEASE_PROOFS` stays empty.

**Correction (2026-10-24, 14:55 UTC).** The review at 12:56 UTC accepted `0320d93`'s exact attempts within its
offline, disabled-production scope, and asked for the next documented step in both applications: replacing an
older fence with a later, already-authorized attempt's exact purchase, offline only. `c952c41` builds it
(`payments/fence_replacement.py`), as described under (c) below, and `439de45` corrects two defects the
reviewer found at 14:02 UTC in the frozen work before it was committed, in both applications: before recording a
landed replacement the call read the claim again but not the record's key or the purchase's binding, so a record
changed during the readback — another key, reference, rail or kept value — was still recorded as replaced; and
the caller's own purchase object was used after it was checked, so a caller changing it during the key's read had
the changed row written and recorded. The purchase is now copied before anything is awaited, and the record's key
and the purchase's binding are checked again, on the record as it is now, before anything is recorded. Nothing in either application imports or
calls it, it refuses a durable store, and it never reads `RELEASE_PROOFS`, which stays empty. One accepted test
changed, in both applications: the reachability test now also requires the replacement to be offline only and
reached by nothing; lets it, and only it besides the producer itself, import the producer, whose rule for "this
payment's purchase" it shares; and expects fence lineage to be written by it alone, where it expected none.
Also qualified, in the handoff and the private evidence of the fourteenth round: a caller's or a record's attempt
that names none is refused with nothing written, and so is a held claim's, except that `finish_finalization`
asked to give such a claim back on a proof ends it `uncertain`, as the exact-attempt item above states.

## Releasing an authorization after an ambiguous write

**The compatibility half, an offline producer, the proof-gated return of a claim and an offline replacement of a
fence are built; none releases anything.** What this build does is conservative, and it is not the mechanism: it
recognises a fence and protects its key; the producer can make one only when a test calls it, against the
in-memory store; a claim, taken over or not, is given back only on its own fence's exact proof; the replacement
can put a later attempt's purchase in a released fence's place only when a test calls it; and with
`RELEASE_PROOFS` empty no proof is accepted, so no claim is given back.

- **What is built.** The reversal is refused for any purchase with an attempt made before the claim-first
  protocol, and every attempt this build makes carries the proof that it is not one: the stamp written by the
  attempt's own creating write. A read, a claim, a release, a reconciliation, a restart and the passing of
  time write no stamp, so none of them can make a purchase from before the protocol releasable. A claim is
  given back only with a proof of a kind this build accepts, kept with the release and checked again by the
  reversal (`RELEASE_PROOFS`); none is accepted. Since `ed316ef` the production writers do not assert
  `absent` — an ambiguous insert leaves the claim `uncertain` — so neither change moves money in this build's
  own flows; they close paths that only a hand-written assertion or an older record could reach. Two builds
  before it, `1a25adc` and `9dfa484`, did give a claim back on a read that found nothing; a release either
  wrote carries no proof, and is refused. Since `4d0ad78` the rest of each application is ready for a fence —
  (a) to (c) below, as built — and a proof is verified against its fence, not taken on its kind.
- **What it leaves.** An authorization whose order or booking write was ambiguous, or whose purchase predates
  claims, stays held until the order is written — by the recovery — or it is released outside the application.
  How long the sandbox processor keeps an unreleased authorization is unverified.
- **The proof: a fence at the record's own key.** The order or booking is written insert-if-absent under the
  purchase's own id, derived from the cart or itinerary, in its owner's partition, and no unconditional upsert
  of an order or booking appears in this repository's application source history: the one upsert of either, the
  offline replacement's (`c952c41`), is conditional on a fence's version. Cosmos DB identifies an item by its partition-key value
  and its `id`
  ([multitenancy guide](https://learn.microsoft.com/azure/architecture/guide/multitenant/service/cosmos-db#partitioning-strategies)),
  and refuses a create whose id is taken with 409 Conflict
  ([Create Document](https://learn.microsoft.com/rest/api/cosmos-db/create-a-document)). So a fence document
  created under that same key before the money is released proves that no write of the order can land
  afterwards: not a delayed request, not a retry, and not a writer from an older build that takes no claim —
  which is what would let a purchase from before claims existed be released.
- **The procedure** — manual and owned, like the recovery; nothing schedules it:
  1. Hold the decision for the exact attempt: take over its finalization claim, or, for a purchase from before
     claims existed, take one. (Built offline: `fence_producer.start`, which takes over only the claim its
     caller names by token.)
  2. Create the fence under the order's key, naming the purchase, the owner, the attempt and the claim's token,
     with `ttl` -1, which never expires under any container setting: the order and booking containers honour
     per-item TTL, and a fence that expired would re-open the key. (`fence.fence_document` builds exactly this.)
  3. Decide only from what the store says about that key. The fence created: proof. Refused because the id is
     taken: read it — this fence, from an earlier try of this step, is proof; the order or booking means it was
     written, so record it and keep the money held; anything else, stop. A create that failed without an
     answer: read it; if nothing is there, stop and try again later — never decide from absence. (Built
     offline: `start` and `resume` decide this way, reading the key back even after a create that
     succeeded and reading the claim again after each await, and keep the stage on the claim.)
  4. Give the claim back with the proof (`fenced_key`: container, id, owner, attempt, token and the fence's
     `_etag`, as `fence.release_proof` builds it), the kind then registered in `RELEASE_PROOFS`; the release
     reads the fence back and checks every field (built). A claim that took over another is given back on
     this proof, because the fence stops the writer it took over as well (built in `c9dd53b`; before it, a
     taken-over claim was kept, proof or not). The release is written conditional on the version read before
     the fence, so a claim taken over, or a record moved on, meanwhile gives nothing back; and since
     `0320d93` every attempt it compares is read exactly.
  5. The reversal reads the fence again — present, with the same container, key, owner, attempt, token and
     version, never expiring — and then reads the key once more, which must still hold it, before its
     conditional step (built). Only this proof would lift the refusal for a purchase from before claims existed;
     this build lifts it on no proof.
- **What had to change first, and what is built.** (a) **Built:** every reader of orders and bookings leaves a
  fence out — the turn outcome, receipts and reloads, Shopping's history, `get_order` and `get_booking`, the
  cart and trip edit guards, and the resume, recovery and confirm steps' existence checks — so neither the
  status check nor the KPIs, which count the sale events those steps emit, ever see one. A source scan in each
  application's tests lists every function that names the orders or bookings container, and fails when one is
  added without fence handling. (b) **Built:** nothing deletes a fence or a record carrying fence lineage. The
  consent guardrail's voids (`planner._void_order`, `planner._void_booking`) deleted the row at the key unless
  it carried a different reference, which a fence does not; now they leave a fence, which is no order to
  delete, and refuse to delete a lineage record, whichever rail paid; Shopping's cleanup of a reversed order
  leaves both. Each of those deletes is conditional on the version read (`If-Match`; a 412 is read as a lost
  race), so a fence that took a row's place after the read is not deleted on that read. (c) **Built in
  part:** a writer that meets a fence reports "not written, and cannot be", never "already ordered", for the
  fenced attempt and any other; a payment is refused before it pays when its key holds a fence — or anything
  else, or cannot be read: (e) — and its writer refuses if a fence appears after it paid, leaving its money
  held. **Built offline, and reached by nothing** (`c952c41` and `439de45`, `payments/fence_replacement.py`): a later
  attempt replacing a fence, to the contract set out before it was built — under the later attempt's own
  finalization claim, replace the fence conditionally on its `_etag` with the order or booking, carrying the
  provenance of every earlier fence (`fenceLineage`) and `ttl` -1; such a record is never deleted, so the key
  stays occupied. `replace` acts only under the claim the record holds now for its current attempt, named
  exactly, under the caller's token, inserting or uncertain, with the record authorized and no reversal under
  way; and it takes, gives back, makes or advances nothing else — no claim or attempt, approval, hold,
  credential, send or reversal. The purchase must be the one the producer would record as this payment's
  (every binding to the record and attempt), plain JSON — copied before anything is awaited, so only the copy
  is checked, written and compared — carrying every field the record kept for the attempt as the same JSON
  value, and nothing of a fence's or the store's. The key must hold a complete fence for this
  container, key and owner, never expiring (`ttl` exactly -1), of an earlier attempt: the one the record's
  history shows given back on exactly this fence, at exactly this version, with no earlier attempt holding
  money by the ledger's own rule. Lineage the fence already carries must be complete, and is carried whole.
  The intent is recorded on the claim, conditional on the record's version read before the key; the
  replacement is one conditional write — `If-Match` on the fence's `_etag`; never a delete and a create, an
  insert where the key is empty, or a write over a purchase — and the key is then read back: only the row
  exactly as planned, the same JSON field for field, is recorded, with the claim, as `recorded` — and only
  while the record, read again, still names the same key with the purchase still bound to it exactly. A fence
  rewritten, gone or replaced by another write ends it (`key_changed`, `fence_vanished`), with nothing more
  written and the money held. A lost reply is `uncertain`, never `replaced`: the same call again continues
  from what landed, checking the fence again before it sends the same conditional write again. A claim that
  is no longer the call's is `unrecorded`: nothing is recorded on it. In the application a fenced key still
  takes no order or booking: nothing reaches the replacement, and the check before paying still refuses a key
  that holds anything. (d) **Built offline, and
  disabled:** the producer, steps 1 to 3 (`payments/fence_producer.py`); step 5's verifier was built before
  it. It refuses a durable store, no application module imports it, and no setting enables it. Step 4, giving
  the claim back, is built for a claim the producer took over — the ordinary case, after an ambiguous insert —
  as for a fresh one, and stays gated: `RELEASE_PROOFS` is empty, so no proof is accepted and nothing is
  given back. Enabling it needs (a)–(c) and (e) in every build that touches the store (the deployed `e04b251` would show a
  fence as an order, its void would delete one, and it pays on a key it cannot read), acceptance of this
  producer, and the preconditions below. (e) **Built: the check before paying fails closed.** It was best
  effort: a key that could not be read let the payment go ahead, and if it held a fence the insert refused
  after the money was authorized, leaving it held. Now, on the Visa rail, a payment proceeds only when the
  store answers that the key is empty; a key that holds a fence or any other record, or cannot be read, is
  refused before the redeem — the approval kept, nothing recorded, read from the vault or sent. Only a fence
  that lands between that check and the insert is still met after the payment, by the insert: the backstop.
- **The key's whole protected lifetime.** In this build a fenced key stays occupied: no path in either
  application deletes the fence, it never expires, only the offline replacement — which nothing in the
  application calls — replaces it, in one conditional write, and a record that replaced one is never deleted or
  left to expire either; a delete conditional on the version it read cannot remove
  a fence that appeared after the read. What this build cannot stop, and so states as preconditions: a delete or
  restore made outside the application (the portal, a script, a point-in-time restore), a change to the
  container, and a build from before this one running against the store. The in-memory store now reads an
  item's `ttl` afresh on each write, as Cosmos DB does ([time to live](https://learn.microsoft.com/azure/cosmos-db/time-to-live)), so a row rewritten with
  `ttl` -1 keeps no earlier deadline — the property the replacement relies on; before this, an expiring row
  rewritten never to expire kept its old deadline in the tests' store. That store models no container default,
  so a row without a positive `ttl` never expires there.
- **Preconditions, to be checked before (d), not assumed.** One write region for the account: with multiple
  write regions, inserts of the same id in two regions are both accepted and then resolved by the conflict
  policy, last writer wins by default
  ([conflict types](https://learn.microsoft.com/azure/cosmos-db/conflict-resolution-policies)), so
  insert-if-absent is no fence there. The account is shared and not managed by this repository, and its
  setting was not checked in this round. Fences carry `ttl` -1 (built), and no writer of these containers uses an unconditional upsert: the
  offline replacement's is conditional on the fence's version, and the row it writes carries `ttl` -1 too.
  Then acceptance against Cosmos DB, not the in-memory store: an insert whose answer is lost but which is
  applied, racing the fence; the same across a restart; and the fence racing a writer of a later attempt.
- **REJECTED.** Deciding after a delay or after more reads: neither shows that a request still in flight, or a
  writer from an older build, will not land. A per-purchase slot document updated in the same transactional
  batch as the order insert (a fencing token): it stops the writers that use it, but not a writer from an older
  build, so it could never release a purchase from before claims existed, and it has the same reader cost.
  Treating some store errors as "not applied": an error shows that only where the service documents it, for
  every code the client can surface after its retries; the fence needs no such reading. Replacing a fence in
  that batch: a later attempt that paid and then found its key fenced would hold its money with no order to
  write, so the attempt is refused before it pays — as it still is — and replacement waited for its own
  conditional write, now built offline (`c952c41`). For that write: a delete and a create, which leaves the key
  empty for a delayed insert; an unconditional write, which could land over another replacement or a purchase;
  an insert where the fence is found gone; rebuilding the purchase from the record's `recovery` alone — a
  writer adds fields the record does not keep, so the caller supplies the row, and it must carry every kept
  field exactly; dropping or mending lineage that is not complete; and taking a history entry's state word as
  proof that no money is held, rather than the ledger's own rule. A check before each delete without a conditional delete: the row can change between the
  read and the delete, the window `If-Match` closes. The tombstone that
  [Limits](#limits-of-what-the-tests-show) rejected as an interim fix is this design: its costs are real, and
  they are steps (a)–(c) above, now built in part.

## Limits of what the tests show

The lifecycle guarantees above are checked offline only, against fakes on the wire. These limits are part of
the statement:

- **No Visa MCP result.** No request has reached Visa's MCP server, and no VIC credential has been issued or
  authorized. The Cybersource sandbox authorization and reversal were a separate test with a documented test
  card; they are not VIC interoperability.
- **The store.** The ordering rests on conditional writes: a write lands only on the version its writer holds
  (`If-Match` on `_etag` in Cosmos DB), and a create refuses an existing id. The races were reproduced with the
  in-memory store, which applies the same rule; they were not run against Cosmos DB.
- **The order and the payment record are separate documents,** in separate containers, so no single write
  covers both. The release decision is made on the payment record, and it is never made on a read that found
  no order after a write that raised: such a write may still be applied, so the claim stays uncertain and the
  authorization held. The cost is real: once that happens, this application cannot release that
  authorization at all — the recovery writes the order, after which the reversal is refused for good — so
  releasing it would be follow-up outside the application. REJECTED as an interim fix: a tombstone written
  into the order (or booking) container under the same id, which would let a reversal proceed safely, because
  every reader of that container — the turn outcome, the cart, the history, the status check, the same-turn
  void — would have to learn to ignore it, and a purchase attempted again after a reversal reuses the same id.
  Those costs stand; it is now the designed mechanism, with them as its first steps
  ([Releasing an authorization after an ambiguous write](#releasing-an-authorization-after-an-ambiguous-write)).
  Those first steps — its compatibility half — are built, and so are an offline producer that only tests call,
  the return of a claim on its proof and an offline replacement of a fence; with `RELEASE_PROOFS` empty no claim
  is given back, so nothing is released this way.
- **The fence replacement** (`c952c41`) runs only offline, against the in-memory store, when a test calls it. No
  write covers the record and the key together: a claim taken over between the intent's write and the
  replacement's cannot stop the replacement, which then lands while the claim is someone else's. The call
  answers `unrecorded` and records nothing, as it does when the record, read again before recording, names
  another key or no longer binds the purchase exactly: that re-check narrows the window, it does not close it,
  since the record can still change after it is read. The takeover keeps only the claim it took over, not the stage, so the
  row's lineage, naming the replacing claim, is the trace, and the claim's holder finds the order or booking as
  its own. `key_changed` ends the replacement for its claim even where the key holds the same purchase replaced
  under an earlier claim of the same attempt; the claim's holder can still record it as any writer does.
  `fence_vanished` leaves an empty key — only a delete outside the application could empty it — and the
  replacement never fills it. A fence that already carries lineage cannot arise in this design, since a fence
  is inserted only where the key is empty; the tests plant one to show it is carried whole. The readback
  compares exact JSON: whether Cosmos DB returns every number as written is unverified, and a difference would
  end the replacement as `key_changed`, the money held.
- **Legacy records.** A writer from before claims existed has no fence: the read of its order and the
  reversal step are two operations, and its insert can land between them. So the reversal is refused for any
  purchase with such an attempt (`legacy_writer_unfenced`), and its money stays held. Which attempts were made
  under the protocol is told by the stamp each attempt's creating write puts on it. The stamp vouches for the
  writers of the build that made the attempt; it cannot stop a build from before the protocol acting on a newer
  record, so the Visa rail must never be enabled on such a build against a store holding these records — none
  has been: no deployment has enabled the Visa rail. Attempts made by builds from `1a25adc` to `11ffe70` did
  claim first but carry no stamp, so they are refused too; no deployment ran any of those builds. The
  delayed writer, the empty read, the passing of a month, a restart and a claim given back since were each
  checked offline with the in-memory store: the reversal is refused with no credentials read and nothing sent,
  and the record is left exactly as it was.
- **Fences.** In the tests a fence is planted, or made by the offline producer when the test calls it; the
  application has created none, and none has been written to Cosmos DB. The producer's lost replies, unread
  keys and unanswered writes are injected into the in-memory store, and its "restart" is a new provider
  object over the same in-memory store — not a process restart, and not Cosmos DB's create, 409 or lost-reply
  behaviour, which remain to be accepted against the service. The in-memory store applies the
  conditional delete and TTL as Cosmos DB documents them, but the Cosmos DB path of the conditional delete
  (`etag` with `IfNotModified`, a 412 read as a lost race) has not run against Cosmos DB. On the simulated rail,
  which keeps no payment record, a fenced key is met only at the insert, after the approval is redeemed: no
  money moves there, and the shopper is told the cart cannot be ordered. Both pages show a recovery refused on
  a fenced key as their generic refusal ("Refused (order fenced). Nothing was written or sent.", or "booking
  fenced" in Travel); the pages were not changed. The reader inventory is a source scan of calls naming the
  container; a reader reaching the store by another path would not be caught by it. On a rail that keeps payment
  records, the check before paying refuses a key it cannot read or that holds anything; only a fence that lands
  between that check and the insert is met after the authorization, and its money then stays held until
  followed up. The readers of orders and bookings still take any row at the key that is not a fence as an order
  or booking; only the producer requires a genuine purchase bound to its payment record and attempt, and
  nothing in the application writes another kind of row there. That binding was checked against rows built
  by the tests and against the rows this application's own checkout or booking and recovery wrote, in tests
  that let their inserts land with every reply lost; no row written by a build from before the references is
  ever recorded as a purchase, so such a purchase is followed up by hand. The producer's takeovers, races and lost replies are placed by the tests at fixed points
  of one process — before, during and after its reads and conditional writes — not explored over every
  interleaving.
- **Giving a claim back.** Its proofs come from the offline producer, against the in-memory store, with the
  gate opened in each test only. The takeovers, record changes, contention and lost replies around it are
  placed by the tests at fixed points — during the fence's read and before the conditional write — and its
  "restart" is a new provider object over the same store. A claim whose release is refused on any ground but
  an unreadable fence ends `uncertain`, and nothing in this build gives such a claim back: it is followed up by
  hand, with the money held. After a release, a writer that claims the same attempt afresh — a checkout or
  booking delayed before its claim, when the claim given back was a fresh one — replaces the released claim,
  so the record no longer shows the release; its insert then meets the fence and its claim ends uncertain,
  with the money held. The tests invoke the reversal after a release only to show it refused — on an attempt
  that names none — with nothing read from the vault, written or sent; none lets it proceed, and nothing here
  claims a legacy release or an end-to-end completion.
- **Attempt numbers.** The rule was checked against Python values in the in-memory store. How Cosmos DB returns
  a stored attempt has not been observed: an int or a whole-valued float names it, and anything else is
  refused, never rounded — so a store that returned something else would stop claims, releases and reversals
  rather than misdirect one. Paths that number or report an attempt without comparing a proof, a fence or a
  claim — execution, reconciliation, report delivery and status, and the reopen that numbers the next attempt
  — still read it as before; an attempt they let through that names none is refused by the exact checks before
  any claim, release or reversal relies on it.
- **A stopped process.** The purchase and consent are stored before anything is sent, and a finalization claim
  left by a stopped writer can be taken over, because the insert is insert-if-absent under the same id; a
  claim taken over is given back only on a proof whose fence stops the writer it took over, and none is
  accepted, so its authorization stays held until the order is written. Both were
  tested offline with simulated failures, not by stopping a process. Nothing runs the recovery or a
  reconciliation on a timer.
- **The processor's fields.** Reconciliation reads `rCode` as Cybersource's REST models describe it (1
  succeeded, 0 declined, −1 error) and reason code 100 as success. The reply flag `SOK` comes from the Simple
  Order API's reply flags; the REST models call the field only a one-word result. Statuses are read where the
  REST models place them — the record's own, `applicationInformation`'s and each application's — as free-text
  descriptions that can only contradict. Whether every sandbox Transaction Search and Details record carries
  these fields, which status words the sandbox actually uses, and how soon either reflects a later reversal or
  capture, are unverified; the cases tested are synthetic records, not observed payloads. Until then a
  missing or contradicting field leaves the purchase unresolved.
- **Reporting.** Nothing is reported to Visa until the `confirmations` schema is observed and pinned, so
  delivery is tested only against a fake. Whether Visa accepts a report is unverified. The report status a
  page reads is the delivery's own eligibility decision made earlier; the delivery decides again on the version
  it writes. A report taken by a delivery that never finished is shown `in_progress` for two minutes and then
  offered again, which is safe because a delivery sends only after recording its step.
- **The UI.** The follow-up, pause and cancellation controls are checked by Node + happy-dom DOM integration
  tests (esbuild bundles run in Node) against a scripted server, in both applications: React and the DOM are
  real; a browser engine, layout, sign-in and the network are not. They are not deployed and were not observed
  in a real browser; on the deployed build the rail is simulated, where they do not appear — except the wait
  on the saved state's read before *New conversation* or the trust test, which applies on every rail and has
  not been observed in a real browser either. A page paused over
  a payment whose outcome stays unknown stays paused in that tab — starting over there is refused by design,
  and only the payment's own record settles it; a new tab starts a new conversation.
- **The hold reference.** It keeps the hold's id out of every structured payload the page receives — the turn
  result, the session read, the activity feed and the trace — as the output-hygiene and gate tests check,
  offline. The live model
  is still given the id, because it confirms with it, and its reply text is not redacted: a reply that
  restates the id would show it, as before this change. The id alone redeems nothing for anyone else: the
  hold is read in its owner's partition, and redemption checks the owner, the conversation and a later turn
  in the customer's own words. The reference is searched for among the caller's twenty newest holds, so a
  caller with more pending holds than that gets `hold_not_found` for an older one.
- **Which approval is waiting.** Holds, closing records and declined holds are read from the caller's
  twenty newest records, newest first. A record newer than a hold is in that window whenever the hold is, so
  the newest-record rule is never cut short; a hold older than all twenty is not shown, resolved or redeemed.
  A closing record is kept until the latest expiry of the holds it closes, and Cosmos DB's TTL deletes it
  after that, when none of them can be approved. A redemption's closing record is written best-effort, after
  the redeem, so that a store that cannot take it costs no order or booking. Without it, after an order or
  booking, the purchase's own status keeps the earlier quote closed everywhere except the assurance intake,
  and the confirm step refuses it as already ordered or booked; but after a payment that did not complete,
  losing that write as well as the re-quote's sweep lets the earlier quote be offered again until it expires.
  That two-failure case is not covered. Travel's decline is said to be honoured only once its closing record
  or the newest hold's declined mark is confirmed written; if neither is — or the trip's holds cannot be read
  — it says so, and the hold stays open, as a reload then shows; a later "yes", after that answer, approves it. A record that landed although its write reported a failure still closes the
  approval, while the reply says the decline may not have been recorded. All of it was checked with the
  in-memory store, not against Cosmos DB.