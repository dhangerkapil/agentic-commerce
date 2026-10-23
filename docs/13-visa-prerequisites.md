# Visa prerequisites: what is verified, and what is needed from Visa

Status at **2026-10-23 UTC**. This records the prerequisite checks for the planned Visa Intelligent Commerce
(VIC) integration through Visa's hosted MCP server. Nothing here is built yet, and nothing here claims an
integration result. Phase 2 starts only after phase-1 acceptance.

## Short answer

| Question | Status |
|---|---|
| Is our sandbox MCP signing key registered with Visa? | **Unverified.** We hold no signing key, Key-ID or registration record to test. Not proved absent at Visa. |
| Do we have VIC access (a VIC-enabled Visa Developer Platform project)? | **Unverified.** No project, Key-ID, client/application ID or VIC credential is available to us. |
| Will VIC-issued sandbox credentials authorize through our existing processor setup? | **Unverified, and open by Visa's own statement.** Testing it needs VIC credentials and a sandbox payment authorization, neither of which is available or authorized. The processor configuration itself is already done and is not to be requested again. |

No provider rejection has occurred: nothing has been sent that Visa could reject.

## What was checked

**Documented requirements** (Visa's written answers and its public toolkit, `github.com/visa/ai` at
`1c544e5c`):

- To connect and list tools, Visa needs only a **registered signing key** and a **valid encrypted token**.
  VIC tools additionally need the VIC API key pair, client and application IDs, and message-level encryption
  (MLE). VTS tools need a separate key pair valid in Visa's certification environment.
- The token is a JWS (`RS256`) signed with **our own** private key, encrypted as a JWE (`RSA-OAEP-256`,
  `A256GCM`) to Visa's published key, with `kid` set to the project's **MLE Key-ID**. It lasts at most an hour;
  renewing means a new token and a new session. The signing key's Key-ID must equal the MLE Key-ID.
- Every session must be ended with an HTTP `DELETE`; the MCP layer has no idempotency, and a timeout is an
  unknown outcome.
- The toolkit's VIC examples call `enroll-card`, `initiate-purchase-instruction`,
  `update-purchase-instruction`, `cancel-purchase-instruction`, `get-transaction-credentials` and
  `confirmations`. `enroll-card` takes a card token provisioned through VTS, so a purchase journey needs
  either VTS access or a sandbox enrollment reference from Visa, even though discovery does not.

**Local checks** (our machine and our Azure configuration):

- The existing Cybersource sandbox certificates and configuration were validated locally beforehand and are
  kept as they are.
- A names-only search of every configuration source we can reach (local secret folder, the supplied Visa
  folder, environment variables, this repository, both azd environments, the Caldova Key Vaults, the Container
  Apps and the Foundry project's connections) found **no** hosted-MCP signing key, Key-ID, project, client or
  application ID, or VIC/VTS credential.

**Live results** (public endpoints only, 2026-10-23 02:21Z):

- TLS to `sandbox.mcp.visa.com` works from this network with a public certificate chain.
- Visa's published token-encryption key (`/.well-known/jwks`) is reachable and valid: one RSA-2048 key, its
  certificate issued by "Visa Sandbox Issuing CA", valid to 2027-09-29. The key is published **without** its
  issuing chain, so there is nothing to anchor trust in it yet.
- No authenticated request, MCP initialization, tool listing, session, key generation, credential issuance or
  payment was performed.

**Proved block:** authenticated MCP initialization and tool discovery cannot be attempted, because we have no
MLE Key-ID and no registered signing key. Generating a key or using a placeholder Key-ID would be inventing a
credential, so no attempt was made.

## What is needed from Visa

1. **The VIC-enabled sandbox project assigned to our onboarding:** its MLE Key-ID, our client and
   application IDs, and the authorized, secure way to retrieve the VIC credentials and MLE material.
2. **Registration of our signing public key** under that Key-ID (or confirmation of an existing
   registration). We generate and keep the private key, after the Key-ID is known.
3. **A trust anchor for the sandbox token-encryption key:** the "Visa Sandbox Issuing CA" certificate, or a
   confirmed fingerprint for the published key, delivered through the onboarding channel.
4. **The contract details the written answers refer to but did not include** (their Appendices B and C), and
   which claims a discovery-only token must carry.
5. **For the purchase journey only:** a sandbox enrollment reference usable with `enroll-card`, or
   confirmation that we must provision through VTS (which then needs a VTS key pair).
6. **Confirmation from Visa's VIC engineering and acceptance sandbox teams** that VIC-issued sandbox
   credentials authorize through our existing processor setup, with any network-token or cryptogram enablement
   still required, under the existing processor support case.

Items 1–3 unlock authenticated discovery. Item 4 removes guesswork from the contract. Items 5 and 6 are needed
before any end-to-end purchase result can be claimed. A consolidated request covering these items is drafted
but **not sent**.

## What we must build ourselves

- A trusted Azure backend that holds the keys in Key Vault, mints the tokens, and keeps them out of the
  model's context.
- Pinning of Visa's encryption key before any credential is encrypted to it.
- An explicit session `DELETE` on close and on every token renewal. The public sample does not send one: the
  MCP SDK's `close()` only stops the local transport.
- No retry of any call that creates, changes or issues something. The public sample retries any tool on an
  authentication error, so that pattern must not be reused.
- Durable reference IDs on every call, timeouts recorded as unknown, outcome reporting, and separate
  credentials and sessions per customer organization.
