# Visa prerequisites: what is verified, and what is needed from Visa

Status at **2026-10-23 06:10 UTC**. This records the prerequisite checks for the Visa Intelligent Commerce
(VIC) integration through Visa's hosted MCP server, and, since phase 2 was released, what is built and what
the live sandbox checks observed. The integration is implemented in both applications (commit `c44d174`) and
deployed with the **simulated** rail selected; the Visa sandbox rail is built in and switched off until the
items below exist. Nothing here claims a Visa MCP result: no request has reached Visa's MCP server yet.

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
rejection by Visa.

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
end-to-end processor result can be claimed. One consolidated request covering these points is drafted with
the reviewer, who coordinates the existing channel; it has **not been sent**, and no new support case is
opened. The public key to register is the vault key below; its private half cannot leave the vault.

## Live checks, 23 October 2026 (UTC)

| Check | Time | Observed |
|---|---|---|
| Visa's encryption key, `https://sandbox.mcp.visa.com/.well-known/jwks` | 06:02 | Fetched over public-CA HTTPS and validated by the code that mints tokens: kid `4e31087e-7493-4f17-8417-9d3cbb64db9e`, leaf certificate SHA-256 `0a23e6460aa22577a45b8496d0c0599289e9b650bccefd3a85984d35818d8e48`, valid until 2027-09-29. |
| Organization vault and signing key | 05:56–05:57 | Vault `ac-commerce-kv-58b7` (RBAC, Entra-only, public network access permitted by the Caldova subscription). Key `visa-caldova-mcp-signer`: RSA-2048, sign and verify only, non-exportable. **Public-key (SPKI) SHA-256 `5fa68d873afc36aa68df3ef56ff3d9d9e46d24f6cd229ec5e9ad234c2ec83783`**. One signature from it verified locally. |
| Organization credentials in the vault | 06:02 | Consumer-id key and the existing Cybersource sandbox credentials present (loaded without printing; the processor credentials parse and pass their certificate checks). All nine `visa-caldova-*` Visa items absent: nothing was located to load. |
| Discovery (`initialize`, `tools/list`, `DELETE`) | 06:03 | **Not sent.** Token minting refuses: `missing bundle items for a discovery token: mle-key-id`. |
| Cybersource sandbox, processor leg only | 06:05 | Network-token authorization, capture off, reference `ac-proc-20261023060510-1775`: HTTP 201 `AUTHORIZED` (processor response 100), then reversed once: HTTP 201 `REVERSED`. Cybersource's documented rejection trigger under its own reference: HTTP 400 `INVALID_REQUEST/INVALID_DATA`, classified "not authorized, nothing held". The card and cryptogram were Cybersource's documented sandbox test values, **not VIC-issued**. |

Provisioning is reproducible from [`scripts/provision_payment_vault.sh`](../scripts/provision_payment_vault.sh)
(dry run by default). The deployment selects the simulated rail; switching to the Visa sandbox rail is one
azd variable, `AC_PAYMENT_PROVIDER=visa_sandbox`, and is pointless until the items above exist: every purchase
would be refused before the shopper's approval is used, which the trust panel then says.

## What we built

All of the following is implemented in `src/<package>/payments/` (byte-identical in both applications) and
covered by `tests/test_payments.py` and the checkout or booking integration tests, against fakes on the wire.
Tests prove the code's rules; they are not evidence that Visa's sandbox behaves as assumed.

- A trusted Azure backend that keeps our signing key in Key Vault, mints the tokens server-side (toolkit
  claims, at most one hour, scoped to their purpose: a discovery token carries the Key-ID and no API secret),
  and keeps keys, tokens and issued credentials out of the model's context, the browser and every log.
- An explicit session `DELETE` on completion, cancellation, token expiry and shutdown, with an unconfirmed
  close recorded as such. The public sample does not send one: the MCP SDK's `close()` only stops the local
  transport.
- No retry of any call that creates, changes, issues or reports something, and no automatic replay after a
  401. Only read-only listings and lookups retry, within bounds. The public sample retries any tool on an
  authentication error; that pattern is not reused.
- A payment ledger written before every step is sent, with the business reference, request fingerprint and
  provider correlation; a timeout or lost answer is `unknown` and blocks every repeat until a read-only
  processor lookup finds exactly one positive record.
- Caller isolation: tenant, organization, application, person and conversation bound from the verified
  identity; demo identities refused; no tool argument can select who pays or with what.
- No fabricated assurance: the public sample's constant `assuranceData` has no constructor here, and the
  passkey ceremony stays unconfigured until the application's ICC/VPP settings exist.
- Outcome reporting to Visa (`confirmations`) with only the processor's own fields, for approvals and
  declines.
- **Engineering policy, not a Visa requirement:** we may also pin Visa's token-encryption certificate (its
  fingerprint or issuing CA, which the toolkit supports as an option) and alert when it rotates. That is our
  own hardening choice (`AC_VISA_JWKS_CERT_SHA256`, unset). Visa has not stated it as a prerequisite, and not
  pinning says nothing about our enablement.

Not built, because they wait on Visa material: card enrollment (`enroll-card`), changing an instruction, and
reading the issued credential's format, which stays refused (`credential_format_unpinned`) until a real answer
has been observed and reviewed. The tool schemas are pinned the same way, after authenticated discovery.
Cancelling an instruction is implemented in the provider (fresh assurance, one attempt) but not offered in the
UI, since no instruction can exist before the ceremony does. Reversing or refunding a paid purchase, and
reporting that to Visa, is not built: a paid order or booking is never voided automatically, and the
same-turn guard flags it for reconciliation instead of deleting it.

**Correction (2026-10-23).** An earlier version of this page called generating our own signing key an
invented credential, listed a certificate pin for Visa's token-encryption key as a Visa prerequisite, and read
missing evidence as missing provisioning. All three are corrected above.