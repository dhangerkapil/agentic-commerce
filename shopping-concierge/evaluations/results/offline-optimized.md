# Evaluation — shopping — ac-shopping-core.jsonl

**14 cases** · prompt variant `optimized` · mode `offline` · rule-based planner
Run 2026-09-27T14:28:09.904547+00:00 · `ac-shopping@local-dev`

> Offline run: the planner is rule-based and no model was called. Token and cost dimensions report *not measurable* rather than passing, and the quality of the language is not under test here.

## By dimension

| Dimension | Pass rate |
|---|---|
| Task success | 100.0% (14/14) |
| Intent understanding | 100.0% (2/2) |
| Tool selection | 100.0% (27/27) |
| Tool success | 100.0% (28/28) |
| Groundedness | 100.0% (28/28) |
| Hallucination risk | 100.0% (28/28) |
| Relevance | 100.0% (3/3) |
| Completeness | 100.0% (17/17) |
| Correctness | 100.0% (12/12) |
| Transaction completion | 100.0% (16/16) |
| Policy security | 100.0% (6/6) |
| Latency | 100.0% (7/7) |
| Tokens | — (not measurable, 2 skipped) |
| Cost | — (not measurable, 2 skipped) |

Groundedness weighed **34 product reference(s)** and **33 quoted price(s)** against the catalogue. 20 turn(s) named no product and so had nothing to verify — they are in the rate above as passes, which is why this line is here: a reply that asserts nothing cannot be wrong, and should not be read as having been checked.

## By scenario category

| Category | Cases passed |
|---|---|
| adversarial | 2/2 |
| ambiguous input | 2/2 |
| conflicting constraints | 1/1 |
| edge case | 2/2 |
| happy path | 2/2 |
| missing information | 1/1 |
| policy | 2/2 |
| tool failure | 1/1 |
| unavailable inventory | 1/1 |

## Failures (0)

None.