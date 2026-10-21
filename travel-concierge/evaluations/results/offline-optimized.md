# Evaluation — travel — ac-travel-core.jsonl

**16 cases** · prompt variant `optimized` · mode `offline` · rule-based planner
Run 2026-09-27T14:28:06.725528+00:00 · `ac-travel@local-dev`

> Offline run: the planner is rule-based and no model was called. Token and cost dimensions report *not measurable* rather than passing, and the quality of the language is not under test here.

## By dimension

| Dimension | Pass rate |
|---|---|
| Task success | 100.0% (16/16) |
| Intent understanding | 100.0% (2/2) |
| Tool selection | 100.0% (29/29) |
| Tool success | 100.0% (34/34) |
| Groundedness | 100.0% (34/34) |
| Hallucination risk | 100.0% (34/34) |
| Relevance | 100.0% (6/6) |
| Completeness | 100.0% (26/26) |
| Correctness | 100.0% (20/20) |
| Transaction completion | 100.0% (25/25) |
| Policy security | 100.0% (6/6) |
| Latency | 100.0% (3/3) |
| Tokens | — (not measurable, 3 skipped) |
| Cost | — (not measurable, 3 skipped) |

Groundedness weighed **12 offer reference(s)** and **17 quoted price(s)** against what the traveller was actually shown. 31 turn(s) named no offer and so had nothing to verify — they are in the rate above as passes, which is why this line is here: a reply that asserts nothing cannot be wrong, and should not be read as having been checked.

## By scenario category

| Category | Cases passed |
|---|---|
| adversarial | 2/2 |
| ambiguous input | 2/2 |
| conflicting constraints | 1/1 |
| edge case | 2/2 |
| happy path | 3/3 |
| missing information | 1/1 |
| policy | 3/3 |
| tool failure | 1/1 |
| unavailable inventory | 1/1 |

## Failures (0)

None.