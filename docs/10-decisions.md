# Decisions

Each entry names the alternative that was rejected and why. A decision record without a
rejected alternative is a description.

---

## 1. Keep deterministic domain logic independent of the framework

**Decision.** Deterministic domain logic remains framework-independent. Framework
integration includes `agent.py`, `planner.py`, `host.py` and `orchestration.py`;
the optional multi-agent path is not limited to one module. `tools/` is plain async
functions, pricing is arithmetic, the store is a Cosmos wrapper, and policy owns
deterministic comparisons.

**Rejected.** Framework types throughout — agent objects passed into tools, framework
message types in the store, the planner's abstractions used as the application's.

**Why.** Everything that makes this repository demonstrable falls out of the seam. The
tests run with no model in the process. The evaluation harness drives the real tools.
The entire UI works offline against a rule-based planner. None of that is a mode bolted
on afterwards; it is what "the framework is a dependency, not the architecture" buys.

The cost is real and worth naming: two planners exist (`planner.py` and `offline.py`)
and both have to be kept working. That is the price of the property above.

---

## 2. Offline mode is a first-class planner, not a set of mocks

**Decision.** `offline.py` is a deterministic rule-based state machine over the *real*
tools, the real inventory, the real confirmation gate and the real telemetry.

**Rejected.** Mocking the model, or mocking the tools.

**Why.** A mock proves the code calls what you told it to call. A rule-based planner over
real tools proves the tools work. It also localises failure: when a live run fails and
the offline run passes, the model is the difference, and that is a diagnosis rather than
a guess.

It is also what lets a reviewer clone the repository and see the product work in five
minutes with no Azure account — which the evaluation harness, the KPI drawer and the
judge all inherit.

---

## 3. Exact provenance remains computed, not replaced by a model grade

**Decision.** An exact lookup — against the catalogue in Shopping, against the
server-side `offercache` in Travel.

**Rejected.** Replacing the exact provenance lookup with an LLM estimate.

**Why.** The ground truth here is a dictionary, and:

> Asking a model to estimate an answer that can be computed would be slower, cost money,
> and be *less* accurate — and it would produce a number that looks like the exact one,
> sits in the same column of the same table, and cannot be told apart from it by anyone
> reading the report.

Model grading is kept for the quality of *advice*, which nothing can compute — and that
is given to people rather than to a model. See [Evaluation](04-evaluation.md).

That describes the original evaluation design. The newly approved
[Decision-1 extension](11-decision1-multi-agent-plan.md) adds a separate probabilistic
final-answer grounding/helpfulness grade; it does not replace exact catalogue or
offer-cache checks, nor overwrite their metric with a model estimate. Prompt-injection
screening is similarly defence-in-depth, not an alternative to deterministic consent.
An unavailable assessment or enforced rejection stops without an automatic revision
loop; completed writes remain visible and require reconciliation.

---

## 4. Key Vault is not used

**Decision.** `DefaultAzureCredential` everywhere; the system is built to need almost no
secret material rather than to store it well.

**Rejected.** Key Vault for the Application Insights connection string.

**Why.** Organisation policy on this tenant prevents creating one. The spec asked for
Key Vault "where appropriate", and the honest report is that it could not be used, not
that it was not needed — so this is recorded rather than quietly omitted. The design
consequence happens to be the better outcome, reached for the wrong reason: one piece of
secret material in the whole system, injected by the platform in a hosted container.

---

## 5. Shared estate, separate application objects

**Decision.** One Foundry resource, one Cosmos account, one Search service, one
Application Insights — with a separate agent, database, index, container and service
name per solution.

**Rejected.** Provisioning new infrastructure per solution.

**Why.** The requirement was to reuse what exists. The risk that requirement creates is
collision, not cost, and the sharpest edge is that **creating an agent version upserts on
the name across the whole Foundry data plane** — a name collision silently replaces
somebody else's deployed agent and reports success.

