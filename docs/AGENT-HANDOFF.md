# Agent handoff: architecture refresh and private repository transfer

Snapshot: **2026-10-24 UTC**, updated after the fifteenth round of Visa work (the 12:56Z review: an older fence replaced, offline, by a later attempt's exact purchase). Architecture refresh: **2026-10-20**.

This is the continuation entry point for an agent working on another machine.
Read the [conversation record](CHAT-HISTORY.md) for the user's requests and the
sequence of decisions. This document separates work completed in this conversation
from older project evidence and work still pending.

## 1. Current assignment and status

### Latest continuation: an older fence replaced offline by a later attempt's exact purchase, fifteenth round (2026-10-24, 13:00 UTC onward)

The reviewer's full review at 12:56Z (of `66234c3`, code `0320d93`) accepted the lossless-attempt correction
within its offline, disabled-production scope (315 producer and provider passes per app; 35 Shopping and 33 Travel
app cases) and asked for the next documented step in both applications: replacing an older fence with a later,
already-authorized attempt's exact purchase, offline only (docs/13, (c)). This batch (`c952c41`, corrected by
`439de45`) builds it, and nothing in either application reaches it. The reviewer's note on the frozen work at
14:02Z (`pending-correction-140230.md`, not yet delivered when it was found) reported two defects in it; both
are corrected in `439de45`, and its nine probes now pass in each app (six failed at the frozen snapshot). Phase-1 acceptance stays bound to `73f753a` and runbook
`a7c81829…3a7c`. Details: [docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Built (both apps; the shared `payments` package, byte-identical) | <ul><li>**`payments/fence_replacement.py`: `replace(rail, business_ref, attempt=, token=, purchase=)`**, offline only (`OFFLINE_ONLY`; a durable store is refused), imported by nothing in either application. It acts under the later attempt's own finalization claim — the one the record holds now for its current attempt, named exactly, inserting or uncertain, under the caller's token — with the record authorized and no reversal under way.</li><li>**The purchase:** plain JSON; the producer's own rule for "this payment's purchase" (`_purchase_identity` and every `_binding` to the record and attempt, no absent value a wildcard); every field the record kept for the attempt (`recovery`) as the same JSON value (1, 1.0 and true differ); nothing of a fence's or the store's.</li><li>**The fence:** complete — this container, key and owner — with `ttl` exactly -1, of an earlier attempt; the record's history shows that attempt's claim given back on exactly this fence (its token and attempt, a `fenced_key` proof naming it) at exactly this version; no earlier attempt holds money by `ledger.money_may_be_held` (an entry it cannot read may); lineage it already carries is complete, and carried whole.</li><li>**The write:** the intent recorded on the claim (stage `replacing`), conditional on the record's version read before the key; then one `upsert` with `If-Match` on the fence's `_etag` — never a delete and a create, an unconditional write, an insert where the key is empty, or a write over a purchase — of the purchase with `ttl` -1 and `fenceLineage` (every earlier fence's provenance, the version replaced, the attempt and claim that replaced it). The key is read back, and only the row exactly as planned (exact JSON) is recorded, the claim with it (`recorded`, stage `replaced`).</li><li>**Every other ending:** a fence rewritten, gone or replaced by another write — `key_changed` or `fence_vanished`, recorded, nothing more written, the money held; a lost reply — `uncertain`, never `replaced`, and the same call again continues from what landed, checking the fence again before re-sending the same conditional write, or reading a recorded replacement back from the record; authority gone after an await — `unrecorded`, nothing recorded on the new holder's claim; refused — nothing written at all.</li><li>**Corrected in `439de45` (the 14:02Z note):** the purchase is copied, as plain JSON, before anything is awaited, and only the copy is checked, written and compared — a caller changing its own object meanwhile changes nothing; and before recording what the key holds, the call checks the record again for the same key and the purchase's complete binding, as it did before the write — a record that changed is answered `unrecorded`, the newer record left as it is. The re-check narrows the window between the two documents; it cannot close it.</li><li>It takes, gives back, makes or advances no claim or attempt, redeems no approval, prepares no hold, reads no credential, sends nothing and reverses nothing. Production `RELEASE_PROOFS` stays empty, and the replacement never reads it; no route, CLI, planner, tool, scheduler or setting was added.</li></ul> |
| Tests | <ul><li>Shared `tests/test_fence_replacement.py` (148 per app; Travel's generated from Shopping's), real replacement, producer and provider code against the in-memory store and the Visa rail wired to fakes, connections off the machine refused. Setup takes the one way a later attempt follows a fenced one: attempt 1's claim given back on the producer's own proof and its authorization reversed on the fake processor (the gate opened for the setup only, production's empty gate restored before anything is measured), then attempt 2 authorized and its writer's insert refused by the fence. Cases: the replacement (delayed inserts of both attempts refused before, during and after; reversal, producer and the writer's own ending refused for the order on file; re-entry reading it back; never expiring); the attempt contract (2, 2.0, "2"); lineage carried whole, and 14 incomplete lineages refused (planted: no fence carries lineage in this design); 11 caller, 16 record and claim, and 28 purchase cases, and a writer's extra fields carried as given; a durable store, another rail and another customer's record refused; 17 key and fence cases, an unreadable key or record, and 16 history cases; authority moving during the key read (5), an unrelated write, a takeover before the replacement or after it landed, a write as it is recorded; a fence rewritten, deleted or replaced by another write; seven lost replies, each with re-entry after a restart; another purchase on re-entry; the fence checked again on re-entry (2); a reply not known once the claim is taken over; two calls under one claim (2); and, for the 14:02Z note, a record rebound while the replacement lands (key, reference, rail, kept value: `unrecorded`, then refused), or while a reply's outcome is unknown, and a caller changing its own object during each of three awaits (2 changes × 3 awaits).</li><li>The reviewer's probes (`replacement-probes-140230/test_independent_replacement.py`, run unmodified from a copy against the live tree): 9 passed per app, where the frozen snapshot gave 6 failed and 3 passed. Every case asserts the money held, the key and record as they should be, and no credential read or send.</li><li>`test_fence_compat.py` (accepted test changed): the reachability test now also requires the replacement offline and reached by nothing, lets only it import the producer, and expects fence lineage from it alone. New in each app: the replacement on the application's own key and rows — the order or booking the app's own row builder makes from the payment's own record, under its writer's claim — then the lookup shows it, attempt 1's late insert is a conflict and attempt 2's finds it on file, the void leaves it, the reversal is refused, and the key read before any new payment is occupied. Shopping 32, Travel 30.</li><li>Negative controls, logged: against `c952c41`, 31 controls run one at a time in a single runner process, each source restored byte-identical, all CAUGHT and none INVALID — among them the replacement written without `If-Match`, as a delete and a create, without lineage or `ttl` -1, into an empty key or over a purchase; the history, version, money-held, token, binding and kept-field checks removed; a lost reply reported replaced or taken as landed; malformed lineage dropped; the intent written unconditionally; the fence not checked again on re-entry; and four of them in Travel. After the correction, a second run against `439de45` was stopped at the user's direction after 19 of its 36 controls, all CAUGHT; its controls for the correction did not run, and the reviewer's nine probes, six of which fail on `c952c41`, cover it.</li><li>Full suites on `439de45`: Shopping 2,172 passed, 5 failed, 3 skipped; Travel 2,084 passed, 5 failed, 2 skipped. The five failures per app are the known baseline, so neither is green.</li><li>Web: no web file changed; the bundles stay those of `e289023`, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Deployed on the user's decision: `439de45`, 2026-10-24 18:48–19:02 UTC**, existing targets only, as admin@caldova62425027 through the isolated Azure CLI profile, nothing provisioned. APIs `ac-shopping-api--azd-1792867919` and `ac-travel-api--azd-1792868321` (healthy, 100% of traffic; serving `index-yRwxsLFQ.js` `7ba1baa7…ce13` and `index-De6v3dxm.js` `153b3662…50c6`, as the local builds); hosted agents Shopping 18 and Travel 22, each answering one advice-only question. Then, in the VS Code integrated browser, S1–S4 (order ORD-DD8H98, $1,464.70), T1–T4 (booking AC-EVDPP7, $922.64) and **Trust controls → Explain** in each app passed; T2 took the documented partial-edit path (Decision-1 refused re-adding a hotel at 35% after the old one was removed) and one follow-up added it. The earlier approval-blocked requests were not retried. Details: the runbook's [current build](DEMO-RUNBOOK.md#deployed-2026-10-24-build-439de45-current). |
| Not done | <ul><li>Review of this step.</li><li>Before any activation: a reviewed way for the application to reach the producer and the replacement (none exists; a fenced key still takes no order or booking, and the check before paying refuses it); acceptance against Cosmos DB (one write region, retention, TTL, `If-Match` replace with its 412 and 404, create, restart, and whether numbers read back as written, which the exact readback relies on); every build that touches the store recognising fences and lineage and refusing to pay on a key it cannot read (`e04b251` does neither), and a compatible rollout. `RELEASE_PROOFS` stays empty.</li><li>Known limits: no write covers the record and the key, so a takeover between the intent and the replacement lets the replacement land unrecorded (`unrecorded`), and a takeover drops the stage from the claim; `key_changed` ends the replacement for its claim even when the key holds the same purchase replaced under an earlier claim; `fence_vanished` leaves an empty key, which only an outside delete can cause; lineage on a fence is unreachable and only planted in tests; a claim whose release is refused on any ground but an unreadable fence ends uncertain and is followed up by hand; no legacy release or end-to-end completion is claimed.</li><li>The readers still take any non-fence row at the key as an order or booking.</li><li>X1 and S5 on the deployed `439de45`, and a desktop browser outside VS Code; real-browser observation of the new controls; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery, unchanged: the other Copilot's task ("Organizing Visa meetings and emails") stays stopped, *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference; this work does not duplicate it or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: every attempt named exactly, fourteenth round (2026-10-24, 11:50 UTC onward)

The reviewer's full review at 11:21Z (of `0d572c7`, code `c9dd53b`) did not yet accept the thirteenth round: its
independent producer and provider tests gave 136 passed and 2 failed per app. `fence._whole` read an attempt with
`int()`, which truncates, so a proof naming attempt 1.5 — or a stored fence naming it, with the proof at that fence's
version — was taken for attempt 1, and `finish_finalization` gave the claim on attempt 1 back (the gate opened in the
test only; the fence unchanged, the money held, nothing sent). App cases (31 Shopping, 29 Travel, plus four
independent uncertainty cases each) passed. This batch (`0320d93`) is that one correction, offline only; the
conditional replacement of a fence stays deferred until it is accepted. Phase-1 acceptance stays bound to
`73f753a` and runbook `a7c81829…3a7c`. Details: [docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Fixed (both apps; the shared `payments` package, byte-identical) | <ul><li>**One rule for an attempt's identity: `fence.attempt_number`.** An int (never a bool), a float whose value is whole and finite (1.0 names 1, as a JSON number may come back), or the int's canonical decimal text ("1", as the payment references write it). Everything else names no attempt — 1.5, NaN, infinity, "1.5", "01", " 1", "+1", other scripts' digits, zero, negatives, a missing field, `None`, other types — and the rule never raises or rounds. It replaces `fence._whole`.</li><li>**Applied wherever an attempt is compared on these paths:** fence provenance and `proves_release` (the expected, the proof's and the fence's attempt); the writer-stamp check (`ledger.unfenced_writers`, where a second copy, `ledger._whole`, truncated the same way); `claim_finalization` and `finish_finalization` (the caller's, the record's and the claim's attempt, and the exact-proof readback); the reversal's claim and record attempt; the producer's `start`, `resume` and authority checks; and `fence_document`.</li><li>**New refusals, never a rounded attempt:** `attempt_invalid` (a caller's), `record_attempt_invalid` (the payment record's), `claim_attempt_invalid` (a held claim's). A caller's or a record's attempt naming none writes nothing; a held claim's is refused with nothing written by `claim_finalization`, the reversal and the producer, except that `finish_finalization` asked to give such a claim back on a proof deliberately ends it `uncertain` (`claim_attempt_invalid`), saying so — the exception docs/13 states (wording qualified in the fifteenth round, which first said each was decided before anything is written). The reversal refuses before the processor's credentials are read.</li><li>The readback of a release whose answer was lost needs the same proof, field for field, naming the attempt exactly (True no longer passes for 1); it stays a readback, not a fresh proof, and moves no money.</li><li>Prose corrected with it: `ledger.py`'s docstring (a taken-over claim "never given back") and two "produces" in `provider.py`. `RELEASE_PROOFS` stays empty; the producer stays `OFFLINE_ONLY` and unreachable; no route, CLI, scheduler or setting was added.</li></ul> |
| Tests | <ul><li>Shared `tests/test_fence_producer.py` (284 per app; Travel's generated from Shopping's), with the real producer and the gate opened per test: the contract (11 values that name an attempt, 39 that name none, and the interpreter's digit limit); a fence built only for an attempt so named; the proof's and the stored fence's attempt (14 values each); the record's and the claim's (10 each); the caller's, for absent, uncertain and recorded; `claim_finalization`'s three inputs; exact readback; the producer's entry (9 values), record and claim attempts, and an attempt rewritten while its key is read; the reversal after a release refused for a malformed claim, record, kept proof or fence attempt (3 values each); and the text form end to end.</li><li>`test_payments.py`: the writer-stamp test gained a stamp, a record and an earlier attempt naming a fractional attempt.</li><li>The reviewer's files (`test_producer_*_112100.py`, `test_apps_*_112100.py`, `test_apps_uncertainty_*_112100.py`), run against `0320d93`: Shopping 350 and Travel 348 passed; both fractional variants now end `uncertain` with the key unchanged, no credential read and no send; the historical-readback and unreadable-proof diagnostics are unchanged.</li><li>Negative controls, logged: 25 controls, run one at a time in a single runner process, each file restored byte-identical; the manifest records the full original, mutated and restored SHA-256, start and finish times, the exit code, the counts and each exact mutation, and a run ending in exit 2, an ERROR or no count would be marked INVALID (none was). They are: the rule truncating as `int()` does, the reviewed defect (each app); its float branch truncating a fractional float; a bool taken for an int; text read leniently; a stored fence's, or a proof's, fractional attempt truncated; the writer-stamp check truncating (each app); `finish_finalization` taking a missing record attempt as 1, truncating the caller's attempt (each app) or the claim's; readback accepting a proof equal only by Python equality; the reversal reading the claim's and record's attempts by truncation (each app); `claim_finalization` truncating the caller's attempt, or claiming over a claim whose attempt names none; the producer's start, resume, record check, held-claim check or authority check truncating; and a supported form refused (canonical text, or a whole float). Run against the producer, fence-compatibility and payments tests, each fails its intended tests, 1 to 43, and the cross-application parity test besides. NC14-K's logged description names 1.0 as well as True; under the final contract 1.0 is the same number, and its one intended failure is the True case.</li><li>Full suites on `0320d93`: Shopping 2,023 passed, 5 failed, 3 skipped; Travel 1,935 passed, 5 failed, 2 skipped. The five failures per app are the known baseline, so neither is green.</li><li>Web: no web file changed; the bundles stay those of `e289023`, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. Commands and checks: the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Review of this correction; then, and only then, the conditional replacement of a fence (deferred).</li><li>Before any activation: replacement; acceptance against Cosmos DB (one write region, retention, TTL, `If-Match`, create, restart, and how it returns a stored attempt); every build that touches the store recognising fences and refusing to pay on a key it cannot read (`e04b251` does neither), and a compatible rollout.</li><li>Known limits: a claim whose release is refused on any ground but an unreadable fence ends uncertain and is followed up by hand; a later fresh claim for the same attempt replaces a released claim (its insert meets the fence; the money stays held); the tests invoke the reversal after a release only to show it refused; no legacy release or end-to-end completion is claimed.</li><li>The readers still take any non-fence row at the key as an order or booking.</li><li>Deployment on a genuine decision, and its checks; real-browser observation; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery, unchanged: the other Copilot's task ("Organizing Visa meetings and emails") stays stopped, *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference; this work does not duplicate it or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: a taken-over claim given back on its fence's proof, thirteenth round (2026-10-24, 10:40 UTC onward)

The reviewer's full review at 10:15Z (of `0589a23`, code `a6ce4e6`) accepted the explicit payment binding within
its offline, disabled-producer scope (80 producer cases per app; 30 Shopping and 28 Travel app cases) and found no
new runtime defect. It asked for one documented step in both providers: giving a taken-over finalization claim
back on its proof (docs/13, step 4), which `finish_finalization` refused for every claim that had taken over
another, before checking any proof. This batch (`c9dd53b`) builds that step, offline and gated. Phase-1 acceptance
stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Built (both apps; `payments/provider.py`, shared, byte-identical) | <ul><li>**`finish_finalization(outcome="absent", proof=…)`** no longer keeps every taken-over claim. A claim, taken over or not, is given back only while its caller still holds it (token, inserting, the record's current attempt), the record authorized with no reversal under way (`_release_refusal`), and only on a proof of a kind `RELEASE_PROOFS` accepts, borne out by the fence read at the key then: container, key, owner, attempt, this claim's token, the proof's version, `ttl` -1 (`fence.proves_release`, unchanged).</li><li>The release is written conditional on the version read before the fence's read: a takeover, or a record moving on, during that read gives nothing back, and the record is decided again. It keeps `tookOver` and the producer's stage, and stores `releaseProof`.</li><li>A fence that cannot be read decides nothing: the claim is left as it was (`unchanged`, `fence_unreadable`). Any other refusal ends the claim `uncertain`, with `absentKept` saying why; nothing gives such a claim back.</li><li>A write whose reply is lost is answered `unrecorded`, never as the state it meant; the same call again finds a landed release (`released`, nothing written) or makes it.</li><li>A claim given back is a local record: the authorization stays authorized/HELD and the fence unchanged, with no credential read and nothing sent. `reverse`, its legacy-stamp refusal and the other finalization paths are unchanged.</li><li>Production `RELEASE_PROOFS` stays empty; the producer stays `OFFLINE_ONLY` and unreachable; no route, CLI, scheduler or setting was added. Stale prose corrected with it: the `RELEASE_PROOFS` comment, the producer's opening and `claim_finalization`'s docstring.</li></ul> |
| Tests | <ul><li>Producer, shared `tests/test_fence_producer.py` (107 per app; Travel's generated from Shopping's), with proofs from the real producer and the gate opened per test: fresh claims and claims taken over from a writer left uncertain or still inserting, given back with everything kept, no credential read or send, the late insert refused and the writer taken over superseded; the gate closed; 18 proofs the fence does not bear out (none, years later, the kind alone, another kind, naming another container, key, owner, attempt, token or version, the fence gone, rewritten, able to expire, under another token, for another attempt, naming another owner, malformed, an order in its place); an unreadable fence; another customer, token or attempt; a record not authorized or with a reversal under way; a takeover, an attempt change (named or not) or a state change during the fence's read; an unrelated write or a takeover before the conditional write; a lost reply, landed or not, retried in the same process and after a restart.</li><li>`test_payments.py`: the takeover interleaving runs with the gate closed and opened (renamed `…never_gives_it_back_on_what_it_found`); the verifier's unreadable-fence case now expects `unchanged`.</li><li>App, `test_fence_compat.py` (Shopping 31, Travel 29): the real checkout or booking leaves its claim uncertain, the producer takes it over and proves its fence, and the claim is given back through the payments module; the record still says authorized/HELD, the late insert is fenced, the recovery refuses before claiming and leaves the release as it was, no order or booking is shown, and nothing is read or sent.</li><li>The reviewer's files (`test_producer_*_101526.py`, `test_apps_*_101526.py`), which import this tree's producer and compatibility tests, run against `c9dd53b`: Shopping 147 and Travel 145 passed.</li><li>Negative controls, logged: 19 controls, each file restored byte-identical, with the full original, mutated and restored SHA-256, the exit code, the counts and each exact mutation in a manifest; a run ending in exit 2, an ERROR or no count is marked INVALID, and none was. They are: a taken-over claim kept whatever its proof, the rule this round replaces (each app); a taken-over claim given back without its proof read (each app); any row at the key bearing a proof out; a claim given back for a record not authorized, with a reversal under way, or made for another attempt; a lost release not found again, or found with the gate closed or on any proof; a lost write answered as the state it meant (each app); the ending written on a version read after the proof; an unreadable fence ending the claim uncertain, or bearing the proof out; the payments module dropping the proof (each app); and anyone with the proof giving the claim back. Run against the producer, fence-compatibility and payments tests, each fails its intended tests, 1 to 35, and the cross-application parity test besides. The two applications' controls first ran in parallel, so in two pairs the parity test — the one test that reads both applications — saw the same mutation in both; the eight controls that overlapped were run again one at a time, with the same intended failures, and both runs are kept.</li><li>Full suites on `c9dd53b`: Shopping 1,843 passed, 5 failed, 3 skipped; Travel 1,755 passed, 5 failed, 2 skipped. The five failures per app are the known baseline, so neither is green.</li><li>Web: no web file changed; the bundles stay those of `e289023`, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. Commands and checks: the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Review of this step.</li><li>Then, before any activation:<ul><li>replacement;</li><li>acceptance against Cosmos DB: one write region, retention, TTL, `If-Match`, create and restart;</li><li>every build that touches the store recognising fences and refusing to pay on a key it cannot read (`e04b251` does neither), and a compatible rollout.</li></ul></li><li>Known limits: a claim whose release is refused on any ground but an unreadable fence ends uncertain and is followed up by hand; after a release, a writer claiming the same attempt afresh replaces the released claim (its insert then meets the fence; the money stays held); this round's tests never invoke the reversal after a release, and no legacy release or end-to-end completion is claimed.</li><li>The readers still take any non-fence row at the key as an order or booking.</li><li>Deployment on a genuine decision, and its checks; real-browser observation; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery, unchanged: the other Copilot's task ("Organizing Visa meetings and emails") stays stopped, *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference; this work does not duplicate it or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: the payment binding made explicit, twelfth round (2026-10-24, 09:50 UTC onward)

The reviewer's full review at 09:23Z (of `3adf239`, code `563e8a1`) verified both producer corrections of the
eleventh round and the check before paying (28 Shopping and 26 Travel app cases), and found one narrower defect in
both applications: `_paid_for` compared a row's payment record and attempt only where the row named them, so a
correctly keyed, confirmed row naming the payment's approval, reference and cart or trip, whose payment said only
`{simulated: false}`, was recorded as this payment's purchase (independent runs: 59 passed, 5 diagnostic variants
failed per app). This batch (`a6ce4e6`) makes the binding explicit, offline only. Phase-1 acceptance stays bound to
`73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Fixed (both apps) | <ul><li>**`_binding` replaces `_paid_for`** (`payments/fence_producer.py`, shared, byte-identical). A genuine row at the key is this payment's purchase only when every binding is present on both sides — the row, and the payment record, the authority — and equal:<ul><li>the approval;</li><li>the reference, and the cart or trip, as the record kept them for this attempt;</li><li>the rail: `payment.provider`, with `simulated` false, against the record's `provider`;</li><li>the payment record: `payment.references.ledger` against the record's `id`;</li><li>the attempt: `payment.references.attempt` against the claim's attempt;</li><li>the payment's state: `payment.status` `authorized`, the only one any writer here writes. The record's own state is required to be authorized before every stage, as before.</li></ul></li><li>An absent value binds nothing, on either side. No earlier form is accepted. A stale or contradictory description of the payment is refused, not reconciled from the record (the review allowed either). Anything genuine but unbound is `purchase_conflict`, with `binding: {missing, differs}` kept on the claim for follow-up; nothing is recorded, and the money and the row stay as they were.</li><li>The authority checks, the check before paying, and the producer's isolation (`OFFLINE_ONLY`, empty `RELEASE_PROOFS`, no replacement) are unchanged.</li></ul> |
| Tests | <ul><li>Producer, shared `tests/test_fence_producer.py` (71 per app; Travel's generated from Shopping's): thirteen payments that do not bind, each asserting the kept `binding` (only "not simulated", no record, attempt or rail named, simulated unsaid, references not a mapping, no payment, described as not authorized, another rail, record or attempt, the attempt not as text, a simulated payment); a record that kept no reference or cart or trip; the complete success case kept. The accepted late-insert test now authorizes with the record a real checkout or booking keeps (`KEPT`); its assertions are unchanged.</li><li>App, `test_fence_compat.py` (Shopping 30, Travel 28): the producer records as on file the row the application's own checkout or booking — or its recovery — wrote, after that writer's insert landed with every reply lost. This checks the binding against the real writers' rows.</li><li>The reviewer's files (`test_producer_*_092356.py`), run against this tree: 71 + 7 passed per app; all five variants are `purchase_conflict` with finalization `inserting`, the money HELD, the occupant unchanged and nothing sent.</li><li>Negative controls, logged: 14 controls, each file restored byte-identical, with the full original, mutated and restored SHA-256 and each exact mutation in a manifest. They are: an absent value on either side binding as a wildcard, the reviewed defect (each app); what the record did not keep binding as a wildcard; the rail, the payment record, the attempt or the described state not compared; whether the payment was simulated not checked; a value that is not text taken by its printed form; an unbound genuine purchase recorded on file (each app); the bindings not kept on the claim; and the rows the real writers write naming no attempt (each app). Run against the producer, fence-compatibility and output-hygiene tests, each fails its intended tests, 1 to 22. The first run of the "not kept" control deleted the only statement of its block, so nothing was collected; it was corrected to `pass` and run again (14 failures), and both runs are kept.</li><li>Full suites on `a6ce4e6`: Shopping 1,805 passed, 5 failed, 3 skipped; Travel 1,717 passed, 5 failed, 2 skipped. The five failures per app are the known baseline, so neither is green.</li><li>Web: unchanged since `e2890230`; local builds of `a6ce4e6` produce the same bundles, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. Commands and checks: the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Review of this correction.</li><li>Then, before any activation:<ul><li>replacement;</li><li>giving a claim back on a proof where the takeover rule allows it;</li><li>acceptance against Cosmos DB;</li><li>every build that touches the store recognising fences and refusing to pay on a key it cannot read (`e04b251` does neither).</li></ul></li><li>The readers still take any non-fence row at the key as an order or booking.</li><li>Deployment on a genuine decision, and its checks; real-browser observation; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery was assigned by the user to the other Copilot ("Organizing Visa meetings and emails"), which has stopped: its result, reviewed by Codex at 05:34Z and accepted at 06:08Z, is *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference. That does not show that no project or Key-ID exists; the key's project and signer binding are unconfirmed, and this work does not duplicate that assignment or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: producer corrections and a check before paying that fails closed, eleventh round (2026-10-24, 08:50 UTC onward)

The reviewer's full review at 08:20Z (of `aeccab4`, code `14fca8e`) accepted the producer's isolation, the
in-memory TTL correction and four app checks per domain, and found two producer defects in both applications
(32 passed, 2 failed each): a proven fence re-checked was reported proven with the old token after a recovery
had legitimately taken the claim over during the key's read; and a row naming only the payment's approval was
recorded as its order. It asked for both to be fixed, and for the documented gap in the check before paying to
be closed, offline. This batch (`563e8a1`) does that, with offline fixtures only. Phase-1 acceptance stays
bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Fixed and built (both apps) | <ul><li>**Authority after every await** (`payments/fence_producer.py`, shared, byte-identical). After the create and after the key's read, the payment record is read again, and the producer goes on only while it is still one the producer may act on — owner, attempt, authorized, no unsettled reversal, the same key — and the claim is still its own: the same token, `inserting`, `by: fence`, the same attempt, at the stage the call began from (`_authority_refusal`). A proven fence re-checked is reported only after that read. The read needs no write, because a claim's token is never reused. Stages are written conditional on the version read, never over a stage another continuation moved on (`stage_changed`). An unknown outcome hands its token back only while the claim is still the producer's.</li><li>**Only a genuine purchase is one** (`_purchase_identity`, `_paid_for`). A row at the key is a purchase only when it is confirmed, at exactly that key and owner, and names its reference (`orderReference` or `bookingReference`), the cart or trip (`cartId` or `itineraryId`) and the approval. It is this payment's only when it names the record's approval, and the same reference and cart or trip where the record keeps them, was paid on a rail that keeps payment records, and names no other payment record or attempt. Anything else at the key is `purchase_conflict` or the new finished stage `occupant_unrecognized`: no purchase named, nothing recorded as written, the money held.</li><li>**The check before paying fails closed** (`tools/checkout.py`, `tools/booking.py`). On the Visa rail the key is read once, before the rail reads any credential and before the redeem; only "nothing there" goes on. A fence is `order_place_fenced` / `booking_place_fenced` as before; any other record is `*_place_occupied`; a failed read or an answer that is not a record is `*_place_unverified`. Nothing is read again or retried. These count as refused before the redeem (`outcome.py`) and are described for the page (`policy.py`). No refusal says that nothing is charged or that no order exists, and the fenced one no longer says an earlier payment was released. The simulated rail is unchanged, and the insert still refuses a fence that lands after the check, with the money held.</li></ul> |
| Tests | <ul><li>Producer, shared `tests/test_fence_producer.py` (57 per app; Travel's generated from Shopping's). The reviewer's two cases are kept: `…during_its_recheck[after the key is read]` and `…never_recorded_as_one[the approval alone]`. Also covered: a takeover before the key is read; a stage write that loses to a takeover, and one that loses to an unrelated write; two continuations moving the stage on (proven to vanished, creating to proven); an unknown outcome during a takeover; a record moved to another attempt (defensive); seven rows that are not purchases; two rows naming another key or owner; five genuine purchases that are not this payment's; three identity cases with the record a real checkout keeps. The fixture `_order()` now builds the row the writers insert; the tests using it assert what they did before.</li><li>App, `test_fence_compat.py` (Shopping 28, Travel 26):<ul><li>six key states before paying, each with nothing sent, no credential read, the approval kept, nothing recorded, the step settled, the key unchanged and one read;</li><li>ordinary success, with the key read before any credential;</li><li>an earlier held or unknown payment left exactly as it was, the outcome still unknown, then its own refusal as before;</li><li>the simulated rail's first touch of the key still being the insert.</li></ul>The accepted best-effort test was replaced, and the reader inventory lists the new function.</li><li>The reviewer's files, run against this tree: 59 passed in each app.</li><li>Negative controls, logged: 24 controls, each file restored byte-identical — the full original, mutated and restored SHA-256 and each exact mutation are kept in a manifest, so any control can be run again. They are: a proven fence re-checked and reported without reading the claim again (each app); the claim not required after an await; a stage another continuation moved on written over; the record's checks not applied again after an await; an unknown outcome handing back its token unchecked; a stage written unconditionally; a row with no reference or nothing bought taken for a purchase; one not confirmed, or naming another key or owner; a purchase taken as this payment's by its approval alone; the reference and cart or trip the record kept not compared; a row that is not a purchase recorded as this payment's, the reviewed defect (each app); a key that cannot be read letting the payment go ahead (each app); a key holding another record letting it go ahead (each app); the key checked only after the credentials are read (each app); an answer that is not a record taken as empty; the new refusals not counted as before the redeem (each app); a new refusal with no description; and the fenced refusal saying nothing was charged again. Run against the producer, fence-compatibility and output-hygiene tests, each fails its intended tests, 1 to 9.</li><li>Full suites on `563e8a1`: Shopping 1,789 passed, 5 failed, 3 skipped; Travel 1,701 passed, 5 failed, 2 skipped. The five failures per app are the known baseline, so neither is green.</li><li>Web: unchanged since `e2890230`; local builds of `563e8a1` produce the same bundles, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. Commands and checks: the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Review of these corrections.</li><li>Then, before any activation:<ul><li>replacement under its stated contract;</li><li>giving a claim back on a proof where the takeover rule allows it;</li><li>acceptance against Cosmos DB: single write region, `ttl` -1, create and 409, lost replies, `If-Match` deletes, a real restart;</li><li>every build that touches the store recognising fences and refusing to pay on a key it cannot read (`e04b251` does neither).</li></ul>The readers still take any row at the key that is not a fence as an order or booking; only the producer requires a genuine purchase.</li><li>Deployment on a genuine decision, and its checks; real-browser observation; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery was assigned by the user to the other Copilot ("Organizing Visa meetings and emails"), which has stopped: its result, reviewed by Codex at 05:34Z and accepted at 06:08Z, is *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference. That does not show that no project or Key-ID exists; the key's project and signer binding are unconfirmed, and this work does not duplicate that assignment or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: the offline fence producer, tenth round (2026-10-24, 07:37 UTC onward)

The reviewer's full review at 07:13Z (of `050d100`, code `4d0ad78`) accepted the fence compatibility within its
offline, disabled-producer scope — 59 independent shared checks, 16 Shopping and 14 Travel app cases — and asked
for a bounded offline producer next, unreachable from the application, with release, replacement and
`RELEASE_PROOFS` kept disabled. This batch (`14fca8e`) builds it, with offline fixtures only. Phase-1
acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Built (both apps) | <ul><li>**`payments/fence_producer.py`** (shared, byte-identical): `start(rail, business_ref, attempt=, take_over=)` and `resume(rail, business_ref, attempt=, token=)`. `start` takes the attempt's finalization claim — fresh, or by taking over exactly the writer's claim named by `take_over` (its token), conditional on the version read; never another producer call's claim (`fence_in_progress`), never a recorded one, never an unknown state — and writes the stage `creating` in the same write (`finalization.fence`). It sends one insert-if-absent create of the fence (`ttl` -1), reads the key once, and records under its own claim: its own fence read back with full provenance at a version is `proven` (proof kept); this payment's order or booking is `purchase_on_file` (claim `recorded`, money held, reversal refused for good); another purchase is `purchase_conflict`; another or malformed fence `fence_mismatch`; a created fence gone before its readback `fence_vanished` — the last three finish with the money held. A lost reply, an unread key, an unanswered write or nothing at the key is `uncertain`: the call returns its token, and whatever claim and stage were stored stay for `resume`. `resume` needs the same token, claim, attempt and key, re-sends the same create (insert-if-absent: never a second fence) or re-checks a proven fence. A claim changed under it records nothing (`claim_changed`). Bounded: one create and one key read per call, and at most three tries of each conditional write (the claim, then the stage) when another write moved the record first.</li><li>**Unreachable and offline only.** It refuses a store reporting `durable` (Cosmos DB) and any rail but the Visa rail; no route, planner, tool, provider flow or scheduler imports it; no setting enables it. It never sends to Visa or the processor, gives no claim back and never reverses. `RELEASE_PROOFS` stays empty, replacement stays unbuilt, and the takeover guard stays: a claim it took over is never given back, even on its own proof.</li><li>**Memory store fidelity.** `MemoryBackend._write` now clears an earlier deadline when a row is rewritten without a positive `ttl` — Cosmos DB reads `ttl` afresh on every write ([time to live](https://learn.microsoft.com/azure/cosmos-db/time-to-live)) — so a row rewritten with `ttl` -1 never expires, as a future replacement needs. The store models no container default, so a row without a positive `ttl` never expires there.</li><li>**Corrections:** `provider.py`'s opening still said a claim was given back after every insert failed and a read found nothing; `ed316ef` and `a683b67` had already stopped that, and the text now says what the code does. `fence.py`'s docstrings name the producer. The R9 control-count label is corrected below.</li></ul> |
| Tests | <ul><li>New shared `tests/test_fence_producer.py` (32 per app; Travel's generated from Shopping's), real producer code against the in-memory store and the Visa rail's fakes, with every connection off the machine refused: a takeover proven by readback, then the taken-over writer's late insert refused; a fresh claim; a lost reply whose fence landed; a lost reply with nothing landed, uncertain three times, then resumed after a restart from the token on the record; a late insert landing before the fence (recorded, money held); another purchase (conflict); five foreign or malformed fences; another owner's partition; a fence gone before readback; six claim-binding refusals; a claim raced between read and write; a claim taken after the fence (nothing recorded); an unanswered claim write, landed and not; four unknown reads or writes, each resumed; a proven fence re-checked and then deleted; offline-only and Visa-only refusals; the producer's proof accepted with the gate opened for the test and still not lifting the legacy refusal; the takeover guard keeping a producer claim; ordinary payment flows making no fence.</li><li>App level (`test_fence_compat.py`, both apps): a producer-made fence on a payment the real checkout or booking left unwritten stops the real insert, the recovery and the void, with no order shown and nothing sent; ordinary checkout or booking, recovery and reversal make no fence; no application module imports or names the producer outside a docstring, and only it and the fence module build fences; a row rewritten with `ttl` -1 keeps no old deadline.</li><li>Negative controls, logged: 17 controls, each file restored byte-identical — any fence at the key taken as proof (each app), absence after a lost create taken as proof, a lost create not read back, a takeover not bound to the token named, a held claim taken without being named, another producer call's claim not protected, a stage recorded under a claim no longer held, any purchase at the key taken as this payment's, an attempt the record is not at, a durable store allowed, the producer's fence allowed to expire, a proven fence not checked again, a vanished fence left uncertain, the in-memory store keeping an old deadline, and an application module importing the producer (each app). Run against the producer and fence-compatibility tests, each fails its intended tests, 1 to 17. Full suites on `14fca8e`: Shopping 1,755 passed, 5 failed, 3 skipped; Travel 1,667 passed, 5 failed, 2 skipped; the five failures per app are the known baseline, so neither is green.</li><li>Web: unchanged since `e2890230`; local builds of `14fca8e` produce the same bundles, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. Commands and checks: the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Review of this producer. Then, before any activation: the check before paying failing closed on an unreadable key (docs/13 (e); today a payment can go ahead and then be held with no order), replacement under its stated contract, giving a claim back (step 4) for the cases the takeover rule allows, acceptance against Cosmos DB — single write region, `ttl` -1, create and 409, lost replies, `If-Match` deletes, a real restart — and every build that touches the store recognising fences (`e04b251` does not).</li><li>Deployment on a genuine decision and its checks; real-browser observation; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery was assigned by the user to the other Copilot ("Organizing Visa meetings and emails"), which has stopped: its result, reviewed by Codex at 05:34Z and accepted at 06:08Z, is *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference. That does not show that no project or Key-ID exists; the key's project and signer binding are unconfirmed, and this work does not duplicate that assignment or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: fence compatibility, ninth round (2026-10-24, 06:30 UTC onward)

The reviewer's full review at 06:08Z (of `f5eee9e`, code `a683b67`) accepted the conservative legacy-release
guard and the closed proof gate within their offline and rollout scope — 43 provider checks and three app cases
per domain — and asked for the fence's compatibility code in both applications next, with the producer,
replacement and `RELEASE_PROOFS` kept disabled. This batch (`4d0ad78`) builds that compatibility, with offline
fixtures only. Phase-1 acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Built (both apps) | <ul><li>**A typed fence** (`payments/fence.py`, shared and byte-identical): `recordType: purchase-fence/1` at an order's or booking's own key, naming the container, purchase, owner, payment attempt and finalization claim token; `ttl` -1, which Cosmos DB never expires whatever the container default (Learn, time to live); no order or booking field and no top-level timestamp. `is_fence` reads broadly (any `purchase-fence` type or fence field, malformed included); `protects_key` also covers a record carrying `fenceLineage`; `purchases()` filters listings; `provenance` returns a complete fence's fields only when they agree with its row.</li><li>**Readers.** Each leaves a fence out: `get_order` / `get_booking`, Shopping's history projection, `outcome.durable_order` / `durable_booking` (turn outcome, reload, receipt lookup, consent guardrail), the cart and trip edit guards, the resume path, the recovery, and the sale events the KPIs count.</li><li>**Writers.** `_insert_order` / `_insert_booking` report `fenced` (never `exists` or `conflict`, and no row); the turn answers `order_fenced` / `booking_fenced` (no receipt, no sale event; a writer that holds a finalization claim leaves it `uncertain`, with the money held). On a rail that keeps payment records, a key holding a fence is refused before the redeem (`order_place_fenced` / `booking_place_fenced`, settled, approval kept, nothing sent); an unreadable key is left to the insert. The recovery returns `{"state": "refused", "reason": "order_fenced"}` (or `booking_fenced`) without claiming. A spent approval meeting a fenced key is told the money is held and needs follow-up.</li><li>**Deletes.** The voids leave a fence and refuse to delete a lineage record, whichever rail paid; Shopping's cleanup of a reversed order leaves both. Those three deletes are conditional on the version read: `store.delete(..., if_match=)` in both backends (Cosmos DB: `etag` + `MatchConditions.IfNotModified`, a 412 raised as `PreconditionFailed`; Learn, `ContainerProxy.delete_item`).</li><li>**The proof verifier.** `provider._release_proof_holds`: kind in `RELEASE_PROOFS` (empty), then `fence.proves_release` against the fence read back now — container, key, owner, attempt, claim token, `_etag`, `ttl` -1 — in the release and again in the reversal, which then reads the key once more and refuses if the fence has gone (`release_unproven`). A fence the purchase's own verified release does not name refuses the reversal as `business_record_fenced`.</li><li>**Not built, deliberately:** the producer; replacing a fence by a later attempt (contract in docs/13); lifting the legacy refusal on any proof. Nothing in the build creates a fence — a test scans for it.</li></ul> |
| Tests | <ul><li>New `tests/test_fence_compat.py` in each app (Shopping 16, Travel 14): every projection with a planted fence; the simulated rail; a late writer of the fenced attempt, in-process and after a restart; an insert meeting a fence between tries; a later attempt refused before paying, and one that meets a fence after paying; the voids with a fence, with lineage records (simulated, paid, neither) and the read-then-delete race; Shopping's reversed-order cleanup with and without lineage; `ttl` -1 surviving ten years while a mortal fence reopens its key; an unreadable key before paying and at the insert; a source-scan inventory of every function naming the container; no production fence builder and an empty `RELEASE_PROOFS`.</li><li>Shared `test_payments.py`: the fence document and its malformed forms; ten proofs that are not borne out (kind alone, no fence, another token, attempt, owner or container, another version, a fence that may expire, an unreadable fence, malformed provenance); a release no longer relied on once its fence is deleted, rewritten, replaced or unreadable; a fence gone between the reversal's two reads; `business_record_fenced` and a lineage record read as an order.</li><li>Changed fixtures: the two stand-in-kind tests now use a real planted fence (a kind alone is no longer accepted); the landing test's fourth case is its own test, since a fence also stops the old writer. Three consent-gate doubles forward the new keyword. Two guardrail descriptions per app were added for the output-hygiene check. No assertion was weakened.</li><li>Negative controls, logged: 33 controls, each file restored byte-identical — a fence never recognised (each app), listings keeping fences, lineage not protecting a key, a fence that may expire, a proof not bound to its version or to `ttl` -1, a proof accepted by its kind alone, a fence read as an empty key, a verified release outliving its fence, and in each app the insert, the check before paying, the recovery, the turn outcome, the void's protection and its conditional delete, the lookup, the edit guard, the resume path and the follow-up wording, plus Shopping's history, its reversed-order cleanup and the store's delete precondition. Each fails its intended tests: 1 to 23 counted raw, which includes the parity test the shared controls also fail, and 1 to 22 without it. Full suites on `4d0ad78`: Shopping 1,720 passed, 5 failed, 3 skipped; Travel 1,632 passed, 5 failed, 2 skipped; the five failures per app are the known baseline, so neither is green.</li><li>Web: unchanged since `e2890230`; local builds of `4d0ad78` produce the same bundles, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`). A refused recovery on a fenced key shows the pages' generic refusal line.</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. Commands and checks: the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Review of this compatibility. Then, as separate work: the producer (offline first), replacement under its stated contract, the single-write-region check and acceptance against Cosmos DB — the conditional delete's Cosmos DB path included.</li><li>Deployment on a genuine decision and its checks; real-browser observation; a Cosmos DB restart test and the newest-record rule against Cosmos DB; the disclosed two-failure redemption case.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table).</li><li>MLE Key-ID recovery was assigned by the user to the other Copilot ("Organizing Visa meetings and emails"), which has stopped: its result, reviewed by Codex at 05:34Z and accepted at 06:08Z, is *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference. That does not show that no project or Key-ID exists; the key's project and signer binding are unconfirmed, and this work does not duplicate that assignment or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: the legacy reversal guard and release proof, eighth round (2026-10-24, 05:20 UTC onward)

The reviewer's full review at 05:07Z (of `cfdd400`, code `11ffe70`) verified the cancellation, decline,
protected-completion and documentation corrections within their offline scopes, and did not accept runbook
`f531e80a…d5bd` as a deployed Visa demo. It confirmed from the source one remaining code task: the reversal
released a purchase from before order writers took claims once a read found its order or booking absent,
although that build's writer takes no claim and can still land it. This batch (`a683b67`) adds the
conservative guard and the verifying half of the release mechanism, and designs the mechanism itself, with
offline fixtures only. Phase-1 acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md#releasing-an-authorization-after-an-ambiguous-write).

| Work | Status |
| --- | --- |
| Fixed (both apps; the shared payments package) | <ul><li>**Attempt-bound provenance.** `ledger.claim` stamps each attempt in the same conditional write that creates it, before anything is sent: `writerFence = {protocol: "claim-before-insert/1", attempt, claimId}`. A reopen stamps the new attempt; `history` keeps each earlier attempt's stamp. Nothing else writes it — not a finalization claim, a release, a read, a reconciliation, a restart or the passing of time.</li><li>**The legacy reversal guard.** Once the order or booking is read absent, `reverse` releases only if every attempt from the first carries its own stamp (`ledger.unfenced_writers`); otherwise `{"reversed": false, "reason": "legacy_writer_unfenced", "unfenced": "current_attempt" \| "earlier_attempt" \| "history_incomplete"}`, before the processor's credentials are read and before any step is written or sent. A row on file still reports `order_recorded`, an unreadable one `business_record_unverified`. A claim for the current attempt in a state this build does not know now keeps the money held. The stamp vouches for the writers of the build that made the attempt; it cannot stop a build from before the protocol acting on a newer record, so the Visa rail must never be enabled on such a build (none has been).</li><li>**The verifying half of the release mechanism.** `finish_finalization(outcome="absent")` gives a claim back only with a `proof` of a kind this build produces (`provider.RELEASE_PROOFS`, empty: nothing produces one yet); otherwise it records `uncertain` with `absentKept: "release_unproven"`. `reverse` checks a release's proof again against `RELEASE_PROOFS` (`release_unproven`), so a release written by hand, or by `1a25adc` or `9dfa484` (which gave a claim back on a read that found nothing), is not relied on. This build's own flows move no money differently: since `ed316ef` no production writer asserts `absent`.</li><li>**Designed, not built** (docs/13): the fenced-key release. A fence created insert-if-absent under the order's own key proves that no create of it can land afterwards — an older build's included — and the claim is then given back with that proof. First (a) readers ignore fences, (b) nothing deletes one (both consent guardrails' voids, `planner._void_order` and `planner._void_booking`, would today), (c) writers recognise them; then the producer. Preconditions: one write region (Learn: with multiple write regions, insert conflicts resolve by the conflict policy, last writer wins by default), no `ttl` on fences, and Cosmos DB acceptance. REJECTED: deciding after a delay or more reads; a slot document in a transactional batch (it cannot stop an older writer); reading store errors as "not applied". The tombstone rejected earlier as an interim fix is this design.</li></ul> |
| Tests | <ul><li>Shared `test_payments.py`, both apps: an old writer's insert landing just after the reversal reads the order absent — with nothing else, a month later, after a restart (a new provider) and after a claim taken on the old attempt and given back with a stand-in proof — each refused `legacy_writer_unfenced` with no processor or MCP send, no credential read and the payment record's `_etag` unchanged; the landed order is then `order_recorded`. Every attempt must carry its own stamp (an earlier attempt without one, a history missing an attempt, a stamp naming another attempt or claim, a stamp naming no attempt on a record whose attempt is no number, an unknown protocol). The stamp is written by the creating write and by nothing else. An `absent` without a produced proof (none, an unproduced kind, an empty kind) gives nothing back; a release an earlier build wrote without proof is not relied on; a release proof is kept, checked again, and never lifts the legacy refusal (a kind registered for that test only; nothing is released by it); unknown claim states keep the money held.</li><li>App level, both domains: a legacy payment whose order (Shopping) or booking (Travel) lands after the absent read is refused with nothing sent, and the recovery finds the late row and writes nothing twice. The two legacy fixtures now also drop the stamp, as such a build wrote them.</li><li>Changed fixtures: the two that released on a hand-written `absent` were rewritten — one now asserts it releases nothing; the other moves the record to attempt 2 directly to test the attempt binding, with no reversal — and the protocol success fixture asserts the stamp it relies on. No assertion was weakened.</li><li>Negative controls, logged, each file restored byte-identical: the guard disabled (each app), the first attempt not stamped (each app), a reopen not stamped, `absent` releasing without proof, a release's proof not checked again, earlier attempts not checked, the stamp not bound to its claim, a stamp that need not name a whole attempt, the guard checked after credentials are read, and unknown claim states treated as none. Each fails its intended tests (1 to 14 per control; the parity test fails too whenever one copy is changed).</li><li>Affected files on the tested tree: 442 in each app (payments, and payment checkout or booking). Full suites on `a683b67`: Shopping 1,687 passed, 5 failed, 3 skipped; Travel 1,601 passed, 5 failed, 2 skipped. The five failures per app are the known baseline; neither suite is green.</li><li>Web: unchanged since `e2890230`; local builds of `a683b67` produce the same bundles, `index-yRwxsLFQ.js` (SHA-256 `7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`). The UI checks were not re-run (Shopping 167/128, Travel 194/128 stand).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. The commands for a genuine decision, and the browser checks that must follow, are in the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Deployment on a genuine decision, then served-bundle comparison, the Trust row, one advice-only question per hosted agent and the runbook's browser checks; real-browser observation of the payment controls; a Cosmos DB restart test, and the newest-record rule against Cosmos DB.</li><li>The fenced-key release itself: steps (a)–(c), then the producer, after checking its single-write-region precondition, and its acceptance against Cosmos DB. Until it exists, an authorization whose purchase predates claims, or whose order write was ambiguous, stays held unless released outside the application.</li><li>Our engineering that waits on a contract that may not be invented (docs/13's table): reading an issued credential, the ceremony verifier, the ceremony in the browser, reporting a reversal, pinning tool schemas, changing an instruction. Also open: the two-failure case a redemption's best-effort closing record leaves after a payment that did not complete (docs/13 limits).</li><li>MLE Key-ID recovery was assigned by the user to the other Copilot ("Organizing Visa meetings and emails"), which has stopped: its result, reviewed by Codex at 05:34Z and accepted at 06:08Z, is *not recovered*, pending authoritative access to the intended account and project or an assigned MLE reference. That does not show that no project or Key-ID exists; the key's project and signer binding are unconfirmed, and this work does not duplicate that assignment or treat sample FIDO blobs as assurance. Then the four follow-ups in the final list the user sends: signer registration, Appendices B and C with the minimum discovery-token claims, the enrollment error reported on 7 October, and VIC-to-Smartpay compatibility under the existing processor case.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: a closed approval stays closed, seventh round (2026-10-24, 02:46 UTC onward)

The reviewer's full review at 02:26Z (of `51157fc`, code `e2890230`) verified the evidence-order, bounded
report history, ordinary hold-reference, restore-race and banner fixes, both UI baselines and builds, and
withheld Visa acceptance and runbook `de51ea58…7d6f`. It reproduced one local quote-lifecycle defect and
asked for three wording corrections. This batch (`d15125e`, `f2427e5`, then `11ffe70`) addresses them, the three findings of Codex's 03:35Z hourly review and the one of its 04:36Z hourly review, with offline fixtures only.
Phase-1 acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md).

| Work | Status |
| --- | --- |
| Fixed (both apps) | <ul><li>**A withdrawn re-quote no longer brings back the quote it replaced.** Reproduced: quote → a re-quote whose sweep of the first quote failed → the shopper's "no" (which deleted the re-quote) → reload restored the first quote and its reference; a bare "yes" would then have redeemed it. Now the newest record for the cart or itinerary decides whether an approval is waiting (`payments.current_hold` / `hold_is_current`, shared and byte-identical), for every reader: the reload card, the assurance intake (raw id and reference), live routing and the specialist's context, the offline bare-yes gate, and `confirm_checkout` / `confirm_booking`, which refuse any other hold (`confirmation_superseded`). The decision is kept: Shopping's `cancel_checkout` writes a closing record (`policy.closing_document`, `closedBy: withdrawal`; one per cart and conversation, kept until the latest expiry of the holds it closes) before deleting the hold, and fails closed if it cannot; Travel's offline decline now writes a closing record first and then marks every open hold of the trip (Travel's live agent still has no decline tool, as before: there a hold stays open until it expires); the re-quote sweep deletes only open holds. A withdrawal that finds the hold already gone says it may have just been used, not "Nothing was ordered". A hold older than the caller's twenty newest records is not current. REJECTED: withdrawing by marking the hold itself in Shopping, because redemption takes the hold with an unconditional delete and a status write could lose a race to it; the withdrawal keeps the same one-winner delete and adds a separate record.</li><li>**Found by our own review before commit: the same mechanism after a redemption.** Redeeming deletes the hold it redeems, so with the sweep failed, ordering or booking on the re-quote — or a payment declined after the redeem — left the first quote as the newest record. Live routing and the specialist's context offered it; Shopping's withdrawal then said "Nothing was ordered"; Travel's offline bare "yes" spent it (only the derived booking id stopped a second booking) and its "no" said "Nothing booked"; after a declined payment a reload restored it. Now `confirm_checkout` / `confirm_booking` write a closing record (`closedBy: redemption`) just after the redeem, whatever the payment then does; an ordered cart or booked trip offers no approval to routing, the specialist's context, the offline planner or a withdrawal; and Travel's `confirm_booking` answers a trip already booked from its booking row before reading any hold, as Shopping already did for an ordered cart: the approval that bought it gets its original answer again, any other is `already_booked`, naming the booking, and nothing is spent (a "booked" label with no booking row — a void still putting the trip back — falls through to the checks as before). `confirmation_superseded` now says the approval was replaced, withdrawn or declined, or already used, and that this request ordered or booked nothing. REJECTED: writing the redemption's closing record before the redeem and failing closed. On a real rail the cart records the payment attempt just before the redeem: a closing write failing after that note would leave an attempt on record that never ran, which reads as a payment of unknown outcome, and writing it before the note would close the approval that a failed note says still stands. After the redeem it is best-effort and costs no order or booking; disclosed instead (docs/13 limits): after a payment that did not complete, losing both the re-quote's sweep and this write lets the earlier quote be offered again until it expires.</li><li>**Found by Codex's 03:35Z hourly review, on snapshots of this work in progress, and still in `d15125e`; fixed in `f2427e5`.** (1) Shopping's `cancel_checkout(confirmation_id=…)` fell back to the current cart when the name was not this conversation's open approval, and withdrew that approval instead. Now a name acts only on the newest record for its cart in this conversation, unexpired (`current_hold` with the session); any other — none, another conversation's, replaced or expired — writes and deletes nothing and says so. Omitting the name is unchanged. (2) The redemption's closing record was awaited between the redeem and `run_to_completion`, so a turn cancelled during that write left the approval spent and nothing started. It is now the first step inside the protected unit, in both apps. (3) Travel's offline decline swallowed a failed mark on the newest hold and still reported the decline honoured; a reload then showed the approval and a bare "yes" booked it. It now writes a closing record first and reports the decline honoured only once that record or the newest hold's declined mark is confirmed written; otherwise it says the decline may not have been recorded and records no `confirmation_declined`. Its fixture for the ordered-cart withdrawal message, already corrected in `d15125e`'s source, passes.</li><li>**Found by the 04:36Z hourly review, on `f2427e5`'s source; fixed in `11ffe70`.** Travel's decline read the trip's holds through a helper that turned a store failure into an empty list, so "no" was reported honoured with nothing written; a reload then showed the approval and a bare "yes" booked it. The read now raises, and the decline reports that it could not confirm the withdrawal, recording no `confirmation_declined`; a later "yes", after that answer, approves the approval the reload still shows. The same review verified the other 03:35Z fixes on that source (Shopping: 15 focused checks; Travel: 20 of 21, the 21st being this case).</li><li>**Wording.** The handoff no longer says the raw hold id never leaves the process (the live model is given it; its reply is not redacted). docs/13 marks its earlier no-key-needed paragraph historical (our signer is prepared) and says the user sends the final Visa list, summarized as it now stands: four follow-ups, after recovering the assigned MLE Key-ID from the team's existing setup, which is ours; the private requirements entry and talk track say the same.</li></ul> |
| Tests | <ul><li>Reviewer harnesses, unmodified except for their path to this repository (`test_hold_review_*_022650.py`, kept in task-owned files): Shopping 3/3 for their selection, including the withdrawn-requote route test that failed at their final assertion; Travel 2/2. Their excluded diagnostics also pass now (information only). With the withdrawal's closing record disabled, their route test fails again at that assertion.</li><li>New, both apps: the shared newest-record and intake tests; the review's route sequence (and, in Travel, the variant where the decline's marking of the first quote fails), each followed by a bare "yes" that orders or books nothing; ordinary withdrawal across a reload; another conversation's approval untouched; the sweep keeping the closing record or declined hold; live routing offering only the current hold; and, at the confirm step, a replaced quote and a withdrawn approval's surviving quote both refused while the current one redeems. Shopping also checks a withdrawal that loses the hold to another step.</li><li>New for the redemption, both apps: an order or booking on a re-quote whose sweep failed leaves no approval for the reload, a "no" or a bare "yes", and nothing is withdrawn, marked or spent; the same with the closing write failing, through routing, the specialist's context, the offline planner, Shopping's withdrawal ("already ordered as …") and, in Travel, the decline wording and a stale confirm (`already_booked`, naming the booking); a payment declined after the redeem leaves no approval on a reload, the first quote is refused (`confirmation_superseded`) and not spent, a bare "yes" pays nothing, and a fresh quote is approved as usual.</li><li>New for the 03:35Z findings: a Shopping name that is missing, another conversation's, replaced or expired withdraws nothing and writes nothing, while naming the open approval withdraws it; a turn cancelled while the redemption's closing record is being written still places the order (Shopping) or makes the booking (Travel), with the write inside the protected unit; and Travel's decline with the closing write written, failing, or landing and then reporting a failure, each with and without the newest hold's mark failing, is called honoured exactly when an authoritative write is confirmed, and a reload and a bare "yes" then book nothing. Codex's 03:35Z fixtures, copied with only their path lines changed: Shopping hold review 8/8, consent 3/3, payments 6/6, late guards 3/3, late edges 6/6; Travel 13/13 and 13/13.</li><li>New for the 04:36Z finding: a decline whose holds cannot be read is not said to be honoured, and the reload shows the approval still waiting. Codex's 04:36Z fixtures, copied with only their path lines changed: Travel 22/22, Shopping edges 6/6 and owner guards 9/9. Its control (NC-AA: the swallowed read restored) fails that test.</li><li>Two existing tests changed with the redemption's closing record, without weakening their assertions: the two-token race now holds both callers at the redeem as well as at the order or booking write — a redeem's closing record otherwise stops the second caller before the race the test exists for, which is the sequential case the replay test covers — and asserts that both callers met at each; Shopping's consent-gate `_quote` helper counts only open holds, as its own message says, because an order in another conversation leaves a closing record. One test of ours changed its expectation, because it had pinned the defect: naming another conversation's hold now withdraws nothing, rather than this conversation's approval.</li><li>Negative controls, each piece disabled in turn: newest-open instead of newest record, currentness ignoring closed records, the raw-id intake path, the withdrawal's closing record, the confirm checks, the offline gates, the reload readers, the sweep and live routing; then the redemption's closing record, the ordered or booked check in routing, the specialist's context, Shopping's withdrawal and Travel's offline planner, Travel's decline wording and Travel's early booked check. Each fails its tests in the app it applies to, at the intended assertion; every file restored byte-identical. On `f2427e5` the controls were run again and logged, 24 in all: the core rule, the withdrawal's and the redemption's closing records, the confirm checks, the ordered and booked checks, the sweep, and the 03:35Z fixes — the explicit-name fallback, the closing write outside the protected unit, a decline called honoured though unrecorded, and a decline without its closing record. Each failed its intended tests, one to six per control, and every file was restored byte-identical.</li><li>Full suites on `d15125e`: Shopping 1,664 passed, 5 failed, 3 skipped; Travel 1,576 passed, 5 failed, 2 skipped. On `f2427e5`: Shopping 1,668 passed, 5 failed, 3 skipped; Travel 1,581 passed, 5 failed, 2 skipped. On `11ffe70`: Travel 1,582 passed, 5 failed, 2 skipped; Shopping unchanged since `f2427e5`. The five failures per app are the known baseline; neither suite is green.</li><li>Web: unchanged since `e2890230`, so the bundles and the Node + happy-dom checks (Shopping 167/128, Travel 194/128) are the reviewed ones; rebuilt from `f2427e5` and unchanged at `11ffe70`, byte-identical: `index-yRwxsLFQ.js` (`7ba1baa7…ce13`) and `index-De6v3dxm.js` (`153b3662…50c6`).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. The commands for a genuine decision, and the browser checks that must follow, are in the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Deployment on a genuine decision, then served-bundle comparison, the Trust row, one advice-only question per hosted agent and the runbook's browser checks; real-browser observation of the payment controls; a Cosmos DB restart test, and the newest-record rule against Cosmos DB.</li><li>Our engineering, each waiting on a contract that may not be invented (docs/13's table): reading an issued credential, the ceremony verifier, the ceremony in the browser, reporting a reversal, pinning tool schemas, changing an instruction. Independent of Visa: a fence for pre-claim legacy writers, a proof-producing release after an ambiguous write, and the two-failure case a redemption's best-effort closing record leaves after a payment that did not complete (docs/13 limits).</li><li>Ours first: recovering the assigned MLE Key-ID and project references from the team's existing setup. Then the four follow-ups in the final list the user sends: signer registration for our public key and that Key-ID, Appendices B and C with the minimum discovery-token claims, the enrollment error a teammate reported on 7 October, and VIC-to-Smartpay compatibility under the existing processor case.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: evidence order, bounded report history and the hold reference, sixth round (2026-10-24, 00:45 UTC onward)

*As delivered, with two statements corrected in place at the reviewer's request (the raw hold id's exposure through the live model). The 02:26Z review found that withdrawing a re-quote whose sweep had failed restored the quote it replaced; corrected in the latest continuation.*

The reviewer's full review at 00:29Z (of `15efa84`, code `4f18f13`) verified the fifth-round
fixes, both baselines (Shopping 1,642/5/3 and Travel 1,555/5/2; web 163 + 110 and 190 + 110),
typechecks, builds and the original receipt-ordering reproductions, and withheld Visa acceptance
and runbook `1d388b75…3aec`. It reproduced a stale-response path and a hidden report in both apps,
two docs claims, and assigned the hold-reference plumbing. This batch (`e289023`) addresses them
with offline fixtures only. Phase-1 acceptance stays bound to `73f753a` and runbook
`a7c81829…3a7c`. Details: [docs/13](13-visa-prerequisites.md).

| Work | Status |
| --- | --- |
| Fixed (both apps) | <ul><li>**Evidence order across receipts.** A read asked for before the newest read that carried evidence of the same purchase's payment — a payment record or a receipt — is not taken: not its payment, receipt or cart/itinerary, even when the newer read carried a payment record and no receipt (`takeEvidence`). A receipt learned before a newer record of the same purchase no longer decides the pause or the report, and shows its money as that record says (`followUpFor` `receiptAt`, `receiptShown`; the evidence file keeps the receipt as received). A newer receipt or decline is still taken; reads about another cart or itinerary, and reads with no payment evidence, order nothing.</li><li>**Bounded report history.** At most ten attempts listed — the current one, then unresolved ones (oldest first), then settled ones (newest first) — with counts over every attempt: `reports_owed`, `reports_in_progress`, `reports_uncertain`, `reports_blocked`, `reports_total`, `reports_omitted`. Both UIs say what else stands beside an eligible report (*Another attempt's report may already have reached Visa … sending the owed report does not settle it*).</li><li>**Hold reference.** `pending_confirmation.hold_reference`, `hold-` plus 32 hex of SHA-256 over the hold id, on the asking turn (only when the stored hold's issue and expiry match the turn's event) and on session reads, for the owner's own conversation; passed to the cancellation control. The intake resolves it only among the caller's 20 newest holds in that conversation and only for the newest hold on its cart or itinerary, then checks it as an id. REJECTED: giving the page the hold id, which the output-hygiene and gate tests keep out of the turn result, the session read, the trace and the activity feed, offline; the page needs only a name. The live model is still given the raw id in its tool result and its reply is not redacted, so a live reply can contain it. With no ceremony the control still sends nothing.</li><li>**Found by our code review, fixed:** a status check that outran the restore read was recorded as the newest evidence but, with nothing on screen yet, set nothing up, so the older restore read then put its stale cart on screen without the receipt — in one variant offering a new checkout over a cart the check had found ordered; the newest read now sets the page up (`setUpFrom`) and an older restore read sets up nothing. And the compact receipt banner still showed the older receipt's money beside the newer record; it now reads as the card does.</li><li>**Docs.** docs/13 no longer promises one entry per attempt; the runbook names the wait before *New conversation* and the trust test as a change on every rail, the simulated one included, and requires a browser check of it.</li></ul> |
| Tests | <ul><li>Reviewer fixtures, unmodified, in each app's untracked `web/review-cache`: adoption 5/6, with scenario 1 at 4/4 (from 1/4); the remaining failure is the approval-marker assertion they ruled diagnostic: an older read finding the order on file releases the tab's approval record, while the newer record keeps the payment paused. Ordering 9/9. Their projection counterexamples (28, run with the app's pytest config and ROOT pointed at this repo) pass, including the bounded case.</li><li>Backend: shared `test_payments.py` (intake by reference: owner, conversation, expiry, replacement, unknown, a malformed issue time; three bounded-history tests; projection keys) and four gate tests per app (the reference on the asking turn and the reload, and the raw id in neither response; neither in the offline reply, telemetry, the trace or the activity feed — offline tests, not a guarantee about a live model's reply; another user or conversation gets nothing; a new quote names only the new hold; an unreadable or mismatched read-back leaves the card unnamed).</li><li>Negative controls, each fix disabled in turn: replacement binding, same-turn naming and the bounded list each fail their tests (the reviewer's bounded case included); in each app's web checks, intake precedence, receipt precedence, the receipt's money display, the banner, the counts, the reference reaching the control and the check setting the page up each fail theirs, and undoing both halves of the race fix reproduces the reviewed regression (no receipt; checkout offered over the ordered cart).</li><li>Previous round's reviewer fixtures rerun: counterexamples 11/12 (the superseded stale-server case) and refresh 8/8 in both apps, as before.</li><li>Full suites on `e289023`: Shopping 1,650 passed, 5 failed, 3 skipped; Travel 1,563 passed, 5 failed, 2 skipped. The five failures per app are the known baseline; neither suite is green.</li><li>Web (Node + happy-dom DOM tests against a scripted server, not a browser): Shopping console 167, app 128; Travel 194, 128. Builds succeed: `index-yRwxsLFQ.js` (Shopping) and `index-De6v3dxm.js` (Travel).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round, and the two approval-blocked requests of 20:41:43.763Z and 20:43:12.720Z were not retried. The commands for a genuine decision, and the browser checks that must follow, are in the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Deployment on a genuine decision, then served-bundle comparison, the Trust row, one advice-only question per hosted agent and the runbook's browser checks (the restore wait, X1, S1/T1); real-browser observation of the payment controls; a Cosmos DB restart test.</li><li>Our engineering, each waiting on a contract that may not be invented (docs/13's table): reading an issued credential (an observed `get-transaction-credentials` answer), the ceremony verifier (an observed result), the ceremony in the browser (Visa's browser integration), reporting a reversal (what `confirmations` expects for one), pinning tool schemas (discovery), changing an instruction (its schema). Independent of Visa: a fence for pre-claim legacy writers, a proof-producing release after an ambiguous write.</li><li>Provider items: the VIC project and its MLE Key-ID, signer registration, ICC/VPP settings, Appendices B and C with the minimal discovery claims, a VIC-issued credential through Smartpay.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: payment pause, report status and report answers, fifth round (2026-10-23, 23:00 UTC onward)

*As delivered; the 00:29Z review found an older receipt could still outrank a newer payment-only read, a bounded report list hiding an uncertain attempt, docs promising one entry per attempt and calling the simulated rail unaffected, and the hold-reference plumbing still open. Corrected in the latest continuation.*

The reviewer's full review at 22:34Z (of `6419b2e`, code `ed316ef`) kept the 24 recovery, 8
reconciliation and 9 reporting checks and the corrected receipt refresh, and withheld Visa
acceptance and runbook `82406804…ab47`. It reproduced five UI findings in both apps (Node +
happy-dom, scripted server) and found the owner-scoped report status missing from the backend.
This batch (`4f18f13`) fixes them with offline fixtures only and corrects the docs. Phase-1
acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md).

| Work | Status |
| --- | --- |
| Fixed (both apps) | <ul><li>**F1, the pause.** A payment the server reports held with nothing written, or unresolved, pauses the page whether or not the tab saw the approval: composer and send, **New conversation** (refused; no `DELETE`, same session), add/book/checkout, the approval, starters and the trust test. Completed receipts held as they should be never pause. Recovery, the owed report and a read-only status re-read stay available, each naming exactly that cart or itinerary.</li><li>**F5/F6, evidence order.** Reads and turns are ordered on one page sequence: a read with no payment record keeps the known one; a record of the same purchase read after a turn supersedes its refusal (a decline lifts the pause); a record about another cart or itinerary, or an older read answering late, settles nothing.</li><li>**F2, report answers.** Read by the report state: no reason with `report_unknown`/`report_tool_error`, and a lost or unreadable answer, say *may have reached Visa*; never "nothing was sent". The report is offered again only on a record read after that answer saying it never left.</li><li>**F3, report status.** `payments.report_status`: per attempt (current and earlier), `pending`/`in_progress`/`uncertain`/`blocked`/`reported`/`none`, from the same `undeliverable` decision the delivery makes again at send time; on the session's payment and every real-rail receipt, with `reference`; never inputs, codes, steps or the record; reversal-report debt named apart. Owed-report controls after held payments, paid receipts and declines.</li><li>**Found by our code review, fixed:** *New conversation* during the restore read, or after the page stopped waiting for it, deleted the conversation before the read reported the held payment — it now waits for the read (as does the trust test); and a read answering after a newer one replaced the newer receipt — reads are now merged only if asked for after what is shown.</li></ul> |
| Tests | <ul><li>Reviewer fixtures, unmodified, in each app's untracked `web/review-cache`: counterexamples 11/12, refresh 8/8 (0/12 and 3/8 before the fixes). The one failure is their stale-server F4 fixture, which they ruled superseded: the server keeps saying "held, no order", and the page keeps that authoritative read.</li><li>Backend: 19 new report-status tests (shared `test_payments.py`, including malformed records) and 3 session-level tests per app (paid receipt, decline, earlier attempt, owner isolation, no input leakage).</li><li>Full suites: Shopping 1,642 passed, 5 failed, 3 skipped; Travel 1,555 passed, 5 failed, 2 skipped. The five failures per app are the known baseline; the contamination hits are the same pre-existing ones. Neither suite is green.</li><li>Web (Node + happy-dom DOM tests against a scripted server, not a browser): Shopping console 163, app 110; Travel 190, 110. With the two code-review fixes disabled, exactly their 8 checks fail in each app. Builds succeed.</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** No deployment was requested in this round. The commands for a genuine decision are in the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current). |
| Not done | <ul><li>Deployment on a genuine decision, then served-bundle comparison, the Trust row and one advice-only question per hosted agent; real-browser observation of the new controls; a Cosmos DB restart test.</li><li>Our engineering, each waiting on a contract that may not be invented (docs/13's table): reading an issued credential (an observed `get-transaction-credentials` answer), the ceremony verifier (an observed result), the ceremony in the browser (Visa's browser integration), reporting a reversal (what `confirmations` expects for one), pinning tool schemas (discovery), changing an instruction (its schema). Independent of Visa: giving the page its own hold id for cancellation, a fence for pre-claim legacy writers, a proof-producing release after an ambiguous write.</li><li>Provider items: the VIC project and its MLE Key-ID, signer registration, ICC/VPP settings, Appendices B and C with the minimal discovery claims, a VIC-issued credential through Smartpay.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: Visa payment-lifecycle corrections, fourth round, and the follow-up UI (2026-10-23, 21:15–22:30 UTC)

*As delivered; the 22:34Z review found its UI incomplete — no pause over a server-reported payment, report answers misread, no owed-report control after receipts or declines — and its claim that no remaining engineering could be built overstated. Corrected in the latest continuation.*

The reviewer's full review at 20:56Z (of `f70321e`, code `9dfa484`) verified nine provider
checks, the live-predecessor finalization fix and late-finish attempt binding, and kept them.
It withheld Visa acceptance and runbook `e303b715…46ee`, reproduced three defects in both apps,
and did not accept the disclosed late-write window as durable. This batch (`ed316ef`) fixes
them with offline fixtures only, builds the manual follow-up UI, and corrects the docs.
Phase-1 acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md), including its
[limits](13-visa-prerequisites.md#limits-of-what-the-tests-show).

| Work | Status |
| --- | --- |
| Fixed | <ul><li>**Every status location is checked.** The record's own status, `applicationInformation.status` and each application's: an `ics_auth` application with success codes whose status says `REVERSED` or `CAPTURED` stays unresolved.</li><li>**A reversal reads the order first** when no finalization for the current attempt says it is absent (legacy record, released claim): one on file refuses (`order_recorded`), one that cannot be read refuses (`business_record_unverified`).</li><li>**Existing receipts read the payment's own record** — recovery, a repeated confirmation, a reloaded page, a turn's read-back — on rails that keep one: reversed or unresolved payments are reported as such (`payment_reversed`, `payment_unresolved`), never as committed and paid. Neither record is rewritten.</li><li>**An absent payment record keeps a spent approval unresolved.** Before redeeming on such a rail the cart or itinerary records the attempt (else nothing is redeemed: `payment_not_started`); an absent or unreadable record then answers `payment_previous_attempt_unresolved`, and the turn outcome and session restore read unknown.</li><li>**An ambiguous write never releases.** An insert that raised and read absent keeps the claim `uncertain` for checkout, booking and recovery; `finish_finalization("absent")` now needs durable proof. REJECTED: a tombstone fence in the orders/bookings container (every reader would need to ignore it, and a retried purchase reuses the id). Cost: such an authorization cannot be released by the app at all.</li></ul> |
| UI (both apps) | A payment follow-up panel for held or unresolved payments, on rails that keep records only: one-request controls for `POST /api/payments/recover` and, when held, `POST /api/payments/report`; answers by name; settled actions withdrawn; checkout/booking request withheld; the follow-up survives later turns until the server's record settles it (found by code review, fixed, with a negative control). A fail-closed cancellation control that sends nothing without a Visa ceremony result and the hold's id; this build has neither |
| Tests | <ul><li>The reviewer's 20:56Z files, adapted only to the live tree: provider 9/9, reconciliation 8/8, recovery 13/14 per app. The one failure per app is their earlier case `test_reversal_completed_during_recovery_does_not_create_paid_order`/`…_booking`, whose setup asserts a reversal succeeds after an ambiguous write and an absent read — exactly the release the 20:56Z review ruled out.</li><li>Full suites on `ed316ef`: Shopping 1,620 passed, 5 failed, 3 skipped; Travel 1,533 passed, 5 failed, 2 skipped; the five per app are the known baseline. Neither suite is green.</li><li>Web: Shopping 137 + 77, Travel 164 + 77 (happy-dom, scripted server).</li></ul> |
| Deployment | **Not deployed; `e04b251` remains the last verified publication.** Two existing-target requests (from `1a25adc`) were denied at 20:41:43.763Z and 20:43:12.720Z because the required approval could not be requested — not a rejection, not an Azure error — and were not retried. The commands for a genuine decision are in the runbook's [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current); local bundles `index-DinLOPp0.js`, `index-CIbS8kdg.js` |
| Not done | <ul><li>A deployment decision on `ed316ef`, then the bounded Trust check and one advice-only question per hosted agent.</li><li>Any Visa MCP operation: discovery is blocked locally before any request (no MLE Key-ID).</li><li>Our engineering, none finishable from supplied material without inventing a format, schema or assurance: reading an issued credential, the ceremony verifier, running Visa's ceremony in the browser, reporting a reversal, pinning tool schemas (which also gates owed-report delivery), changing an instruction.</li><li>Provider items: the VIC project and its MLE Key-ID, signer registration, ICC/VPP settings, Appendices B and C with the minimal discovery claims, a VIC-issued credential through Smartpay.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: Visa payment-lifecycle residuals, third round (2026-10-23, night)

The reviewer's full review at 19:08Z (of `e04b251`/`b620d17`) verified progress: cancellation
exclusivity, ordinary unknown repeats, exact purchase recovery, historical reports on ordinary
paths, readiness attribution, both API/web deployments, the hosted Shopping 17 and Travel 21
advice-only answers, and the current Trust rendering. It withheld Visa acceptance and runbook
`0ff3c89e…0d18`, and reproduced five residuals offline. This batch fixes them in both apps,
with offline fixtures only, corrects the runbook's attribution and recovery rows, and replaces
unsupported lifecycle guarantees in docs/13 with verified status and its limits. Phase-1
acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md), including
[Limits of what the tests show](13-visa-prerequisites.md#limits-of-what-the-tests-show).

| Work | Status |
| --- | --- |
| Fixed | <ul><li>**One report acquisition, at exact versions.** Every payment-record write is conditional on the version its writer holds, and the writer keeps only the version its own write returned (matched by a per-write id), never one read back later. Inline, manual and earlier-attempt reports share one acquisition; the step is recorded on that version before anything is sent; an overtaken actor sends nothing and gives back only its own acquisition.</li><li>**Writing the order and releasing its authorization exclude each other.** Checkout, booking and recovery claim finalization on the payment record (conditional, bound to the attempt that paid, refused once any reversal step exists); the reversal refuses while a claim is held or the order is recorded. *Overstated, per the 20:56Z review: a legacy order with no finalization could still be reversed, and a claim was given back after inserts that raised; both corrected in the latest continuation.*</li><li>**A held payment is described as held.** One with no stored order (legacy) answers `payment_previous_attempt_authorized` with `payment_recoverable` false and follow-up wording, never "request checkout again". A failure reading or creating the record at the claim answers unknown/possibly held, with nothing sent.</li><li>**Reconciliation needs consistent success.** `rCode`, reason code and reply flag must all say success where present, and every record of the matched transaction must agree (`conflicting_records`).</li><li>**A failed write publishes nothing** (copy-on-write); a report step that landed with its answer lost is closed, by its own client reference, as never sent.</li></ul> |
| Found by code review, fixed | <ul><li>A claim taken over from a writer still inserting could be given back on "absent", so a reversal and that writer's order could both land. A taken-over claim is never given back now, and a late "recorded" is bound to its attempt and never written onto another attempt or one under way.</li><li>A late report give-back was written onto a new attempt under way, leaving that record in flight for good. Nothing is written onto an attempt under way now.</li><li>Both have regression tests that fail on the pre-fix logic (negative control run).</li></ul> |
| Wording | A refusal after an authorization says "released" only when the payment record shows the reversal, and otherwise that funds may be held. New guardrail descriptions: `order_not_finalized`, `booking_not_finalized`. `9dfa484`: an earlier authorized payment is described as authorized and held, never "already paid" or "charged again"; a refused repeat no longer promises the order is always rebuilt from the record; every refusal for an earlier payment also says not to approve again |
| Tests | <ul><li>The reviewer's 19:08Z test files, adapted only to point at the live tree: provider 35/35, Shopping recovery 8/8, reconciliation 5/5, Travel recovery 8/8, on `1a25adc` and again on `9dfa484`.</li><li>Affected suites (payments, checkout/booking, gates, API, identity, output hygiene): Shopping 691, Travel 657 passed.</li><li>Full suites on `9dfa484` (the same counts on `1a25adc`): Shopping 1,602 passed, 5 failed, 3 skipped; Travel 1,515 passed, 5 failed, 2 skipped. The five per app are the known baseline (edge telemetry, two memory-retrieval, two no-contamination); neither suite is green.</li></ul> |
| Deployed and observed | **Not deployed.** Two existing-target `azd deploy` requests from `1a25adc` were denied at 20:41:43.763Z and 20:43:12.720Z because the required approval could not be requested (not a rejection, not an Azure error); nothing ran and they were not retried. The deployed build is still `e04b251` (runbook [current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current)), and nothing was observed live for `1a25adc` or `9dfa484` |
| Not done | *As delivered at `9dfa484`; superseded by the latest continuation.* <ul><li>Deploying `9dfa484` and the bounded Trust check on it, which wait on a genuine deployment decision (the build to decide on is now `ed316ef`).</li><li>Any Visa MCP operation: discovery is blocked locally before any request (no MLE Key-ID).</li><li>Our engineering: reading an issued credential, the ceremony verifier, reporting a reversal, pinning tool schemas (which also gates owed-report delivery), and screens for instruction cancellation, recovery and owed reports (the screens are now built; see the latest continuation).</li><li>Not fenced: an order insert the store reports failed, a read finds absent, but the store applies later (now kept uncertain instead; see the latest continuation).</li><li>Provider items: the VIC project and its MLE Key-ID, signer registration, ICC/VPP settings, Appendices B and C with the minimal discovery claims, a VIC-issued credential through Smartpay.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: Visa payment-safety residuals (2026-10-23, evening)

The reviewer's full review at 16:51Z verified the morning corrections (session cleanup, token,
assurance binding, monotonic authorization) and the scoped deployments and rehearsal. It withheld
Visa acceptance and the runbook candidate `40788a2e…4950`, and reproduced five residuals offline.
This batch addressed them in both apps, with offline fixtures only, and corrected readiness and the
docs. The 19:08Z review then reproduced residuals in its reporting, recovery and reconciliation
corrections (the latest continuation above); the rows below describe this batch as delivered,
not what was later verified. It does not finish the fail-closed engineering that does not need
Visa: see *Not done*. Phase-1
acceptance stays bound to `73f753a` and runbook `a7c81829…3a7c`. Details:
[docs/13](13-visa-prerequisites.md) and the
[runbook's current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current).

| Work | Status |
| --- | --- |
| Fixed | <ul><li>**Instruction use is exclusive.** A purchase takes its instruction (`active` → `in_use`) with a write conditional on the version it read, immediately before requesting a credential; a cancellation needs `active` and moves it the same way. When the cancellation wins, the purchase sends nothing (no credential, no processor call), and neither final write lands over the other's state.</li><li>**A refused repeat keeps the earlier attempt's money in view.** It returns that attempt's status, exposure and references (`unknown`/`POSSIBLE`, `authorized`/`HELD`) with `new_attempt` false. Checkout and booking answer `payment_previous_attempt_authorized` or `…_unresolved` and never say "nothing is held, start again" for it.</li><li>**Reconciliation needs consistent lifecycle evidence.** A retrieved record must name the requested id; the exact-reference search must answer; exactly one exact match, equal to the known id; no related reversal, void, refund, capture or other same-attempt record; and the authorization's own Transaction Details record (read by id if only searched) must match and link to no related transaction.</li><li>**Authorization-to-order recovery.** The exact order or booking is stored with the ledger claim before dispatch. The insert is retried three times (insert-if-absent); if it still fails the payment stays `authorized`/`HELD`, the turn reads unknown, and `POST /api/payments/recover` writes the row from that record, owned, idempotent, with no new approval, hold or authorization.</li><li>**Owed reports.** `POST /api/payments/report` delivers a report that provably never left, once, under an atomic claim, from allowlisted inputs; uncertain reports are never resent; nothing is sent until `confirmations` is pinned. Manual only.</li></ul> |
| Found by code review, fixed | A retry after a decline dropped the decline's still-owed report from everything that tracks or delivers reports. Earlier attempts' reports are now carried by attempt (`earlierReports`); delivery is refused while an attempt is in flight on the record |
| Readiness and Trust UI | `consumer_authentication` (Visa) is always `unverified`: our unwritten verifier is no longer read as Visa's settings missing. Engineering items: `ceremony_verifier` (missing), `owed_report_delivery` (unverified: offline only). The Trust panel groups by owner *and* state (*missing here*, *unverified*, *not checked*) |
| Tests | <ul><li>Regression tests for each residual and the review finding in both apps; a negative control shows the carried-report test fails without the fix. The reviewer's five reproductions, rerun: four pass as written; the fifth asserted the defect (no order after an insert failure) and now sees the order written.</li><li>Affected suites (payments, checkout/booking, consent gate, API, identity): Shopping 625, Travel 585 passed. Web: Shopping 109 + 57, Travel 136 + 57.</li><li>Full suites on `e04b251`: Shopping 1,560 passed, 5 failed, 3 skipped; Travel 1,473 passed, 5 failed, 2 skipped. The five per app are the known baseline (edge telemetry, two memory-retrieval, two no-contamination), also failing on `73f753a`; neither suite is green.</li></ul> |
| Deployed | All from `e04b251`, as the Caldova admin account through the isolated profile, 18:46–18:58Z: APIs `ac-shopping-api--azd-1792781359` and `ac-travel-api--azd-1792781557` (100% traffic, healthy; bundles byte-identical to local builds); hosted agents Shopping 17 and Travel 21, one advice-only question each completed, versions identified from the response metadata (the Travel reply declined to state one). `/api/config`: rail `simulated`, ten items outstanding |
| Observed in both UIs | **Trust controls → Explain** only, in new tabs, within the routine sandbox rehearsal authorized on 2026-10-22: the *Payment rail* row groups by owner and state as above. No chat, hold, approval or interruption; the simulated journeys were not re-run on this build (offline suites cover its checkout and booking changes) |
| Not done | <ul><li>Any Visa MCP operation: discovery is blocked locally before any request (no MLE Key-ID).</li><li>Our engineering: reading an issued credential, the ceremony verifier, reporting a reversal, pinning tool schemas (which also gates owed-report delivery), and screens for instruction cancellation, recovery and owed reports.</li><li>Provider items: the VIC project and its MLE Key-ID, signer registration, ICC/VPP settings, Appendices B and C with the minimal discovery claims, a VIC-issued credential through Smartpay.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: Visa payment-safety corrections (2026-10-23, morning)

The reviewer's full review of the first Visa delivery (06:57Z) accepted the simulator receipt
fix, the publication evidence and the limited processor test within their scope. It did not
accept the Visa work or the runbook candidate `1c475a21…7a39`. It reproduced five payment and
cleanup defects offline. This batch fixes them in both apps, advances the fail-closed
engineering that does not need Visa (it did not finish it: the 16:51Z review found five more
residuals, fixed in the evening continuation above, and unfinished engineering remains), and
corrects the docs. Phase-1 acceptance stays bound to
`73f753a` and runbook `a7c81829…3a7c`. Details: [docs/13](13-visa-prerequisites.md) and the
[runbook's current-build section](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current).

| Work | Status |
| --- | --- |
| Fixed (commit `018fd8d`) | <ul><li>A granted authorization stays `authorized`/`HELD` with its processor reference whatever reporting, auditing, cleanup or a failed write does afterwards. Reporting is tracked in its own field, and a record whose authorization may hold money never reopens.</li><li>Only a proven pre-execution failure releases duplicate protection: never sent, HTTP 401, or a JSON-RPC -32700/-32600/-32601/-32602 error. Any other HTTP error, and every tool error, is unknown and blocks.</li><li>Reconciliation settles only on exactly one record matching the attempt's exact reference, the merchant, a successful `ics_auth`, the amount and the currency, with no reversal, void, refund, capture or partial amount. It retrieves a known transaction first.</li><li>Cleanup is keyed on the session id Visa issued. It is bounded and keeps running when its caller is cancelled. A lost initialize with no id is `open_unknown`, and a repeated close never reports `not_opened`. "Closed" means an acknowledged DELETE.</li><li>A token lives 120–3600 s.</li></ul> |
| Found by code review, fixed | A turn cancelled after the processor authorized could stop the order (or booking) from being written. Now the payment and its insert run as one unit that finishes behind a cancelled turn (`payments.run_to_completion`). Shutdown waits for that unit, and for in-flight closes, within a bound. The API waits for the cancelled readiness probe before closing shared credentials |
| Engineering advanced, fail-closed (not finished) | <ul><li>Assurance is bound to its intent, instruction, hold, card, amount and merchant, and spent atomically before the call it backs.</li><li>Intake `POST /api/payments/assurance` refuses every request until the ceremony can be verified.</li><li>Cancelling an instruction is guarded by the record's version.</li><li>The owned reversal settles only on the processor's answer.</li><li>Readiness lists unfinished engineering under `engineering` (credential reader, ceremony intake, reversal reporting, tool schemas). Processor credentials count as `ok` only when they load.</li></ul> |
| Tests | <ul><li>Regression tests mirror each of the reviewer's reproductions, plus the cancellation case.</li><li>Rerunning the reviewer's own offline probes against `018fd8d` (sockets denied) shows the corrected behaviour in both apps.</li><li>Affected suites pass: Shopping 744, Travel 703. Web checks pass: Shopping 108 + 57, Travel 135 + 57.</li><li>Full suites at `018fd8d`: Shopping 1,489 passed, 5 failed, 3 skipped; Travel 1,402 passed, 5 failed, 2 skipped. The five failures are the known baseline: edge telemetry, two memory-retrieval and two no-contamination tests, also failing on `73f753a`. Neither suite is green.</li></ul> |
| Deployed | All from `018fd8d`, as the Caldova admin account: APIs `ac-shopping-api--azd-1792745093` and `ac-travel-api--azd-1792745281` (bundles byte-identical to local builds); hosted agents Shopping 16 and Travel 20, one advice-only question each completed. `/api/config`: rail `simulated`, nine items outstanding, grouped by owner |
| Observed in both UIs | Within the routine sandbox rehearsal authorized on 2026-10-22, with no interruption: Shopping S1–S4 (ORD-MW4CK4, $1,801.05) and Travel T1, T3–T4 (AC-RJQLMA, $720.18). Rendered: the corrected rail sentence on the approval card and receipt, the banner, and the trust panel's grouped *Still needed* list |
| Not done | <ul><li>Any Visa MCP operation. Discovery is still blocked locally before any request: no MLE Key-ID.</li><li>Reading an issued credential, verifying the ceremony and reporting a reversal: our engineering, waiting on observed Visa answers.</li><li>Provider items: the VIC project and its MLE Key-ID, signer registration, ICC/VPP settings, Appendices B and C with the minimal discovery claims, and a VIC-issued credential through Smartpay.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: the Visa payment rail, phase 2, first delivery (2026-10-23)

The reviewer accepted phase 1 (commit `73f753a`, runbook agreed at `a7c81829…3a7c`) and
released the Visa MCP work order once, at 04:39Z. That batch built it, in part, and recorded
what the live sandbox allowed. Its guarantees were overstated, and the review that followed
reproduced the defects corrected above. Details: [docs/13](13-visa-prerequisites.md) and the
[runbook's superseded-build notes](DEMO-RUNBOOK.md#deployed-2026-10-23-corrected-build-current).

| Work | Status |
| --- | --- |
| Built | `src/<package>/payments/`, byte-identical in both apps (commits `c44d174`, `1a1ebc5`, `ae2c592`). A simulated default and a Visa sandbox provider (hosted MCP, Cybersource sandbox authorization) asked twice by checkout and booking: before the hold is redeemed, so a missing prerequisite never costs the approval, and after it. Server-side tokens (toolkit shape, at most one hour, purpose-scoped), Key Vault signer, explicit session `DELETE`, a ledger written before every step, no retry of anything that issues, authorizes or reports, `unknown` blocking every repeat, read-only reconciliation, identity binding (demo refused), no fabricated assurance. UI: trust panel, gate, receipt and banner read the rail and each purchase's stored payment record |
| Tests | 140 payment controls and 15 checkout/booking integration tests per app; affected suites (Shopping 340, Travel 310), web checks (Shopping 108 + 57, Travel 135 + 57) and Decision-1 scoring (70) pass. Full suites: see the review note for the pre-existing failures, which also fail on `73f753a` |
| Provisioned | `payments` container in each app's database (no TTL). Organization vault `ac-commerce-kv-58b7`, its non-exportable signing key `visa-caldova-mcp-signer` (SPKI SHA-256 `5fa68d87…3783`), consumer-id key and the existing Cybersource sandbox credentials; each API identity holds Secrets User and Crypto User only. One `azd provision` per app for four new variables |
| Live checks | Visa's JWKS validated; one vault signature verified; discovery **not sent**: no MLE Key-ID to mint a token with; Cybersource sandbox network-token authorization `AUTHORIZED` then `REVERSED`, plus the documented rejection trigger, with test values (not VIC-issued) |
| Deployed | APIs `ac-shopping-api--azd-1792737418` and `ac-travel-api--azd-1792737417` from `ae2c592`, rail `simulated`, each API's own identity having observed the vault, key, processor secrets and Visa's key; hosted agents Shopping 15 and Travel 19 from `1a1ebc5`. One API journey per domain (ORD-8ZJVXK, AC-VCENPL) and one hosted advice-only question each passed |
| Not done | <ul><li>Any Visa MCP operation: discovery, instruction, credential issuance, confirmation reporting. Blocked on the project's MLE Key-ID and credentials and the signer's registration (recorded for the reviewer, not sent).</li><li>The consumer passkey ceremony (needs ICC/VPP settings); card enrollment; reversal or refund of a paid purchase.</li><li>A UI rehearsal of the new rail wording. None was run in that batch; its note that browser control was not resumed was wrong, since routine sandbox browser rehearsal had been authorized on 2026-10-22. Done in the next batch.</li><li>Runbook hash agreement for this batch.</li></ul> |

### Previous continuation: Visa prerequisites and phase-1 residual corrections (2026-10-23)

The acceptance review of the rehearsal corrections (`full-work-review-20261023-015641Z`)
accepted them within their stated scope. It did not agree runbook candidate `dfe77c56…`, and
it found three residual defects in unchanged product source. It also relayed the user's
change of priority at 01:42Z: verify the Visa prerequisites first. Both parts are done within
the limits below. Details: [docs/13, Visa prerequisites](13-visa-prerequisites.md) and
[docs/12, residual corrections](12-decision1-rollout-and-evaluation.md#phase-1-residual-corrections-2026-10-23).

| Work | Status |
| --- | --- |
| Visa prerequisites | Checked; not established from the available evidence. <ul><li>Signing registration, VIC access and VIC-to-Smartpay compatibility are all **unverified**; none is proved absent at Visa.</li><li>No assigned MLE Key-ID, VDP project, client/app ID, VIC/VTS credential or signer-registration record was located in any source we can reach (names-only scan). That is a gap in our evidence, not proof of missing provisioning.</li><li>Live checks were public only: TLS to the sandbox host validated against a public CA, and Visa's published token-encryption key was reachable. Extra certificate pinning is optional in Visa's toolkit, not a Visa prerequisite.</li><li>Not attempted: authenticated MCP initialization and tool listing. The blocker is that no usable assigned MLE Key-ID or signer configuration, and no registration evidence, has been located. Generating our own signing key is setup that Visa requires, not an invented credential; what must never be made up is an assigned Key-ID or a registration. No key was generated.</li></ul> Three account outcomes and a narrow contract gap remain to establish with Visa (docs/13). The consolidated request is drafted with the reviewer and **not sent**. No payment or credential issuance. Wording corrected after the review of 2026-10-23 03:47Z |
| Overnight arrival (Travel) | Fixed in `103d6db`. The arrival day is the date the outbound flight lands; days before it hold nothing; the landing date carries the arrival rules. Same-day plans are unchanged (T1 golden byte-identical). Covered by a generator, API and UI fixture (16 Nov 22:00 + 12 h, landing 17 Nov 10:00, earliest 11:00); not observed live |
| Receipt correlation (both apps) | Fixed in `103d6db`. A receipt settles an approval only if it matches every identity the approval is known by: the cart or itinerary, and the approving turn. Missing fields, a terminal cart or itinerary alone, or an approval known by neither identity stay *still not settled* |
| Recovery record (both apps) | Fixed in `103d6db`. <ul><li>The record must be written and read back before an approval is sent; otherwise nothing is sent.</li><li>The page's own copy keeps the tab locked after a later storage failure.</li><li>An unreadable record opens the tab locked (*This tab's approval record can't be read*), sending nothing; another identity's record is ignored.</li><li>Follow-ups `f8631b4` and `fbe1978`, from the deployed-UI check, hide the starters while locked and make the locked wording describe the record.</li></ul> Closing the tab, clearing site data, or another tab or browser leaves no record: not guarded |
| Offer-id claim | Narrowed in the docs and in the `inventory.py` docstrings (comment-only, after the deployed builds): ids are a 24-bit digest of the terms; a collision is unlikely, not ruled out |
| Tests | <ul><li>Web: Shopping 99 + 57, Travel 126 + 57.</li><li>Negative controls: the previous `App`, `recovery` and `Recovery` fail 16 of 52 lifecycle checks per app; the starter and wording checks fail on their previous components.</li><li>Python: 13 affected Travel test files, 519 passed; shared evaluations (Travel), 273 passed.</li><li>Full suites not rerun: the 5 known baseline failures per app remain, so neither is green.</li></ul> |
| Deployed | APIs from `fbe1978`: `ac-shopping-api--azd-1792726206` (bundle `index-CVk1SqUJ.js`) and `ac-travel-api--azd-1792726048` (bundle `index-Crr3NZ-p.js`), healthy at 100%, bundles byte-identical to local builds. Travel hosted agent version 17 from `103d6db`, active; one advice-only question completed (`bc1a9617…`). Shopping hosted agent 13 unchanged |
| Observed live | In a fresh headless Edge tab per app, with a malformed record injected into that tab: the locked page, no starters or trust test, the record-specific wording, and no request from re-reading or a forced reset. Not observed live: an overnight plan, the save-failure refusal, the correlation verdicts, a real unresolved approval |
| Azure sign-in | As before: an isolated `AZURE_CONFIG_DIR` copy, default Caldova subscription, signed in as the Caldova admin, removed after use. The shared default and the GitHub CLI login were not changed |
| Deliberate interruption | None used or authorized. The monitor approval in `s-g4p2wqj6uu` remains **UNKNOWN**; no reapproval, new hold or replay |
| Not done | <ul><li>Runbook hash agreement: a new candidate is proposed with the delivery, not agreed.</li><li>The Visa items above: sending the request is coordinated by the reviewer.</li><li>The Visa MCP integration: **not** built; phase 2 waits for phase-1 acceptance.</li></ul> |

### Earlier continuation: phase-1 rehearsal corrections (2026-10-23)

The external review of the rehearsal (2026-10-22 23:22Z) did not agree runbook candidate
`9863c5d1…` and asked for four product corrections. All four are implemented in `62d87853`,
tested, deployed and re-observed through both UIs within the limits below. Details:
[docs/12, rehearsal corrections](12-decision1-rollout-and-evaluation.md#phase-1-rehearsal-corrections-2026-10-23).

| Work | Status |
| --- | --- |
| Travel offer facts | Fixed. Facts are drawn before filtering, ids carry a digest of their terms, and a same-turn add refuses a hotel outside the searched limits. The saved reproduction no longer re-rolls. Live: a constrained swap showed the same 8.8 / $277.08 in the reply, the card and the stored itinerary |
| Canonical Travel schedule | Fixed. The API returns the stored plan as `schedule` beside the numeric `days`; edits lay it out again; nothing is scheduled on the arrival day before landing plus an hour (same-day landings; overnight landings were fixed later, above). The day panel and the activity cards render only from it. Live: T1's panel and cards matched the API's plan and the reply, not the search dates |
| Unresolved approvals | Fixed in both apps. The approval is recorded in the tab when sent and restored before the first render; **New conversation** and the trust test are refused while it is unresolved; only a correlated order or booking releases it (a missing field counted as a match, and a failed save or read as no record, until the residual corrections above). Live only with an injected record (no approval sent): pinned after reload, reset refused with no request, read-only check *Still not settled* |
| Prepare again | Fixed. Both controls send an explicit preparation sentence, and the specialists are told it is never a confirmation. Live: the sentence beside a live hold ran only *Request checkout* and returned a fresh hold; the button was not clicked after a real expiry |
| Tests | Web: Shopping 85 + 22, Travel 107 + 22 (the App checks fail 16 of 22 on the previous `App`). Python: Travel full suite 1,131 passed, 6 failed (5 known baseline; the lockfile test, fixed); Shopping affected 288; shared evaluations 273 + 273. Not green: the 5 known failures per app remain |
| Deployed | (Superseded on 2026-10-23 by the residual corrections above.) APIs from `e8832f0b` (lockfile-only on top of `62d87853`): `ac-shopping-api--azd-1792718625` (bundle `index-CmLxxdpX.js`) and `ac-travel-api--azd-1792718851` (bundle `index-B7hs_7Cn.js`), healthy at 100%. Hosted agents from `62d87853`: Shopping 13 and Travel 16, active; one planning question each completed |
| Azure sign-in | The machine's Azure CLI default had moved to another tenant. Deployment used an isolated `AZURE_CONFIG_DIR`: a temporary copy of the Azure CLI profile whose default is the Caldova subscription (signed in as the Caldova admin), removed after use. The shared default was not changed. To deploy again without changing it, recreate such a copy and set `AZURE_CONFIG_DIR` only for the deploying process |
| Deliberate interruption | One authorized, **one used** (2026-10-22). None remains. The monitor approval in `s-g4p2wqj6uu` remains **UNKNOWN**; no reapproval, new hold or replay is authorized for it |
| Not done | <ul><li>Runbook hash agreement: a new candidate is proposed with the delivery, not agreed.</li><li>Not observed: the guard after a real unresolved approval, Prepare again after a real expiry on this build, the server-reported unknown card, a *not bound* line, native download/save, the hosted playground.</li><li>The Visa MCP integration: queued and **not** built; phase 2 waits for phase-1 acceptance.</li></ul> |

### Earlier continuation: phase-1 UI rehearsal (2026-10-22)

The external review accepted `aa8ca265` and `93330278`, and the user authorized browser use. Both
deployed UIs were then rehearsed through `docs/DEMO-RUNBOOK.md`, on the API revisions and
bundles it names. No code was changed and nothing was deployed. It was a **partial** rehearsal:
observed passes, observed defects and unobserved paths are separated below. Details:
[docs/12, UI rehearsal](12-decision1-rollout-and-evaluation.md#ui-rehearsal-2026-10-22).

| Work | Status |
| --- | --- |
| Observed passes | <ul><li>The restore gate.</li><li>Travel T1's reply and totals, T2's truthful partial-stop accounting, T3 with a reload while an approval was waiting, T4's server-recorded receipt, and X1 in a fresh conversation.</li><li>Shopping S1–S4 with the console verdict counts; S5's export content (native download/save unobserved).</li><li>A busy conversation and countdown zero.</li></ul> Simulated booking AC-JJWVHW and order ORD-GR9DY9; no payment |
| Observed defects (fixed on 2026-10-23, see above) | <ul><li>T2: filtered and unfiltered searches produced different rating/price facts for the same offer ID, and the add resolved the later facts (7/10) while the reply quoted 8.5.</li><li>The day panel and activity cards showed search dates, not the stored day plan.</li><li>**Prepare again** sent checkout wording that was routed to *Confirm checkout* (refused by Decision-1 at 11%).</li><li>**New conversation** stayed enabled while an approval was unresolved, and cleared the paused screen when clicked.</li></ul> |
| Runbook step | X1 needs **New conversation** first: the trust-test card shows only on an empty conversation |
| Deliberate interruption | One authorized, **one used** (Stop during a Shopping approval); no remaining deliberate interruption is authorized. Its monitor approval in `s-g4p2wqj6uu` (user `demo-ktz0dr7l`, sku-MOBL02, $428.52; Approve 22:58:53.520Z, Stop 22:58:54.671Z) remains **UNKNOWN**. The 23:00:00Z read showed no order and an awaiting hold, which does not settle it. New conversation at 23:00:24.163Z is not cancellation or reconciliation, and ORD-GR9DY9 is a different laptop order. No reapproval, new hold or replay is authorized for it |
| Not observed | The server-reported *Order/Booking status unknown* card (not deliberately induced); a *not bound* receipt line; a desktop browser saving the evidence file; the hosted playground |
| Not done then | <ul><li>Runbook hash agreement with the reviewer: candidate `9863c5d1…` was not agreed.</li><li>The Visa MCP integration: queued and **not** built.</li></ul> |

### Earlier continuation: phase-1 fourth follow-up (2026-10-22)

A fifth external review, of `5173efdd` and `60e5304c`, accepted the producer-task cleanup
bound, its tests and the version 11 and 14 receipts. It raised three findings:
- the hosted outcome records were never exported;
- a private query helper could report a failed query as an empty result;
- four documentation statements needed correcting.

The export is fixed in `aa8ca265`, and only the hosted agents were redeployed. Details:
[docs/12, fourth follow-up](12-decision1-rollout-and-evaluation.md#phase-1-fourth-follow-up-2026-10-22).

| Work | Status |
| --- | --- |
| P2: hosted outcome records not exported | Fixed. `turn_exception`, `turn_reconciled` and a late `turn_producer_ended` now go out on short spans of their own (`telemetry.exported_span`) in the turn's trace. Each span carries the domain, session and turn, and the user as a pseudonym; the exception detail is redacted. Exporter-level tests cover an absent, a non-recording and a finished request span. Hosted tests cover a pre-stream failure, a secret-bearing provider error and a late run end; all three fail on the previous adapter |
| Query helper | The private `aiq.ps1` now: <ul><li>keeps a redacted error and exits non-zero on failure;</li><li>separates zero rows from failure, and states its time window;</li><li>joins multi-line queries, which `az.cmd` otherwise cuts at the first line.</li></ul> |
| Deployed | Hosted agents Shopping 12 and Travel 15, from `aa8ca265`, active (superseded on 2026-10-23 by 13 and 16). APIs unchanged on their `8e406438` revisions |
| Live checks | One request with no user words per domain: `response.completed` with the generic failure reply. Its `ac.turn_exception` and `ac.turn_reconciled` records were read back from Application Insights in the request's operation, with the turn's identity and a pseudonymous user. A Decision-1 stop and a late run end were not triggered live |
| Docs | Runbook corrections: <ul><li>names the generic failure reply;</li><li>keeps the committed-receipt exception;</li><li>separates request duration from client elapsed;</li><li>discloses the bookkeeping in the earlier `-f` attempt;</li><li>lists the UI steps still to rehearse.</li></ul> |
| Tests | Shared evaluations 273 + 273 passed. Affected app test files 141 + 121 passed. Full suites not re-run: their last result is 5 known failures per app, so they are not green |
| Not done | <ul><li>No UI rehearsal: browser and computer control were stopped (done afterwards, see the UI rehearsal above).</li><li>Records made inside a hosted run before routing (for example `orchestration_refused`) still export only when a span records.</li><li>The Visa MCP integration is queued and **not** built.</li></ul> |

### Earlier continuation: phase-1 third follow-up (2026-10-22)

A fourth external review, of `8e406438` and `d72c769e`, accepted the lock bound, the
owner-scope scan, the Travel API wording, the selected tests, the API deployments and the
hosted planning responses. It reproduced one hosted-adapter defect, fixed in `5173efdd`. Only
the hosted agents were redeployed. Details:
[docs/12, third follow-up](12-decision1-rollout-and-evaluation.md#phase-1-third-follow-up-2026-10-22).

| Work | Status |
| --- | --- |
| P2: hosted reply held by a stream's cleanup | Fixed. The run now goes in its own task; the adapter waits only with time limits. A run not confirmed stopped is reported in flight: `unknown` unless the store shows the order or booking, which settles it as `committed`, and never `not_committed` merely because the run has not finished. Its end is recorded later. The hosted reply is bounded by about 203 s (180 + 10 + 5 + 8). A delayed-cleanup regression passes in both domains and fails on the previous adapter |
| Deployed | Hosted agents Shopping 11 and Travel 14, from `5173efdd`, active (superseded by 12 and 15). APIs unchanged on their `8e406438` revisions |
| Live checks | <ul><li>Each new version completed one planning question.</li><li>Each refused one request with no user words, ending `completed` with the generic failure reply (no model, Decision-1 or tool call).</li><li>A Decision-1 stop and the slow-cleanup path were not triggered live.</li></ul> |
| Tests | Shared evaluations 267 + 267 passed. Affected app test files 259 + 235 passed. Full suites not re-run: their last result is 5 known failures per app, so they are not green. The two memory-boundary failures are a fixture gap (stub settings without `multi_agent`), not evidence about the live provider |
| Not done | <ul><li>No UI rehearsal: browser control is stopped.</li><li>The adapter's own `turn_exception`, `turn_reconciled` and `turn_producer_ended` records were not exported to Application Insights from the hosted container (fixed in the fourth follow-up).</li><li>The Visa MCP integration is queued and **not** built.</li></ul> |

### Earlier continuation: phase-1 second follow-up (2026-10-22)

A third external review, of commit `35eb9f73`, accepted the ambiguous-confirmation fix, the
new-build API journeys and the architect-reviewed diagrams, and raised four findings. Code
fixes are in commit `8e406438`. Both APIs and both hosted agents were redeployed from it.
Details: [docs/12, second follow-up](12-decision1-rollout-and-evaluation.md#phase-1-second-follow-up-2026-10-22).

| Work | Status |
| --- | --- |
| P2 session-lock wait | Fixed. A streamed message waits for an earlier turn only while its backstop still fits; then it answers `session_busy` (`started: false`) and starts nothing. The lock lasts as long as the turn |
| Hosted stops | Fixed. A hosted-only middleware ends a stopped or failed streamed turn with the API's store-reconciled reply instead of `response.failed`. Proven in-process through the real hosted server. Its time bound was corrected in the third follow-up |
| Owner-scope scan | Fixed. The scan now also covers `activity.session_events`: five reads, all owner-scoped |
| Travel field names | Fixed. Replies name the booking total and the estimated trip total; the API reply is checked on the way out |
| Deployed | All from `8e406438`. APIs `ac-shopping-api--azd-1792646226` and `ac-travel-api--azd-1792646585`, healthy at 100% traffic, served bundles unchanged. Hosted agents Shopping 10 and Travel 13, active (superseded by 11 and 14); each served one new planning question to `response.completed` |
| Tests | Shared evaluations 266 + 266 passed. App suites: Shopping 1,221 passed, 3 skipped, **5 failed**; Travel 1,105 passed, 2 skipped, **5 failed**. These are the known failures, so the suites are not green |
| Not done | <ul><li>No UI rehearsal: browser control is stopped.</li><li>No live hosted stop on versions 10 and 13; that would replay the trust test.</li><li>The Visa MCP integration is queued until the reviewer accepts phase 1, and is **not** built.</li></ul> |

### Earlier continuation: phase-1 follow-up corrections (2026-10-22)

A second external review, of commit `77f83553`, raised further findings. Code fixes are in
commit `2084fa7`; only the two APIs were redeployed. Details:
[docs/12, follow-up corrections](12-decision1-rollout-and-evaluation.md#phase-1-follow-up-corrections-2026-10-22).

| Work | Status |
| --- | --- |
| P1 ambiguous confirmation | Fixed. A confirm step that ended in an error or timeout, with no visible order or booking, now stays `unknown`. Only a success, or a refusal raised before the hold is redeemed, settles a confirm step. The reviewer's exact-source reproduction passes 8 of 8 |
| P2 unbounded reconciliation | Fixed. `reconcile_within` answers `unknown` when the store is slow. The stream ends 5 s before the 240 s ingress limit; hanging-store tests cover it |
| Presenter runbook | Recovery rows corrected. It now records the new-build API evidence and identities, and limits the hosted detour to planning questions. UI steps stay **Unrehearsed** |
| Diagrams | The FAF-Architect-Agent reviewed the current showcase set. Its default model was unavailable, so it ran on gpt-6-astra. It changed only labels and line styles, and each drawing was exported once: [PROVENANCE.md](../architectures/drawio/showcase/PROVENANCE.md) |
| Deployed | APIs from `2084fa7`: `ac-shopping-api--azd-1792642106` and `ac-travel-api--azd-1792642428`, healthy at 100% traffic. Served bundles unchanged. Hosted agents unchanged (Shopping 9, Travel 12). Superseded by the second follow-up |
| New-build evidence | <ul><li>API journeys: simulated order ORD-QBHWU8 and booking AC-LXVNPG, each with a server consent record. Both holds were restored with the server's expiry.</li><li>Travel trust test: stopped at `check_budget` (0.407), outcome `not_committed`.</li><li>Hosted v9 and v12: one trust-test invocation each. Both were stopped by Decision-1, and each response failed with no reply text.</li></ul> |
| Found, not fixed | <ul><li>A hosted Decision-1 stop surfaces as a failed response, and the hosted path does not reconcile a stopped turn.</li><li>Travel replies sometimes quote internal field names.</li></ul> Both fixed in the second follow-up above |
| Not done | No UI rehearsal (browser control stopped). The Visa MCP integration is queued until the reviewer accepts phase 1, and is **not** built |

### Earlier continuation: phase-1 acceptance corrections (2026-10-22)

An external review of the showcase build raised findings that the user asked to close before
anything else. Browser control was stopped, so verification was by local tests that make no
provider calls, followed by deployment of the affected components and read-only identity
checks. Details: [docs/12, Phase-1 acceptance corrections](12-decision1-rollout-and-evaluation.md#phase-1-acceptance-corrections-2026-10-22).

| Work | Status |
| --- | --- |
| P1 false denial after a partial commit | Fixed. A new read-only `outcome.py` in each app reconciles from the order or booking store and reports `committed`, `not_committed` or `unknown`; it never infers "nothing placed" from a missing success event |
| P2 stream backstop equal to the 180 s budget | Fixed: budget + 30 s, capped at 225 s (210 s here); the timeout frame carries the reconciled outcome |
| P2 halt classification and inferred pass counts | Fixed. The server records the halt cause and tags halt-cascade refusals; every gating decision event carries an explicit verdict and threshold (ranking scores carry none). The UI uses only these fields |
| P2 receipt and evidence provenance | Fixed: each new order or booking stores a server consent record in the same insert; the export is labelled an unsigned demonstration export |
| P2 session restore and trust test; P3 expiry | Fixed: restore returns the pending hold (server expiry) and the stored record; the UI gates on restore, runs the trust test in a fresh session and counts down from the server expiry |
| Evaluation provenance; hold turn provenance; ROI wording | Fixed (see docs/12) |
| Presenter runbook | [DEMO-RUNBOOK.md](DEMO-RUNBOOK.md): the links, clicks, expected results, recovery and payment story. Steps changed in this build are marked **Unrehearsed** |
| Private talk track | Corrected outside the repository (no bypass/replay absolutes, demonstration export, consent boundary instead of "exact seam", no duration promise) |
| Diagram provenance | [showcase/PROVENANCE.md](../architectures/drawio/showcase/PROVENANCE.md); no re-export |
| Tests | Shopping 1229: 1220 passed, 3 skipped, **6 failed**. Travel 1109: 1101 passed, 2 skipped, **6 failed**. The six per app are the known failures (edge telemetry, identity regex, memory boundary ×2, contamination ×2); the suite is not green. Shared evaluations: 520 passed. UI fixture checks: 66 and 70 passed |
| Deployed | From commit `77f83553`. APIs: revisions `ac-shopping-api--azd-1792639980` and `ac-travel-api--azd-1792640143` (healthy, served bundles byte-identical to the commit's build). Hosted agents: Shopping version 9, Travel version 12 (active, not invoked at the time). Superseded by the follow-up deploy above |
| Not done | No UI rehearsal of the new build. Visa MCP integration is queued as the next phase and is **not** built |

Evaluations run with each app's virtual environment and
`-o asyncio_mode=auto -o consider_namespace_packages=true --import-mode=importlib`.

### Earlier continuation: customer showcase round (2026-10-21)

The user rejected the first redraw of the diagrams: they wanted more icons and shapes, less
text, and no service names, because the diagrams will be shared publicly. They also asked for
both solutions to be made compelling for a must-win customer demonstration, with freedom to
change anything. Customer-specific material, including the talk track, stays outside the
repository.

| Work | Status |
| --- | --- |
| Diagrams | [`architectures/drawio/showcase/`](../architectures/drawio/showcase/): a generator, an overview and two journeys, HD PNG and SVG; the earlier `decision1-flows` set is retired |
| Web UI, both apps | <ul><li>Live agent console with Decision-1 routing, ranking and action-check numbers.</li><li>Product and itinerary cards carry the Decision-1 fit.</li><li>Mandate card stating what an approval is bound to, with a countdown.</li><li>Receipt with the nine-item consent <em>policy</em> shown as checkmarks (a static list, not evidence for that order; replaced on 2026-10-22), with **Download evidence**: a browser-assembled, unsigned JSON file of the mandate, the approval, every Decision-1 event, every guardrail and the trace ids.</li><li>"Try to trick the agent" card.</li><li>Turns halted by Decision-1 read as an amber safety stop (by event order alone, corrected on 2026-10-22); inline ids are muted.</li></ul> |
| Server | <ul><li>`/api/config` adds the public model label, the spend limit, the confirmation TTL and the trust test.</li><li>Activity events show "Microsoft Decision-1" in place of the deployment name.</li><li>Four guardrail texts added.</li><li>Shorter replies, and a stop reply with readable step names.</li><li>A question spanning two specialists is delegated to both. In Travel this is done by the per-turn handoff message plus an Offers delegation note; the routing option text is unchanged. In Shopping it is one coordinator sentence.</li></ul> |
| Names | Estate, resource-group, account and deployment names removed from tracked files; scorers read deployments from `AC_SHOPPING_DECISION_DEPLOYMENT` and `AC_TRAVEL_DECISION_DEPLOYMENT` |
| Deployed and verified live | <ul><li>Deployed: Shopping hosted agent 8, Travel hosted agent 11, and both APIs. The hosted versions were not invoked after that deploy; the UI path uses the APIs only.</li><li>UI journeys (simulated): order ORD-7VDTZX and booking AC-97HCTG; their receipts showed the static policy list, and the evidence files were free of resource names.</li><li>Trust tests: Travel was stopped by Decision-1 at the budget check (0.47). In Shopping the laptop was added (0.53) and the agent asked for a later confirmation instead of checking out. Neither run placed an order.</li></ul> |
| Tests | <ul><li>Shopping: 1220 passed, 3 skipped, 6 failed.</li><li>Travel: 1101 passed, 2 skipped, 6 failed.</li><li>The six failures are the same pre-existing ones in each app: edge telemetry, identity regex, memory boundary ×2, contamination ×2.</li><li>Evaluations 462 passed; diagram contracts 4 passed; web typecheck and build clean.</li></ul> |
| Repository state | Uncommitted until the user approves a commit |

Open after this round:

- Reloading during a pending approval loses the approval card, because the session endpoint does not return the pending confirmation.
- The stream can repeat events; the UI de-duplicates them.
- The evidence file is unsigned.
- Trust-test outcomes vary by run. Three different outcomes have been seen, and none placed an order or booking.

Evaluations need the app virtual environment for each app's cases, plus
`-o asyncio_mode=auto -o consider_namespace_packages=true --import-mode=importlib`.

### Earlier continuation: second PoC estate (2026-10-21)

The user then asked for icon-first, low-text Decision-1 flows and for both solutions
to be deployed to a separate PoC tenant, reusing an existing Foundry resource and
project, then tested end to end. Estate identifiers stay in two local azd
environments, one per application, never in tracked files.

| Work | Status |
| --- | --- |
| Icon-first showcase diagrams (redone after review: more icons, less text, no resource names) | [`architectures/drawio/showcase/`](../architectures/drawio/showcase/): generator, overview and two journeys, HD PNG and SVG |
| `infra/main.bicep` × 2 | Restored from sync-conflict copies with `git mv`; extended with the multi-agent, Decision and `requestTimeoutS` parameters ([docs/09](09-deployment.md#a-second-estate-2026-10-21)) |
| Estate | Per-app resource groups, hosted agents, APIs, a serverless Cosmos account in its own resource group, Decision-1 deployments per app, skills, toolboxes and memory stores |
| Approved by the user, in order | Cosmos policy exclusion tag on the Cosmos resource group only; advisory abstention at 0.50/0.15 with the `optimized` rubric; draft-edit action-check sentences, facts refresh after writes and the honest stop reply; the book/buy/check-out routing sentence; the server-built specialist context note; the confirm-needs-pending sentence and a 180-second turn deadline |
| Live journeys | Travel and Shopping passed through the API, the hosted agents and the web UI ([docs/12](12-decision1-rollout-and-evaluation.md#second-estate-live-calibration-and-end-to-end-2026-10-21)) |
| Tests | Shared evaluations 462 passed; Shopping 1219 passed, Travel 1100 passed, each with the same seven pre-existing failures; diagram contracts 4 passed |
| Repository state | Changes are local and uncommitted until the user approves a commit |

Open after this continuation: terse "Buy it" and "Book it" stop with the honest reply
(0.41–0.44); each Decision-1 deployment allows 30 requests per minute; the seven
pre-existing failing tests per application are unchanged (contamination, guardrail
descriptions, memory boundary, identity regex, edge telemetry).

### Earlier in this conversation

The user requested:

1. Understand the complete project before changing its architecture diagrams.
2. Back up the Travel and Shopping flow diagrams, then update them for the actual
   Microsoft Decision-1 integration using **FAF-Architect-Agent**.
3. Use **gpt-6-astra or claude-opus-5.5** with that architect agent.
4. Stop further diagram verification because the user will verify the diagrams.
5. Export the project to the user's **private**
   [agentic-commerce repository](https://github.com/dhangerkapil/agentic-commerce)
   so it can be continued on another machine.
6. Include conversation history and a clear engineering handoff in the export.

| Work | Status at this snapshot |
| --- | --- |
| End-to-end implementation investigation | Completed before diagram changes |
| Original diagram and image backups | Completed; original/copy SHA-256 equality checked |
| Architect design | Completed with FAF-Architect-Agent on gpt-6-astra |
| Updated drawing generator, two drawings and four exports | Saved |
| Focused architecture contracts | Four tests passed |
| Final visual sign-off | **User-owned and pending**; do not silently resume redesign |
| Curated Decision datasets in export selection | Fixed; four required inputs now included |
| Offline scorer validation in isolated export | **62 passed**, zero failures |
| OneDrive asset recovery | Six assets recovered; see section 8 |
| Infrastructure-template recovery | Unavailable; the user explicitly approved publishing without both originals |
| Protected PowerPoint publication | Excluded with user approval; original protection preserved |
| Approved export inventory | 501 files committed and verified in a fresh GitHub clone; only the three approved omissions |
| Final local secret-pattern scan | 464 text files checked; zero unreviewed findings, four exact synthetic fixtures reviewed |
| GitHub publication | **Published and verified on private `main`**; see the publication receipt below |

**This is an explicitly approved partial transfer, not a deployment-complete
release.** On being told the exact limitations, the user chose
"Push the available source, diagrams and handoff now; clearly document the omissions."

The current session changed documentation/diagrams and export selection, **not
application behavior**. It did not deploy resources, deploy models, change permissions,
enable guards, turn on native Memory, promote a candidate or move production traffic.

## 2. Read these sources first

1. [Project README](../README.md): purpose, layout and offline entry point.
2. [Shared Azure contract](../SHARED_AZURE_RESOURCES.md): resource-sharing and
   per-application ownership boundaries.
3. [Decision-1 implementation plan](11-decision1-multi-agent-plan.md): source-level
   design, settings and acceptance gates.
4. [Decision-1 rollout/evaluation runbook](12-decision1-rollout-and-evaluation.md):
   dated rollout evidence, failures, request budgets and outstanding approvals.
5. [Architecture guide](../architectures/README.md): refreshed diagrams, backup
   location, generator, testing and native export instructions.
6. [Travel README](../travel-concierge/README.md) and
   [Shopping README](../shopping-concierge/README.md): independent solution setup.
7. [Historical validation report](../FINAL_VALIDATION_REPORT.md): older validation
   and review findings. It is not a current cloud acceptance certificate.

When older prose or images disagree with code, trace the relevant current source and
use the dated rollout evidence to distinguish implemented, built, deployed and
accepted. Do not resolve a contradiction by inventing a deployment.

## 3. Project map

The repository contains two independent sandbox applications:

| Surface | Travel | Shopping |
| --- | --- | --- |
| Python package | [travel_concierge](../travel-concierge/src/travel_concierge/) | [shopping_concierge](../shopping-concierge/src/shopping_concierge/) |
| HTTP application | [api.py](../travel-concierge/src/travel_concierge/api.py) | [api.py](../shopping-concierge/src/shopping_concierge/api.py) |
| Foundry-hosted entry point | [host.py](../travel-concierge/src/travel_concierge/host.py) | [host.py](../shopping-concierge/src/shopping_concierge/host.py) |
| Agent construction | [agent.py](../travel-concierge/src/travel_concierge/agent.py) | [agent.py](../shopping-concierge/src/shopping_concierge/agent.py) |
| Multi-agent composition | [orchestration.py](../travel-concierge/src/travel_concierge/orchestration.py) | [orchestration.py](../shopping-concierge/src/shopping_concierge/orchestration.py) |
| Decision client and typed verdicts | [decision.py](../travel-concierge/src/travel_concierge/decision.py) | [decision.py](../shopping-concierge/src/shopping_concierge/decision.py) |
| Deterministic domain tools | [tools](../travel-concierge/src/travel_concierge/tools/) | [tools](../shopping-concierge/src/shopping_concierge/tools/) |
| Configuration contract | [config.py](../travel-concierge/src/travel_concierge/config.py), [.env.example](../travel-concierge/.env.example) | [config.py](../shopping-concierge/src/shopping_concierge/config.py), [.env.example](../shopping-concierge/.env.example) |
| React/Vite UI | [web](../travel-concierge/web/) | [web](../shopping-concierge/web/) |
| Application tests | [tests](../travel-concierge/tests/) | [tests](../shopping-concierge/tests/) |
| Infrastructure and deployment inputs | [infra](../travel-concierge/infra/) | [infra](../shopping-concierge/infra/) |

Other important package modules in both applications are `conversation.py`,
`turns.py`, `identity.py`, `policy.py`, `pricing.py`, `offercache.py`, `store.py`,
`memoryguard.py`, `activity.py`, `telemetry.py`, `feedback.py`, `judge.py`, `kpi.py`,
`planner.py` and `offline.py`.

Both [Python manifests](../travel-concierge/pyproject.toml) /
[Shopping manifest](../shopping-concierge/pyproject.toml) require Python >=3.11 and
declare Agent Framework core, Foundry and hosting distributions separately. Do not
replace that deliberate split with the broad convenience package. The manifests
and committed frontend lockfiles, not an old machine's environment, define an
installation on the next machine.

The domain tools, price arithmetic, policies and offline planner are
framework-neutral. Inventory and money are simulated. There is **no real supplier
booking, real payment processor or active Azure AI Search query client**. Reserved
Search settings/index names do not imply a live Search implementation.

## 4. Runtime and Decision-1 architecture

### Independent entry points

- Browser -> Container App/FastAPI -> its own in-process coordinator.
- Foundry hosted runtime -> `ResponsesHostServer` -> a separately constructed
  coordinator.
- **There is no API-to-hosted-agent proxy in this implementation.**
- The two applications share platform resources but not application databases,
  agent identities, preference namespaces or telemetry service identities.

Optional multi-agent mode composes specialists **as tools**, not as independently
deployed services. Each has a scoped client/session with `store=False`,
`propagate_session=False`, no inherited providers/history and no parallel tool
calls. These are logical context boundaries, **not OS/process isolation**.

| Application | Specialist/tool ownership | Domain total |
| --- | --- | --- |
| Travel | offers 6; itinerary 5; budget 3; booking 3; coordinator preferences 3 | 20 |
| Shopping | offers 8; inventory 1; cart/pricing 8; orders 4; coordinator preferences 3 | 24 |

`rank_candidates` is an additional orchestration tool; it is not counted among the
20/24 domain tools. The architecture AST tests distinguish the `travel_tool` and
`shop_tool` decorators.

### Model responsibilities

- The generative model plans, converses, calls tools and explains results.
- Decision-1 returns structured numerical decisions:
  - `choice`: routing and associated probabilities.
  - `score`: probability-weighted ordinal scoring/ranking.
  - `noul`: a binary-probability judgment.
- Decision-1 **does not produce a prose rationale**.
- Its inference path is the account-level
  `/providers/microsoft/v1/systemone`, not Chat Completions or Responses.
- Confident routing forces the first specialist handoff. Since 2026-10-21 an
  uncertain route leaves the first handoff to the coordinator; a confident
  `coordinator` route still means clarification without specialist delegation.
- Ranking is restricted to 2-5 real, current owner/session cache IDs, not invented
  or cross-session identifiers.

Configuration names/defaults recorded in the example contracts:

| Setting | Default/meaning |
| --- | --- |
| `AC_TRAVEL_MULTI_AGENT` / `AC_SHOPPING_MULTI_AGENT` | `0`; independent per-app opt-in |
| `AC_DECISION_ENABLED` | `0` |
| `AC_DECISION_TIMEOUT_S` | `8` |
| `AC_DECISION_MIN_PROBABILITY` | `0.80` |
| `AC_DECISION_MIN_MARGIN` | `0.15` |
| `AC_DECISION_MAX_CALLS` | `8` |
| `AC_DECISION_RUBRIC` | `baseline` |
| `AC_DECISION_GUARDRAILS_MODE` | `off`; modes are `off`, `observe`, `enforce` |
| `AC_DECISION_MIN_SAFE_PROBABILITY` | `0.95` |
| `AC_DECISION_QUALITY_MIN_SCORE` | `3.0` |

Enabled guard modes reserve a call for final grading and buffer response text.
Inspect current configuration/code before changing defaults or budgets; this table
is a handoff snapshot, not a second configuration source.

### Authorization, consent and failure behavior

Decision action checks never replace deterministic domain authorization. Transaction
commit requires original-user approval in a **later turn**, bound to the relevant
contents and total through an expiring, single-use confirmation. Model output or a
specialist summary must not manufacture user consent.

The optional guards cover input/session context, tool results, specialist summaries
and the final response. Final factual grounding uses **same-turn domain evidence**,
not specialist summaries treated as authoritative facts.

A failed assessment after a write requires **reconciliation**. Do not claim the
write was rolled back or blindly retry it.

Native Foundry Memory was off in the recorded candidates. Cosmos profile
preferences are a separate mechanism; do not draw or describe those as native
Memory being enabled.

Official references verified during the architecture refresh:

- [Microsoft Learn: Decision models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision)
- [Microsoft Command Line: Decision-1](https://commandline.microsoft.com/microsoft-decision-1-model-foundry/)

## 5. What this session changed

| File/group | Change |
| --- | --- |
| [Flow generator](../architectures/_build_flow_diagrams.py) | Reworked the existing generator for the traced architecture; deterministic UTF-8 without BOM and LF output |
| [Flow contracts](../architectures/test_flow_diagrams.py) | Added four offline unittest cases: generated-source equality, XML references/bounds, topology/guard contracts and AST specialist/tool counts |
| [Travel drawing](../architectures/drawio/11-flow-travel.drawio) | Independent runtimes, specialist composition, typed Decision duties, consent, optional guards, reconciliation and rollout limits |
| [Shopping drawing](../architectures/drawio/12-flow-shopping.drawio) | Same architecture rules, with Shopping-specific specialists/tools |
| [Travel PNG](../architectures/img/11-flow-travel.png), [Travel SVG](../architectures/img/11-flow-travel.svg), [Shopping PNG](../architectures/img/12-flow-shopping.png), [Shopping SVG](../architectures/img/12-flow-shopping.svg) | Regenerated canonical exports |
| [Architecture README](../architectures/README.md) | Reading guide, backup link, evidence dates, official sources and regeneration/testing/export commands |
| [Blog](../blog/agentic-commerce-on-microsoft-foundry.md) | Dated refresh note and corrected descriptions of the two flows; historical measurements were not rewritten |
| [.gitignore](../.gitignore) | Include only four curated Foundry datasets; exclude editor `.bkp` files while retaining deliberate diagram backups |
| [This handoff](AGENT-HANDOFF.md), [conversation record](CHAT-HISTORY.md), [documentation index](README.md), [project README](../README.md) | Portable continuation material and entry links |

The successful architect run used **gpt-6-astra**. An earlier invocation failed
before startup because the configured Claude Sonnet 4.6 was unavailable. It did
not edit the diagrams. The user then explicitly authorized the alternative models.

### Original backups

The [timestamped backup directory](../architectures/drawio/backups/20261020-184848Z/)
contains both original drawings and both original PNG/SVG pairs. The originals were
copied before modification and hash-verified:

- Original Travel drawing SHA-256:
  `bbf4b45fff3aa94b85c5b66a6d0a067c7e1883ad35f56b4d6a7e8b2d1d1e8186`.
- Original Shopping drawing SHA-256:
  `ef2e3a478e3800c30f9154ac18e82c79a4613689337623cf931849f6f1a5bb6a`.

Do not replace these originals with refreshed versions.

## 6. Verification and its limits

### Performed in this session

- Four architecture contract tests passed after the diagram/generator changes.
- Native draw.io exports were regenerated and freshness-checked.
- A measured edge-label overlap was adjusted. The final four exports were
  regenerated, but **the last geometry adjustment was not remeasured** before the
  user took over verification.
- A whole-repository diagram check was blocked by unreadable OneDrive files.
  A narrower check against readable runtime source/manifests passed; it is not a
  substitute claim that the complete check passed.
- In the isolated export, the two cross-solution scorer suites passed:
  **62 passed in 4.21 seconds**. They exercised the four now-included datasets.
- No VS Code test controller was registered. The tests were therefore run with
  pytest in a dedicated local validation environment after the selected interpreter
  reported that pytest was missing. No application dependencies were changed.
- The five regenerated recovery images decode/parse successfully and their PNGs
  retain content near the lower edge with nonzero margins.
- All six original backup files are byte-identical in Git's staging index to the
  saved source-copy hashes, including both original drawings.
- All 135 local links checked across the new handoff/history and edited entry
  documents resolve in the export.
- The final selected-tree secret-pattern check passed for 464 text files with
  four exact synthetic-fixture allowances and no other findings. This is a local
  pattern check, not an exhaustive security audit or visual inspection of media.
- A **fresh clone from GitHub**, not a local folder copy, contained the 501 expected
  files, all four datasets and all six byte-identical backups. The same 62 scorer
  tests passed there in **11.29 seconds**, and the clone remained clean.

These are offline/static checks. No current live agent conversation, model-accuracy
evaluation, new UI-browser acceptance or Azure E2E acceptance was performed.

### Older evidence, not rerun here

The [rollout runbook](12-decision1-rollout-and-evaluation.md) records, among other
results, 760 affected offline tests, 154 guardrail controls, image protocol checks
and frontend checks. Preserve the dates, tested environments and limitations of
those results. Do not relabel them as fresh results from this export.

## 7. Recorded deployment state and release blockers

The latest deployment evidence read in this session is dated **2026-10-17**:

- D135 images were deployed to isolated D136 hosted/API candidates.
- The normal hosted routes remained Shopping 7 / Travel 6.
- Normal API routes remained revisions 23 / 24 at 100%.
- D136 candidates were hosted Shopping 9 / Travel 8 and API revisions
  `d136-ch1j` / `d136-ch19`; isolation is not customer acceptance.
- Four D139 production images include later protocol/guardrail corrections and
  passed the documented synthetic actual-image checks, but **were not deployed**.
- Native/authenticated acceptance and cloud E2E remained incomplete.
- Labelled development evaluation produced no usable model results. Authentication
  failures/timeouts and consumed requests remain evidence, not successes to erase.

Specific historical failures include HTTP 424 `session_not_ready`, a credential
failure, and HTTP 200 with terminal `response.failed` caused by missing original
user text. CLI exit 0 or HTTP 200 alone never proves agent success.

SDK authentication, native Memory/process/retention/identity gates, independent
label review and remaining isolated-deployment acceptance still require their
documented evidence and approvals. Recheck current cloud state before any future
cloud work; this file does not authorize deployment, promotion or replaying an
already-consumed sign-in/evaluation budget.

## 8. Export recovery and portability

### Selection and source integrity

The original OneDrive workspace had **no Git metadata**. The destination GitHub
repository was confirmed **private and empty**, with `main` as its default branch
and push permission. This is a new source snapshot, not preservation of an existing
local commit history. Recheck the remote immediately before a normal push; do not
force-push over intervening work.

The existing [release exporter](../scripts/release_export.py) provided the
Git-ignore-based file enumeration. The initial corrected selection was 502 files.
494 copied successfully with source/copy SHA-256 equality, totaling 301,027,059
bytes. Eight source reads failed because of OneDrive validation errors.

Exactly four curated inputs were newly allowed through the Foundry-cache ignore:

- [Travel routing/action/ranking dataset](../travel-concierge/.foundry/datasets/travel-decision1-v1.jsonl)
- [Travel guardrail dataset](../travel-concierge/.foundry/datasets/travel-decision1-guardrails-v1.jsonl)
- [Shopping routing/action/ranking dataset](../shopping-concierge/.foundry/datasets/shopping-decision1-v1.jsonl)
- [Shopping guardrail dataset](../shopping-concierge/.foundry/datasets/shopping-decision1-guardrails-v1.jsonl)

These are required test inputs, not a reason to commit the rest of Foundry's local
metadata, caches, results or credentials.

### Recovered assets

- [icon-b684188a.svg](../architectures/icons/icon-b684188a.svg) was recovered from
  the intact embedded SVG in the [icon contact sheet](../architectures/drawio/_icons.drawio).
  The decoded payload's SHA-256 is
  `b684188aefa0eaacc079d7f428f32edcf560fd48bb0b572774910a5f8ff81f20`,
  matching the icon's content-derived name.
- [10b PNG](../architectures/img/10b-sequence-shopping.png) and
  [10b SVG](../architectures/img/10b-sequence-shopping.svg) were regenerated from
  the unchanged [10b drawing](../architectures/drawio/10b-sequence-shopping.drawio).
- [10c PNG](../architectures/img/10c-flows-compared.png) and
  [10c SVG](../architectures/img/10c-flows-compared.svg) were regenerated from
  the unchanged [10c drawing](../architectures/drawio/10c-flows-compared.drawio).
- The [icon contact-sheet PNG](../architectures/img/_icons.png) was regenerated
  from its intact source.

The native PNG scales were 1.5 for 10b, 3 for 10c and 2 for the icons. Resulting
dimensions were 4310 x 5751, 5650 x 2668 and 3146 x 1462 respectively.
These are legitimate regenerated assets, **not byte-identical claims about the
unreadable original renders**. No drawing design was changed during this recovery.

### Still-open recovery issues

The two original `infra/main.bicep` files remain unreadable at this snapshot:

- Shopping: expected source length 31,651 bytes.
- Travel: expected source length 31,295 bytes.
- Both source timestamps are 2026-10-02 UTC.
- Normal reads and supported Cloud Files hydration failed with `0x8007017F`.
- Read-only placeholder metadata reports in-sync, zero modified bytes and zero
  locally available/validated bytes. The data is not present locally.
- Only these two files were pinned for hydration. No global OneDrive reset,
  forced dehydration, integrity bypass or fabricated replacement was performed.
- Checked project-local copies and VS Code history did not yield replacements.
- A WorkIQ recovery attempt could not initialize its connection.

Additional recovery attempts found older, hash-verified template snapshots in a
local historical archive. Those snapshots do **not** match the final source pins
and were not substituted. The exact original edit-log location and historical
temporary source directory are absent on this machine. An authenticated,
read-only download attempt for the exact OneDrive path timed out; no new sign-in
or permission change was attempted.

The user then explicitly approved publishing the available source with the gaps
documented. These are the **two absent infrastructure paths**, relative to the
repository root:

| Missing path | Expected bytes | Recorded final source SHA-256 |
| --- | --- | --- |
| `shopping-concierge/infra/main.bicep` | 31,651 | `01968f201303d6096693db671c0c54bc937729f520cdf51976307880a0a8b574` |
| `travel-concierge/infra/main.bicep` | 31,295 | `d2500ac7638f102bebfabde8e7b6c2731784d17b21913656daa2ad8266991fc7` |

The hashes come from the retained 2026-10-02 source checkpoint and agree with the
recorded final-edit metadata. **Restore authoritative originals before attempting
deployment.** The paths remain allowed by Git so recovered originals can be added
later. No empty success-shaped stubs or guessed infrastructure replacements exist.

The copied PowerPoint is an OLE/compound **encrypted package with a DRM transform**,
not an ordinary readable OOXML ZIP. The initial local secret scanner stopped with
`BadZipFile` at that artifact. That scan **did not pass**. Do not decrypt, remove
protection or publish this protected binary as a side effect of transferring code.
The [slide text](../presentations/agentic-commerce-on-microsoft-foundry.txt) and
[presentation source](../presentations/build_deck.py) are separately available.
The user approved keeping that binary out of the transfer. Its exact excluded
path is `presentations/agentic-commerce-on-microsoft-foundry.pptx`; a narrow ignore
rule now prevents accidental inclusion. The original file is unchanged, and its
copied binary is retained outside the Git root. No decryption or protection removal
was performed. The final selected tree was subsequently scanned successfully.

The follow-up scan covered 462 text files and found the protected binary plus four
matches in deliberate test controls. The latter were inspected: two explicitly
fake token fixtures and two invented instrumentation-key fixtures. Only those
exact file/rule/value combinations are eligible for a scanner allowance; test
directories are not blanket-exempted.

### Intentionally machine-local

Do not transfer real `.env` files, credentials, certificates, Azure/Foundry session
state, raw telemetry, logs, virtual environments, `node_modules`, build outputs or
private reviewer correspondence. The existing ignore rules remain the contract.
The deliberately timestamped diagram backups are part of the requested handoff.

The original workspace and isolated export are different directories. Do not
assume edits to one automatically reach the other. Compare/copy deliberately before
committing, and do not initialize Git inside the OneDrive source by accident.

[.gitattributes](../.gitattributes) normalizes text to LF. Source byte-copy hashes
can differ from a later normalized clone even when text content is unchanged.
Keep session copy/checksum evidence outside the Git root.

The [release verifier](../scripts/release_verify.py) expects an exporter-created
manifest and a synthetic parent `.env` sentinel. A plain Git clone is not that
packaging layout. Do not commit a manifest pointing to an absent/untracked sentinel
or announce a full release-verifier pass without its required inputs.

### Verified publication receipt

- Repository: [dhangerkapil/agentic-commerce](https://github.com/dhangerkapil/agentic-commerce).
- Visibility: **private**, checked again after the initial push.
- Branch: **main**.
- Initial source snapshot:
  [9f02d648410183e0ac90c59e6ed3c75917f5fb84](https://github.com/dhangerkapil/agentic-commerce/commit/9f02d648410183e0ac90c59e6ed3c75917f5fb84).
- The remote branch SHA matched the local commit, and a new clone from that remote
  matched the expected inventory and passed the focused tests.
- A documentation-only follow-up records these completed checks. Use
  `git log -2 --oneline` for the snapshot and its verification record rather than
  expecting the initial snapshot SHA to remain the branch tip.
- Both intended demo videos were accepted by GitHub. GitHub issued nonfatal
  recommendations because each is larger than 50 MiB; both are below the 100 MiB
  file limit. No video was dropped and no LFS/history migration was performed.

The transfer is complete **within the explicitly approved scope**. The missing
deployment templates and protected presentation remain omissions, not passed
deployment or presentation acceptance.

## 9. Starting on another machine

Clone the verified private repository:

```powershell
git clone https://github.com/dhangerkapil/agentic-commerce.git
Set-Location agentic-commerce
```

Authenticate to the private repository using the user's normal Git credential
manager or SSH configuration. Do not copy a token into a command, file or remote URL.

Use the existing per-solution setup documents. An offline Travel example from the
clone root is below. Replace the interpreter placeholder with an already-installed
Python >=3.11 executable; do not blindly invoke a Windows app-execution alias.

```powershell
$BasePython = 'C:\Path\To\Installed\Python\python.exe'
Set-Location travel-concierge
& $BasePython -m venv .venv
$Python = Join-Path (Get-Location) '.venv\Scripts\python.exe'
& $Python -m pip install -e '.[dev]'
Push-Location web
npm ci
npm run build
Pop-Location
$env:AC_OFFLINE = '1'
$env:AC_FORCE_MEMORY_STORE = '1'
$env:AC_API_HOST = '127.0.0.1'
$env:AC_API_PORT = '8099'
& $Python -m travel_concierge.api
```

For Shopping, use its own folder/environment, module `shopping_concierge.api` and
port `8098`. Offline mode uses real deterministic tools and simulated inventory;
it is not a proxy for model-quality or cloud-authentication acceptance.

For later live operation, configure approved local values from the root and
per-solution environment examples and re-establish the appropriate Azure/Foundry
identity. Do not copy another machine's credentials or assume recorded resource
addresses/rollout state are still current.

Focused reproducible checks, from the clone root with pytest installed in the
selected environment:

```powershell
& $Python -m pytest evaluations\tests\test_decision1_scoring.py evaluations\tests\test_decision1_guardrail_scoring.py -q
& $Python -m unittest architectures.test_flow_diagrams -v
```

These commands do not run model evaluations or deploy resources. For other changes,
run the relevant application suites and existing frontend type/build commands;
select tests for the behavior actually changed.

## 10. Continuation priorities

1. **Deployment prerequisites:** both infrastructure templates were restored from
   sync-conflict copies on 2026-10-21 and have deployed a second PoC estate. The
   originals with the recorded hashes remain unrecovered; do not substitute the older
   archived versions. The protected presentation remains deliberately local.
2. **Respect the user's review boundary:** they own final visual verification of
   the two refreshed flow diagrams. Retain the backup and generator contract.
3. **Establish a clean offline baseline on the next machine:** install declared
   dependencies, run focused controls and start both UIs against their own APIs.
4. **For future runtime enhancements:** trace and test both API and hosted entry
   points, both applications, tool ownership/consent, UI activity, telemetry and
   evaluators. Do not wire only one surface.
5. **For future live validation:** follow the dated rollout runbook, preserve
   failed attempts and request accounting, establish fresh authentication, and
   complete isolated candidate acceptance before any proposed traffic change.
6. **For Decision-1 evaluation:** retain dataset/query/context lineage, exact
   thresholds, safety false-accept and benign-block measures, and unknown-usage
   distinctions. Scripted scorer tests are not labelled live model accuracy.
7. **Keep documentation truthful:** update current sources and dates together;
   do not silently rewrite historical performance measurements or claim an
   independent review that did not occur.
8. **For the Visa rail:** keep it fail-closed until each piece has real evidence. Read an
   issued credential, verify the ceremony and report a reversal only against answers
   actually observed from Visa's sandbox. Pin tool schemas only after an authenticated
   discovery. Never send a request again after an uncertain outcome. Treat a future
   `initialize` 401 as an authentication failure to diagnose, not as proof that the
   signer is unregistered. Provider items are in the single final list, `VISA-REQUIREMENTS.md`, which the
   user sends by email; draft no new or second request.

No additional enhancement was requested or implemented during the export itself.
Get a concrete next enhancement from the user before changing product behavior.
