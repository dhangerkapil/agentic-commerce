# Stored evaluation runs — Travel

| File | What it is |
|---|---|
| `offline-baseline.json` / `.md` | Full offline run, `AC_PROMPT_VARIANT=baseline`, 16 cases |
| `offline-optimized.json` / `.md` | Full offline run, `AC_PROMPT_VARIANT=optimized`, 16 cases |
| `offline-comparison.md` | `compare_ab.py` over the two above |

Reproduce with no Azure credentials and no cost:

```bash
cd travel-concierge
for v in baseline optimized; do
  AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 AC_PROMPT_VARIANT=$v PYTHONPATH=src \
  python evaluations/harness.py --dataset evaluations/datasets/ac-travel-core.jsonl \
    --json evaluations/results/offline-$v.json --out evaluations/results/offline-$v.md
done
python ../evaluations/compare_ab.py evaluations/results/offline-baseline.json \
  evaluations/results/offline-optimized.json --out evaluations/results/offline-comparison.md
```

---

## Read the 100% as a warning, not a result

Every dimension in both arms scores **100%**, every case passes, and the comparison
reports `=` on all fourteen rows. None of that is a quality claim, and the artefact says
so in its own header: `model: rule-based planner`.

Offline there is no model. The planner is a deterministic state machine that calls the
tools the dataset expects, so it satisfies the checks by construction, and the prompt
variant — the entire subject of the A/B — has nothing to act on. Two arms that differ
only in a prompt no component reads are the same run twice.

The same dataset, run **live**, scores `task_success` **6.2% (1/16)** on the baseline arm
and **18.8% (3/16)** optimized. Same sixteen cases, same checks, same harness.

**A 100% pass rate and a 6.2% pass rate here are measurements of different things.** The
offline arm measures whether the plumbing still works: the dataset parses, the tools
bind, the state machine reaches a terminal state, the checks evaluate, the JSON
serialises, the comparison renders. That is worth running on every change and worth
storing, and it is all it is worth.

What the offline run cannot see: whether the agent *chose* the right tool, whether the
reply was grounded in what the tool returned, what it cost, or how long a real model
took. `tokens` and `cost` report `— (not measurable)` rather than zero, because the
harness refuses to score a dimension it cannot observe — see
[`harness.py`](../harness.py) lines 152-160.

The live figures, the A/B that produced them, and the variance between two live runs of
the *same* configuration are in [`../../../docs/06-optimization.md`](../../../docs/06-optimization.md).
Those runs are not stored here: they are live-model runs whose raw output was not
retained, which is recorded honestly in
[`../../../FINAL_VALIDATION_REPORT.md`](../../../FINAL_VALIDATION_REPORT.md) rather than
papered over.
