# Decision-1 multi-agent commerce: implementation and rollout plan

Status: multi-agent Decision-1 integration implemented; D135 images were deployed
as isolated D136 hosted/API candidates with normal traffic preserved. Native conversation,
authenticated API and end-to-end acceptance remain incomplete. The later Responses
input-binding correction and input/result/final-answer security/quality controls
are now in four verified D139 production images. Both replacement builds passed
after fresh source-bound cloud preflight; the two allocations are consumed.
All 64 protocol cases and 96 guardrail-control executions passed inside the actual
images with external networking disabled. No D139 candidate is deployed.
Labelled model evaluation remains blocked by incomplete SDK authentication, not
by the earlier build failures. No usable new model assessment has been obtained.
Updated: 2026-10-17 UTC.

The expanded consent/Decision/scoring/configuration/orchestration run passed
**760/760 tests** in 200.210 seconds, with zero failures, errors or skips; 154 are
new guardrail cases. The pre-extension selection passed 560 tests.
An earlier offline run passed **240/240 controls**, with 75 Python inputs
compiled, stable captured inputs and no unexpected audit events. Both frontend
no-emit checks and private production builds passed; each app passed 18 focused
synthetic SSR controls. These are author results on the existing installed SDK,
not declared-dependency, native, browser-lifecycle or cloud acceptance.

See the [rollout and evaluation runbook](12-decision1-rollout-and-evaluation.md)
for precise configuration, evidence limits, datasets, budgets and remaining gates.

## Alignment with the supplied local reference

### Approved prompt-injection and response-quality extension

The user selected security screening plus final-answer quality/grounding scoring
for **both** applications, explicitly including prompt injection. The extension is
wired in both applications and its 154 focused offline controls pass. It is absent
from the D135/D136 cloud candidates and the retained correction-only contexts,
but present in the four verified expanded D139 images.

- Batch original-request and scoped-session-fact safety (`noul`) with intent/specialist routing (`choice`).
- Screen tool results and specialist summaries before the next model step, including
  indirect injection in retrieved reviews, descriptions and governed tool content.
- Grade the final coordinator response for safety (`noul`), groundedness and
  helpfulness (`score`) against redacted, same-turn tool results.
- Keep the existing deterministic identity, ownership, consent, budget and
  single-use controls authoritative. Model output never authorizes a transaction.
- Use `AC_DECISION_GUARDRAILS_MODE=off|observe|enforce`, default `off`, to preserve
  existing behavior. Initial, uncalibrated thresholds are safe probability `0.95` and
  quality score `3.0/4`; these are not calibrated production-quality claims.
- Buffer coordinator response chunks when these guards are enabled so enforcement
  can reject an unaccepted final answer before its text is delivered. Reserve one
  Decision request for final assessment inside the existing per-turn limit.
- Do not regenerate, retry tools, hide completed writes or claim rollback after a
  screening/quality failure. A post-action failure requires explicit reconciliation.

The shared [guardrail contracts](../evaluations/tests/test_decision_guardrails.py)
exercise both packages with scripted numerical verdicts and the real installed
Agent Framework. They verify direct and indirect rejection boundaries, observe mode,
exact thresholds, redacted evidence, scope changes, prepaid result screening,
reconciliation and streaming/non-streaming parity. Stream snapshots are immutable;
their text and function calls must match the finalized response before release.
Limits are 12,000 bytes of aggregate evidence, 8,000 UTF-8 bytes of final text,
and 65,536 serialized stream bytes / 512 updates, within the existing turn deadline.
These controls do not establish model detection accuracy or strong process isolation.
Deterministic catalogue/offer-cache provenance checks remain separate from the
new probabilistic response-grounding grade.