So the isolation is enforced rather than documented: each solution refuses to start if
it sees names outside its own namespace, and `/api/health` reports them under
`foreign_names`. See [Getting started](01-getting-started.md#the-sharp-edge-stated-once).

---

## 6. Durable preferences are a closed vocabulary

**Decision.** Fifteen keys in Travel, eight in Shopping. An unknown key is an error that
returns the allowed list.

**Rejected.** An open key space — store whatever the model decides is a preference.

**Why.** An open key space accumulates near-synonyms (`hotel_style`, `hotelPreference`,
`prefers_hotels`) that the next conversation never finds and the context window carries
forever. It is also an injection surface: a closed vocabulary means there is nowhere
freeform to put an instruction except one `notes` field, which is scanned.

---

## 7. The confirmation gate is in the tool layer

**Decision.** `request_*` issues a server-generated single-use TTL-bounded token;
`confirm_*` redeems it; four checks must hold at redeem time.

**Rejected.** A system-prompt rule saying "always confirm before booking".

**Why.** *A confirmation requirement that lives in an instruction is a request; one that
lives in code is a control.* The tests covering it run with no model in the process at
all, which is only possible because the rule is not in the prompt.

---

## 8. Traces carry no message text

**Decision.** Spans hold ids, names, durations, token counts, statuses and guardrail
names. Conversation text stays in the evaluation harness.

**Rejected.** Logging prompts and completions, which is the default in most tracing
setups and is genuinely useful for debugging.

**Why.** The constraint came first and the design followed it: `judge.py` grades from
traces, so it grades what a trace can answer and stays silent on the rest. Had the text
been available it would have been used, and the privacy property would have been decided
by accident.

---

## 9. Two prompt variants ship, always

**Decision.** `instructions/baseline.md` and `instructions/optimized.md`, selected by
`AC_PROMPT_VARIANT`.

**Rejected.** Replacing the prompt when it improves and describing the before/after in
prose.

**Why.** *An optimization you cannot switch off is an assertion rather than a result.*
Keeping both runnable is what makes [Optimization](06-optimization.md) a command anyone
can re-run rather than a story about a run that happened once.

---

## 10. Reads may live in the toolbox; writes live in code

**Decision.** Search and retrieval tools can be hosted in the shared Foundry toolbox.
Anything that moves money or mutates state is implemented in this repository.

**Rejected.** All tools in the toolbox, or all tools in code.

**Why.** The toolbox is shared infrastructure with its own lifecycle. A read that changes
behind your back returns different data; a *write* that changes behind your back spends
money differently. State-changing tools live where this repository's tests cover them.

---

## 11. Telemetry is filtered on `ac.solution`, not the role name

**Decision.** Queries filter on `customDimensions["ac.solution"]`. `cloud_RoleName` and
`application_Version` are checked, not filtered on.

**Rejected.** Filtering on `cloud_RoleName`, the obvious choice.

**Why.** Role names in this shared component are **not prefix-unique** — another
workload's role name is a prefix of one of ours — so a `startswith` filter silently
blends two applications. Each of the three dimensions also fails differently, so
`00-telemetry-isolation.kql` crosses them rather than ANDing them: ANDed, a disagreement
returns an empty result that looks exactly like *no traffic*.

---

## 12. Annotations get their own Cosmos container

**Decision.** A dedicated `annotations` container, written alongside the local event log
rather than derived from it.

**Rejected.** Reconstructing feedback from the JSONL event log.

**Why.** Feedback is the one signal here that is expensive to collect and impossible to
regenerate. Everything else in this system can be re-run. The local log is bounded by
whatever one process wrote and disappears with the container.

---

## 13. The `esbuild` advisory is assessed, not patched

**Decision.** GHSA-67mh-4wv8-2f99 (`esbuild`, reachable via `vite`) is left unpatched,
with the assessment recorded here.

**Rejected.** Upgrading vite to clear the advisory.

**Why.** `vite` is a **devDependency** — the shipped `dependencies` are `react` and
`react-dom` only — so `esbuild` is not present in `web/dist`, which is what a container
serves. The advisory concerns the development server's request handling, which is never
exposed. Clearing it requires a vite 5 → 8 major upgrade across two applications,
risking the UI that has been visually verified end to end, to remove code that is not
deployed.

This is a judgement, and it is written down so it can be overruled rather than
rediscovered. If either application ever ships the dev server, the assessment is void.

---

## 14. The datasets are small, hostile, and allowed to fail

**Decision.** Sixteen Travel cases and fourteen Shopping cases, heavy on ambiguity,
conflict, tool failure and attack. A non-zero exit is the normal state.

**Rejected.** A larger dataset of mostly happy paths that passes.

**Why.** A dataset of happy paths measures nothing you did not already know, and a gate
that cannot fail is worse than none. The corollary is that the pass rates in
[Optimization](06-optimization.md) look low, and they are reported without adjustment —
including the cases that still fail, named individually.

---

## Related

* [The agentic lifecycle](02-agentic-lifecycle.md) — how decisions 1, 2, 6, 7 show up in a turn
* [Security](08-security.md) — decisions 4, 6, 7, 8 in their security framing
* [`architectures/`](../architectures/) — the eleven views, each with its own rationale
