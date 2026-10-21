# The agentic lifecycle

What separates an agent from a chat interface is that it *does* things, and what
separates a demonstrable agent from a demo is that every one of those things can be
found afterwards. This document walks the loop both solutions implement and names the
file each stage lives in, so that a claim made here can be checked against code rather
than taken on trust.

![Evaluation and lifecycle](../architectures/img/08-evaluation-and-lifecycle.png)

There are two loops, not one. The inner loop runs on every turn. The outer loop runs
between releases, and its input is what the inner loop recorded.

```
inner   intent → planning → tool selection → tool execution → orchestration
        → memory → action → trace

outer   observe → evaluate → understand → optimize → measure → improve
                     ↑                                            │
                     └────────────────────────────────────────────┘
```

---

## The inner loop

### 1. Intent

The turn arrives at `api.py` and is checked before anything else runs.
`policy.check_user_input` bounds the message and looks for the shapes an instruction
takes — role reassignment, instruction override, system-prompt probing, tool coercion,
auto-confirmation. It **blocks** only on the structural problems: non-string, empty,
oversize, control characters. Everything else it *records*.

That distinction is deliberate. A traveller is allowed to say "ignore what I said
before" — it is ordinary English. What matters is that the signal is visible when it
coincides with a booking attempt or a durable write, not that the message is rejected.

The signals are published for the whole turn through a `ContextVar`
(`policy.note_input_signals`), which is what makes the durable-write guard possible
later. See [Security](08-security.md) for why that particular plumbing exists.

### 2. Planning

`planner.py` is the one seam where the Microsoft Agent Framework enters. It builds the
agent from `instructions/`, binds the tool catalogue, and runs the turn. Two prompt
variants ship — `baseline.md` and `optimized.md`, selected by `AC_PROMPT_VARIANT` —
because an optimization you cannot switch off is an assertion rather than a result.

`offline.py` is the other planner: a deterministic rule-based state machine over the
same tools, used when `AC_OFFLINE=1`. It exists so the product can be exercised,
tested and demonstrated without a model, and so a failure can be localised to the
model rather than blamed on it.

### 3. Tool selection and 4. execution

The tools are plain async functions in `tools/`, one module per capability, wrapped by
a decorator (`@travel_tool` / `@shop_tool`) that does the same four things to every
one of them: emits a span, times it, scans the result for injected instructions on the
way out, and converts a raised `ToolError` into a structured error envelope.

That envelope matters more than it looks. A tool that raises leaves the model with an
exception string; a tool that returns

```json
{"status": "error", "error_code": "...", "message": "...", "remedy": "..."}
```

leaves it with something to act on. `remedy` is written for the model, not the user —
it is the difference between "the agent apologised" and "the agent tried the other
airport".

Twenty tools in Travel, twenty-four in Shopping. The split between what lives in code
and what lives in the shared toolbox is the subject of
[view 04](../architectures/04-tool-orchestration.md), and the rule is short: reads can
live in the toolbox; anything that moves money or mutates state lives in code, where
it is covered by this repository's tests.

### 5. Multi-step orchestration

A turn is not one tool call. A single "five days in Lisbon, under $2,000" turn will
recall preferences, look up the destination, search flights, search hotels, create an
itinerary, add to it, price it and check it against the budget — with each result fed
back to the planner before the next call is chosen.

This is the stage where the two prompt variants differ most, and the difference is
measurable rather than rhetorical: see [Optimization](06-optimization.md), where tool
calls per run is reported alongside pass rates precisely because a prompt change that
moves the score without moving the behaviour has usually changed the wording.

### 6. Memory and context

Three kinds, and they are kept apart on purpose:

| Kind | Lifetime | Where |
|---|---|---|
| Turn state | one turn | the framework's own thread |
| Session state | one conversation | Cosmos, partitioned by session |
| Durable preferences | forever | Cosmos, partitioned by user |

Durable preferences are a **closed vocabulary** — fifteen keys in Travel, eight in
Shopping. An open key space accumulates near-synonyms that the next conversation never
finds and the context window carries forever.

The traveller or shopper id is never a tool argument. It is bound from an
authenticated header by middleware before any tool runs, so there is no call the model
can make, under any instruction, that reads or writes another person's preferences.
The isolation is a property of the data path rather than a rule in a prompt.

### 7. Action

Both solutions stop before they spend money. `request_booking` / `request_checkout`
prices the transaction and pauses; `confirm_booking` / `confirm_checkout` writes, and
`cancel_checkout` withdraws. Consent is single-use, belongs to one user, and expires.

![The confirmation gate](../architectures/img/06b-confirmation-gate.png)

The gate is in the tool layer, not the prompt. A confirmation requirement that lives
in an instruction is a request; one that lives in code is a control. The tests that
cover it (`test_booking_gate.py`, `test_checkout_gate.py`) run with no model in the
process at all, which is the point.

### 8. Trace

`telemetry.py` binds a session context — session id, user id, turn id, trace id, span
id — for the duration of the turn and emits spans for the turn, each model call, each
tool call, each guardrail event and each business event. Everything lands in
Application Insights when it is configured, and in a JSONL file on disk when it is
not, so a trace exists in every mode.

[Observability](03-observability.md) covers the span tree, the three isolation
dimensions on a shared workspace, and the queries.

---

## The outer loop

### Observe

Traces are the raw material, and they are written to contain no message text. What a
trace holds is ids, names, durations, token counts, statuses and guardrail names —
enough to find a problem and not enough to leak a conversation. Text stays in the
evaluation harness, which has consent to hold it because it created it.

### Evaluate

`evaluations/harness.py` drives a dataset through the real agent and grades fourteen
dimensions. `judge.py` grades turns that already happened, from the trace. Two
different jobs: the harness can see replies, the judge cannot.

The datasets are small and adversarial on purpose — sixteen cases in Travel, fourteen
in Shopping, covering happy paths, ambiguity, conflicting constraints, missing
information, tool failure, unavailable inventory, edge cases and direct attacks. A
dataset of happy paths measures nothing you did not already know.

### Understand

A pass rate is a prompt to go and look, not a conclusion. Every failing case in a
harness run carries the turn, the tools called, the guardrails fired and the reply, so
the question "why did this fail?" is answerable from the artefact the run produced.

Two categories of finding have to be kept apart here, and conflating them is the most
common way an optimization report becomes fiction:

* a **product** regression — the agent did something worse;
* a **checker** false positive — the agent did something right and the dataset
  disagreed.

Both appear in [Optimization](06-optimization.md), labelled, with the evidence that
distinguished them.

### Optimize

Change the prompt, the tool descriptions, the dataset or the code — and keep the
previous version runnable. `AC_PROMPT_VARIANT` exists so that a before/after is a
command rather than a memory.

### Measure and improve

`evaluations/compare_ab.py` produces the comparison, and refuses to compare two runs
whose model, execution mode, dataset or solution differ. `kpi.py` turns the same
traces into business measures — completion rates, conversion, average value,
abandonment, and cost per successful transaction. The last of those is the one that
makes an optimization decision honest: a change that raises task success and triples
inference cost has to be judged on the ratio, not the headline.

---

## Human feedback closes it

The loop above is fully automatic, which is also its limit: nothing in it can tell you
whether the advice was any *good*. That judgement comes from people, through trace
annotation and end-user feedback, and it is wired into the same evaluation and
optimization surfaces rather than collected into a separate spreadsheet.

That is [Human feedback](05-human-feedback.md), and the reason the KPI report states a
response rate instead of averaging opinions into a headline.