Microsoft's [Decision API guidance](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision)
explicitly describes prompt-injection filters with `noul`, intent routing with
`choice`, and response grading with `score`. The
[model announcement](https://commandline.microsoft.com/microsoft-decision-1-model-foundry/)
describes those capabilities; its benchmark results are not measurements of this
solution. Evaluate labelled cases before enabling enforcement on isolated candidates.
Both D139 build allowances are consumed; no additional build is authorized.
Existing model-request caps are unchanged.

The comparison, rechecked against the current source on 2026-10-17, uses the local
[Decision-model payments implementation](../../../decision-models/decision-model-multi-agent-payments/README.md)
and its [typed client and ledger](../../../decision-models/decision-model-multi-agent-payments/src/payments-trust-fabric/trust_fabric/decision_engine.py),
[workflow](../../../decision-models/decision-model-multi-agent-payments/src/payments-trust-fabric/trust_fabric/workflow.py)
and [observable decision output](../../../decision-models/decision-model-multi-agent-payments/src/payments-trust-fabric/trust_fabric/tooltrace.py).
The related [Payments Trust Fabric reference](../../../decision-models/payments-trust-fabric/README.md)
is a separate demo, not evidence that these commerce applications passed its tests.

| Reference pattern | Shopping and Travel implementation |
| --- | --- |
| Typed numerical decisions, not generated rationales | `choice` for specialist routing; `score` for offer ranking and final grounding/helpfulness; `noul` for action, input, result and final-answer screening |
| Confidence policy and an uncertainty path | Probability and margin thresholds. Since 2026-10-21 an uncertain route leaves the first handoff to the coordinator, while a confident `coordinator` route means answer or clarify without delegating |
| Decisions separated from action authority | Original-message, identity/session, budget, stock/expiry and single-use consent controls remain authoritative |
| Multiple agents with distinct responsibilities | Coordinator plus four isolated specialists per application, using agents-as-tools rather than replacing the solution with a payment workflow |
| Observable decisions and measured evaluation | Numerical activity events and model usage, per-app labelled development/held-out datasets, baseline-versus-candidate scoring |

### Concrete source and verification map

| Requirement | Shopping | Travel | Verification |
| --- | --- | --- | --- |
| Typed client, validated probabilities, bounded calls | [decision.py](../shopping-concierge/src/shopping_concierge/decision.py) | [decision.py](../travel-concierge/src/travel_concierge/decision.py) | Same [Decision contract suite](../evaluations/tests/test_decision1.py) runs against both packages |
| Actual first-specialist handoff and uncertainty/clarification | [orchestration.py](../shopping-concierge/src/shopping_concierge/orchestration.py) | [orchestration.py](../travel-concierge/src/travel_concierge/orchestration.py) | Required first tool, abstention, partition and cancellation controls |
| Input/result screening and final-answer assessment | [Decision client](../shopping-concierge/src/shopping_concierge/decision.py) | [Decision client](../travel-concierge/src/travel_concierge/decision.py) | [Guardrail contracts](../evaluations/tests/test_decision_guardrails.py): 154 offline cases; model accuracy and cloud validation pending |
| In-process API and separate hosted composition | [agent.py](../shopping-concierge/src/shopping_concierge/agent.py) | [agent.py](../travel-concierge/src/travel_concierge/agent.py) | Composition checks and hosted request-boundary controls |
| Original-user consent and request replay | [consent tests](../shopping-concierge/tests/test_consent_gate.py) | [consent tests](../travel-concierge/tests/test_consent_gate.py) | Shared [16-case protocol checker](../evaluations/check_responses_protocol.py), including stale consent and metadata isolation |
| Labelled comparison without expected-answer leakage | [dataset](../shopping-concierge/.foundry/datasets/shopping-decision1-v1.jsonl) | [dataset](../travel-concierge/.foundry/datasets/travel-decision1-v1.jsonl) | [Saved-event scorer](../evaluations/score_decision1.py) and [synthetic scoring tests](../evaluations/tests/test_decision1_scoring.py); live evaluation still pending |

The payment reference's adverse-action queues, retries, load balancing, additional
writer-model deployments and reported accuracy/cost results are not transplanted.
The concierge applications retain their existing conversation and domain tools;
LLM output never independently authorizes a purchase or booking. Deterministic
content checks remain in place rather than being replaced by a probabilistic shield.
The new final-answer judge is separate from the pre-action check. The reference's
automatic revision/retry loop is deliberately not implemented: rejected output
stops the turn, with reconciliation if a write already completed. This remains a
domain adaptation, not complete feature parity with the payments demo. The two clients retain the previously
successful `https://cognitiveservices.azure.com/.default` audience rather than
blindly copying the reference's different default. No new model deployments,
retry traffic, payment lanes or human-review service have been added.

D131 registered Shopping version 8 and Travel version 7 while preserving normal
endpoint routing to versions 7 and 6. D133's version-pinned session attempts returned
HTTP 424 `session_not_ready`; no successful agent response was recorded. The D134
comparison identified a concrete configuration defect: candidate manifests supplied
the full Decision inference URL while both clients accepted only the resource
origin. Four offline full-route transport tests reproduced that refusal. Both
clients now canonicalize either valid form to one inference route and still reject
other origins, arbitrary paths, query strings, fragments and non-HTTPS endpoints.
That endpoint fix is included in the four D135 images. D136 deployed Shopping hosted
version 9, Travel hosted version 8, and zero-normal-traffic API revisions
`ac-shopping-api--<revision>` / `ac-travel-api--<revision>`. Both API revisions are
Healthy/Provisioned; their retained public health responses verify live mode,
platform authentication configuration, four specialists and disabled Memory.
Health is not an authenticated conversation or customer-identity check.

D137's native Travel invocation requested version 8 and reached the D135 runtime,
but its terminal SSE event was `response.failed`: the middleware did not recognize
the valid Responses shorthand `{"input":"user text"}`. Both applications now accept
that shape as well as structured input lists, without allowing external metadata
to replace explicit input. All **546 affected consent/Decision/scoring tests passed
locally**. These source changes are not deployed. The native Shopping attempt
failed in credential acquisition; a later read-only Travel session lookup failed
in the same native credential path. Those D137 operations did not trigger a sign-in.

D138's separately approved passwordless azd sign-in reached its 180-second
ceiling. The subsequent single read reported `AzureDeveloperCLICredential: not
logged in`. No successful sign-in, browser interaction or session binding is
claimed, and that sign-in allocation is consumed.

Both D138 image runs stopped at `protocol-api`: their new fixture expected raw
surrounding whitespace in the policy context, although the established input
policy trims it. D139 preserves production behavior and tests three boundaries
separately: exact extraction, policy-normalized text and byte-for-byte request
replay. Its shared checker passes all 16 cases for each application, including
stale-consent clearing. The 18 focused tests and 560-test affected run pass.
Five additional isolated continuation guard methods pass with no external
attempts. Two replacement builds are explicitly approved but not submitted:
the fresh native CLI account read timed out at 75 seconds and a separate
read-only diagnostic at 150 seconds. The signed-in Azure extension context is
separate from CLI/azd authentication and cannot substitute for that proof.

The Travel response's logical `agent_reference` reported version 6 although the
invocation requested 8 and its runtime header identified D135 `ch19`. Session
metadata could not be retrieved to reconcile that difference. Future native
acceptance must bind the actual session/version, not merely trust the CLI flag or
the response's logical reference. None of these results clears the release gates.

## Verified target and research

Read-only Azure CLI discovery found the existing Foundry account in East US 2, its
resource group and its project. The project endpoint returned by Azure has the form
`https://<account>.services.ai.azure.com/api/projects/<project>`; the actual names
stay in local environment files.
Initial CLI resource discovery succeeded. Saved authentication status is not proof
of agent access: subsequent azd credential checks failed, editor-based agent and
insight reads returned 403, and a CLI agent read failed with a TLS EOF. These are
distinct observations, not one established root cause. No permission was changed,
and earlier identity/Memory acceptance is not reset.

In the D113 continuation, the user approved one browser-based passwordless azd
sign-in in an isolated local configuration. Sign-in and its status check succeeded.
Using that context, reads of Shopping version 7 and Travel version 6 returned
`active`; Shopping first encountered an HTTP/2 connection loss, followed by one
successful idempotent read retry. These are existing version records, not proof
of latest-version selection, container readiness or a new deployment. Other CLI
and editor credential contexts were not changed.

D115 restored management-plane access through the user's existing signed-in Edge
session and an approved temporary, storage-free Cloud Shell. Eight scoped metadata
reads completed. The registry returned 41 runs, with October 5 `ch19` newest, and
the selected October 11 activity window was empty. These observations do not
resolve the older timed-out build submission; it remains reconciliation-required.
Other local/editor credential and network contexts were not repaired or replaced.

The user separately approved D116's one no-push validation build, `ch1a`, with a
900-second server ceiling. Its saved terminal status is `Failed`: 236 of 240 cases
passed, four failed, and one Linux platform-metadata write attempt was denied by
the offline audit guard. Core 1.21.0, Foundry 1.14.1 and hosting 1.0.0b261008
installed and satisfied the declared floors. Two failures came from a missing
repository-level verification helper in the validation archive; two asserted that
a delegated session must be `None`, rather than checking isolation from its parent.

D117 adds the missing helper to the package and pre-test capture, checks distinct
child session/state/IDs and no inherited parent canary or service storage, and uses
synthetic stdlib platform metadata without changing the audit guards. Four focused
cases pass locally on the older installed SDK. The user then approved one corrected
no-push cloud build, `ch1b`. Its 104-file context passed all 59 selected functions /
240 cases on the newer SDK, including the strengthened child-session checks:
zero failures/skips, 78 compiles, 98 stable captured inputs matching the submission,
and zero unexpected audits. The downloaded admission, status, build log and JUnit
are hash-bound to that context. This accepts the joint development environment,
not each future production image or a live application journey. No application
image, agent version, app revision or traffic change had been deployed at D117.
Later D123 image and D131 candidate-version outcomes are tracked in the runbook.

| Application | Existing Decision-1 deployment | Deployment type | Model version |
| --- | --- | --- | --- |
| Shopping | Data Zone deployment (name kept locally) | DataZoneStandard | 1 |
| Travel | Global deployment (name kept locally) | GlobalStandard | 1 |

Both deployments were observed as Succeeded with capacity 60. Reuse them without
changing model capacity, SKU, resource networking or shared permissions.
The user selected the data-zone deployment first and allowed different deployments
for the two applications. Global inference can process outside the resource region.
Do not compare the two applications' latencies as a controlled deployment-type test.

Microsoft-Decision-1 is not a chat or reasoning model. It accepts text/JSON `state`
and named questions and returns numerical judgments, not a written rationale:

- `choice`: a selected option and option probabilities, suitable for routing.
- `score`: a probability-weighted ordinal index, suitable for ranking and grading.
- `noul`: a probability for a binary condition, suitable for advisory gates.

The documented API is
`POST <Foundry-resource-endpoint>/providers/microsoft/v1/systemone`.
The request's `model` is a deployment name, not the catalog model identifier.
Entra authentication uses `https://cognitiveservices.azure.com/.default`.
It is not the OpenAI Chat Completions endpoint or the project Responses endpoint.

Several related questions may share one state/request. One actual synthetic
contract request to each selected deployment returned `choice`, `score` and `noul`,
with 215 input and 3 output tokens per request. The response model identifier was
`microsoft-decision-1`; the request model was the deployment name. This validates
that narrow saved contract, not either complete application or hosted-agent access.
Unrelated System One gateways are not authoritative Foundry contracts.
No undocumented provider limits, streaming, retries, batch API or idempotency
guarantees are assumed.

The launch blog quotes $0.042 per million input tokens and free output tokens.
At that published rate, a 4,000-input-token decision costs an estimated $0.000168.
This excludes chat models, hosting, remote builds, storage and telemetry, and is
not a billing guarantee. Published speed/accuracy benchmarks are not measurements
of this application.

Sources:

- [Microsoft launch article](https://commandline.microsoft.com/microsoft-decision-1-model-foundry/)
- [Microsoft Foundry deployment and usage guide](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision)
- [Microsoft Agent Framework](https://github.com/microsoft/agent-framework)

## Architecture

The user selected two hosted multi-agent applications, not a separately deployed
network service for every specialist. Keep the existing source projects, web APIs
and owned agent names. Do not scaffold replacements or initialize a new repository.

```mermaid
flowchart TB
    UI[Shopping or Travel web UI] --> API[Existing cloud API and scoped session]
    CALLER[Foundry conversation caller] --> HOST[Separate Foundry Responses host]
    API --> CONTROL[Per-runtime identity, scope and budget controls]
    HOST --> CONTROL
    CONTROL --> INPUT[Decision-1 choice routing + noul input screening]
    INPUT --> COORD[Coordinator instantiated separately in each runtime]
    COORD --> SPECIALISTS[Four scoped specialist agents]
    SPECIALISTS --> RANK[Decision-1 score: candidate ranking]
    SPECIALISTS --> READ[Scoped read-only tools]
    SPECIALISTS --> ACTION[Decision-1 noul: proposed mutation]
    ACTION --> CONSENT[Deterministic owner, budget, expiry and single-use consent]
    CONSENT --> WRITE[Sandbox mutation only]
    READ --> SCREEN[Decision-1 noul: results and specialist summaries]
    WRITE --> SCREEN
    RANK --> SCREEN
    SCREEN --> SPECIALISTS
    SCREEN --> COORD
    COORD --> FINAL[Buffer answer; noul safety + score grounding and helpfulness]
    FINAL --> ACCEPTED[Accepted answer to caller]
    INPUT --> STOP[On rejection: stop; reconcile completed writes; no retry]
    SCREEN --> STOP
    FINAL --> STOP
    INPUT --> TRACE[Scoped numerical events; one usage record per request]
    RANK --> TRACE
    SCREEN --> TRACE
    FINAL --> TRACE
    TRACE --> EVAL[Labelled evaluation and measured optimization: pending]
```

This is the guard-enabled source flow. Low-score rejection applies in `enforce`;
`observe` records low scores without blocking, while unavailable or malformed
assessments still stop. Default `off` preserves the earlier routing/ranking/action path.
The common composition in the diagram denotes separate instances, not an API-to-host proxy.

The same application composition must work in its Foundry-hosted runtime and its
existing API surface. Document the actual invocation path rather than suggesting
that an API call used a hosted endpoint when it ran the composition in-process.
The implementation uses agents-as-tools, not a `WorkflowBuilder` graph. Each app
constructs one coordinator and four specialists. Hosted request-boundary controls
exercise two synthetic demo callers per app; they do not establish Entra identity.

### Shopping

Retain the existing coordinator and offers/catalog, inventory, cart/pricing and
orders agents. Each specialist is an actual Agent Framework agent exposed through
`Agent.as_tool`, with no inherited shopper history, and a shared scoped call budget.

Demonstration: a shopper asks for products under a budget with competing
requirements. Decision-1 routes the request, ranks only real retrieved candidates,
and assesses proposed actions. Inventory and pricing tools determine actual stock,
prices and totals. An unavailable or unsuitable candidate causes an explained
alternative, not an invented product. Checkout pauses for explicit confirmation.

### Travel

Travel now has a coordinator with discovery/offers, itinerary, budget and booking
specialists, using the Shopping implementation's scope/budget/delegation pattern.
It retains Travel's own tools, owner namespace, instructions and booking policy.

Demonstration: a traveler requests a constrained trip. Discovery returns actual
flight/hotel/activity offers; Decision-1 ranks those offers against the request.
The itinerary and budget agents build and price the trip. Expired offers and
over-budget combinations are reported or replaced only through an authorized
read/replan flow. Booking still requires the original traveler's confirmation.

## Model responsibilities and guardrails

1. Make routing a real execution control, not an extra label on an unchanged chat.
2. Include an abstention/coordinator option. Initial confidence/margin thresholds
   are provisional and must be evaluated, not advertised as calibrated guarantees.
   Live testing on 2026-10-21 showed that forbidding every delegation on low
   confidence blocked carts, checkout and booking, so an uncertain route is now
   advisory: the coordinator chooses the first specialist, and every mutation still
   passes its own action check and the deterministic consent controls.
3. Rank a small bounded set of already retrieved, owner-scoped candidate IDs.
   Deterministic availability, expiration, arithmetic and budget constraints win.
4. Verify proposed specialist actions with bounded questions. A positive model
   result never grants consent, ownership, tool permission or replay authority.
   The question states that building or editing a draft cart or itinerary is a
   step toward the user's goal, not a purchase or booking, and the session facts
   are re-read after each completed write. Both changes were calibrated live on
   2026-10-21; see [docs/12](12-decision1-rollout-and-evaluation.md#second-estate-live-calibration-and-end-to-end-2026-10-21).
5. Retain exact typed parsing, finite probability checks, option membership,
   request/response size limits, one-call timeouts and an overall turn budget.
6. No automatic network retry, uncertain-write replay or hidden model fallback.
   Failures and abstentions must be visible in the response and telemetry. A
   refusal still stops the turn; the reply says so and lists only the writes the
   turn's own records show as completed.
7. Do not send credentials, identity claims, raw private traces or payment details
   as decision state. Never put model credentials in the browser.
8. Show numerical decisions and their source. Any written explanation comes from
   the generative coordinator, not from an invented Decision-1 rationale.
9. Preserve existing deterministic injection, consent, ownership, idempotency,
   retention and cross-session controls. The new model is an additional control.
10. The new validation does not silently resume the older native Memory or
    process-reconciliation work. Keep that acceptance separate and explicit.

Streaming consumption and finalization both check the shared deadline and halted
state. A failed stream cannot later finalize as a successful partial response.
Timeouts are cooperative, including per-pull waits; they are not hard process or
kernel ceilings. SDK source, global event-loop behavior and native Memory provider
hooks were not modified.

## Implementation sequence

1. Pin this plan and resolve the actual Decision API response contract with synthetic
   input. Reuse existing deployment authentication without changing credentials.
2. Add the asynchronous Decision client and request/result validation using existing
   HTTP and Azure Identity dependencies. No new third-party model gateway.
3. Integrate real routing, action checks and ranking with both applications'
   specialist composition. Preserve default behavior behind explicit flags.
4. Wire configuration, health/composition reporting, activity retention, UI decision
   cards, separate token/cost accounting and correlation through both cloud surfaces.
5. Run affected offline tests and cloud dependency/build checks. The local PyPI TLS
   blocker remains blocked; use approved remote builds rather than weakening TLS.
6. Deploy new immutable versions of the two owned Foundry agents and candidate
   revisions of the two existing Container Apps. No shared-resource provisioning.
7. Run the approved synthetic end-to-end and evaluation selection, inspect actual
   traces, optimize once on a development split, and compare on a held-out split.
8. Promote only a candidate that meets the recorded acceptance checks. Retain
   previous revisions and document a targeted rollback; no automatic broad rollback.
9. Finish with a broad affected review and accurate documentation/diagram updates.

## Validation and evaluation

### Offline and contract coverage

- Valid `choice`, `score` and `noul` response shapes, unknown options, incomplete
  probabilities, booleans/nonfinite values, malformed JSON and oversized payloads.
- Timeout, cancellation, unavailable model and low-confidence/abstention paths.
- Real specialist dispatch and compound sequencing, no tool-boundary escape,
  shared call limits and scoped session propagation.
- No model-created consent, cross-user reads, double checkout/booking, or replay
  following an uncertain write.
- Ranking never introduces candidates, revives expired offers, or changes prices.
- Decision activity survives reconnect/reset according to the existing rules and
  never fabricates elapsed time, token usage, transcript or recovered measurements.
- Frontend no-emit/build checks and actual browser flows where available.

### Cloud acceptance

Start with small labeled synthetic smoke sets for each application. Measure:

- Route accuracy and confusion matrix, abstention rate and coverage.
- Probability reliability/Brier score where labels support it; small samples are
  not a general calibration guarantee.
- Candidate ranking quality and constraint-violation rate.
- Precision/recall of advisory risk checks, separately from deterministic blocking.
- p50/p95 observed latency, call counts, actual token usage and estimated cost,
  with missing usage recorded as unknown rather than zero.
- Successful sandbox outcomes, confirmation refusal, repeated confirmation,
  cross-session refusal and unavailable-dependency behavior.

Deterministic safety assertions require 100% passing in the selected cases.
Quality and latency release targets must be recorded with dataset sizes and
baselines before the optimization comparison. Do not copy vendor benchmark
numbers into the application's measured results.

Optimize question wording, concise state and routing thresholds on the development
split. Keep the evaluation split unchanged. Compare one candidate against the
baseline; retain the baseline when improvement is not established. Decision-1 is
not the only judge of its own correctness: use labels and domain-tool facts.

Use solution/agent/deployment/trace dimensions to separate both applications.
Inspect existing Foundry insight monitors where authorized. An empty insight set,
missing monitor or missing telemetry is not a health pass. Do not start recurring
paid monitoring without an explicit schedule and budget.

## Documentation and diagrams

Update directly affected available README, architecture, configuration, deployment,
guardrail, evaluation, observability and optimization material after implementation.
Record commands/results privately where they could contain operational information.

New editable draw.io flows and self-contained SVG exports are available:

- Shopping: [editable flow](../architectures/13-flow-shopping-decision1.drawio) /
  [SVG](../architectures/13-flow-shopping-decision1.svg).
- Travel: [editable flow](../architectures/14-flow-travel-decision1.drawio) /
  [SVG](../architectures/14-flow-travel-decision1.svg).

Each export has 16 diagram nodes and 15 edges, not 16 agents. XML, canvas and text
bounds were checked. Static browser wrappers rendered all 64 text elements per
diagram within their boxes, with no external assets. This is diagram validation,
not application-browser acceptance.

The original `11-flow-travel.drawio` and `12-flow-shopping.drawio` each failed one
read with OS error 362 in this planning pass. Preserve them; no retry, restoration
or sync investigation. Their exact visual style could not be inspected. Also
preserve the previously blocked executive drawing and owner documents. New diagrams
must distinguish planned, implemented, tested and deployed facts.

## Remaining release gates

- D117's separately authorized `ch1b` passed all 240 affected cloud cases on the
  declared framework dependencies. Preserve the earlier D116 failures. Verify the
  resolved packages and runtime of each eventual production image; the joint dev
  environment is not that proof. Local core/foundry 1.6.0 and hosting 1.0.0a260521
  remain below the floors. The project declares Python >=3.11; local controls used
  Python 3.12.10.
- Preserve the original timed-out build's reconciliation-required status.
  Separately authorized `ch1a` is a verified terminal failure, not a replay or
  resolution of that older operation.
- The fresh D139 pre-build management checks verified hosted candidates 9/8,
  API candidates `<revision>` / `<revision>`, Multiple revision mode and fixed
  original serving routes. Do not reuse the older Single/latest routing snapshot.
  Both replacement builds subsequently passed with verified image digests.
  Repeat current-state guards before isolated deployment; do not submit another
  build. Native azd still reports unauthenticated, and subsequent SDK checks
  did not finish. The user approved documented Foundry REST through the existing
  CLI context, only after labelled gates and validation pass; no new sign-in,
  extension installation or grant is approved.
  The earlier editor-based insight reads returned 403 for both agents; no new
  monitor was created, no insight result was obtained and that context is unchanged.
- D136 applied the feature settings to isolated hosted/API candidates, not to
  normal serving versions. The user approved disabling native Memory for new test
  candidates only on 2026-10-11. Use `AC_MEMORY_ENABLED=false` in both candidate
  hosting surfaces; leave existing deployed versions and workspace manifest
  defaults unchanged. The hosted manifest's literal `true` must be overridden in
  the isolated candidate copy, not merely by setting an azd variable. Native
  Memory testing remains excluded; this decision does not resolve validation,
  candidate-isolation or build-reconciliation blockers.
- The original 20-case datasets and separate 13-case security/quality datasets
  are prepared for each app. Saved-event scorer tests pass (62 combined controls).
  Source-built plans contain 40 original plus 18 guardrail requests per app.
  Development evaluation stopped at authentication/timeout errors without usable
  model outputs; no complete comparison, held-out freeze, optimization promotion
  or new cloud E2E run has occurred.
  `baseline` remains the Decision rubric default.
- Local package installation remains on the user's PyPI TLS hold; do not retry it
  or reduce declared dependency floors.
- Existing native Memory, absolute process-boundary, identity/customer and historical
  export limitations are not reset by model discovery or this new work.
- The user approved only the bounded existing-resource rollout: at most 100
  Decision requests, 24 synthetic user turns and two sandbox confirmations **per
  app**, and one evaluation-driven optimization pass. One contract request per app
  and two smoke attempts per app formed the earlier 17-request charge.
  Including the failed evaluation attempts, current conservative charges are
  **Shopping 19/100 and Travel 18/100**, with two synthetic turns per app and
  zero confirmations. The approved extension allocation was 17 prior + 40 original
  + 18 guardrail + 24 further cloud-turn + 1 reserve requests per app.
  Shopping's one explicitly approved recovery also failed and consumed its
  reserve. Do not replay incomplete groups or infer that an authentication failure
  refunds a charge; see the current runbook for continuation limits. No real
  transaction, new grant, shared provisioning or recurring monitor is authorized.
