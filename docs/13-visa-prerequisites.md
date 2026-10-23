# Visa prerequisites: what is verified, and what is needed from Visa

Status at **2026-10-23 UTC**. This records the prerequisite checks for the planned Visa Intelligent Commerce
(VIC) integration through Visa's hosted MCP server. Nothing here is built yet, and nothing here claims an
integration result. Phase 2 starts only after phase-1 acceptance.

*Unverified* below means the information or behaviour has not been established from the evidence available
to us. It is not proof that anything is missing at Visa.

## Short answer

| Question | Status |
|---|---|
| Is a sandbox MCP signing key registered with Visa for us? | **Unverified.** No assigned MLE Key-ID, signer configuration or registration record was located, so registration could not be checked. Not proved absent at Visa. |
| Do we have VIC access (a VIC-enabled Visa Developer Platform project)? | **Unverified.** No assigned project, MLE Key-ID, client or application ID, or VIC credential was located in the sources available to us. Not proved absent at Visa. |
| Will VIC-issued sandbox credentials authorize through our existing Cybersource test setup (the Smartpay test processor)? | **Unverified, and left open in Visa's own reply.** Testing it needs VIC-issued credentials, which have not been located, and a sandbox payment authorization, which is not authorized now. The Smartpay configuration change is complete and is not to be requested again; it does not by itself prove this path. |

No provider rejection has occurred: nothing has been sent that Visa could reject.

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
opened.

## What we must build ourselves

- A trusted Azure backend that generates and keeps our signing key in Key Vault, mints the tokens, and keeps
  keys and tokens out of the model's context and the browser.
- An explicit session `DELETE` on close and on every token renewal. The public sample does not send one: the
  MCP SDK's `close()` only stops the local transport.
- No retry of any call that creates, changes or issues something. The public sample retries any tool on an
  authentication error, so that pattern must not be reused.
- Durable reference IDs on every call, timeouts recorded as unknown, outcome reporting, and separate
  credentials and sessions per customer organization.
- **Engineering policy, not a Visa requirement:** we may also pin Visa's token-encryption certificate (its
  fingerprint or issuing CA, which the toolkit supports as an option) and alert when it rotates. That is our
  own hardening choice. Visa has not stated it as a prerequisite, and not pinning says nothing about our
  enablement.

**Correction (2026-10-23).** An earlier version of this page called generating our own signing key an
invented credential, listed a certificate pin for Visa's token-encryption key as a Visa prerequisite, and read
missing evidence as missing provisioning. All three are corrected above.