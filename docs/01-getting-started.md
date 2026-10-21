# Getting started

Two applications, one estate. This is the shortest path from a clone to something
running, then from something running to something you can measure.

Everything below works on Windows, macOS and Linux. Commands are written for a POSIX
shell; on Windows use Git Bash or substitute `.venv\Scripts\activate` for the
activation line.

---

## 1. Run it with no Azure account (5 minutes)

Offline mode swaps the model for a deterministic rule-based planner and keeps
everything else: the real tools, the real inventory, the real confirmation gate, the
real traces, the real evaluation harness, the real UI.

That is not a demo mode bolted on afterwards. It exists because of the structural
decision both solutions share — the Agent Framework enters at one seam, and
everything below it is plain Python. Offline mode is what that decision buys.

```bash
cd travel-concierge                      # or shopping-concierge
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

cd web && npm install && npm run build && cd ..

AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 AC_API_HOST=127.0.0.1 AC_API_PORT=8099 \
  python -m travel_concierge.api
```

Open <http://127.0.0.1:8099> and try:

> five days in Lisbon from Barcelona in November for two, budget 2000, no red-eyes

For Shopping the package is `shopping_concierge`, the port is `8098`, and the opening
line is:

> I need a laptop for video editing under $2,000

**How to tell you are offline.** Every API response carries `mode: "offline"` and so
does `GET /api/health`. Nothing in the UI hides it. Where a number in this repository
came from an offline run, the document quoting it says so — offline runs structurally
cannot measure token cost, and a zero reported as a measurement is worse than a gap.

---

## 2. Run the tests

```bash
python -m pytest tests/ -q
```

The suites run with no credentials and no network. A `conftest.py` fixture clears
every Azure endpoint from the environment before each test and resets the module-level
configuration, so a test cannot accidentally pass because your shell happened to be
pointed at a real resource.

Among them, in both solutions, is `tests/test_no_contamination.py`. It walks the whole
project tree and fails on any identifier belonging to the application in the
repository root, any identifier belonging to the *other* solution found inside this
one, any import crossing either boundary, and any tenant-specific resource name in a
file that ships. It reads the names to look for from the repository root's `.env` at
run time and never prints a value — a test that prints the thing it is protecting is a
worse leak than the one it caught.

---

## 3. Run the evaluation

```bash
AC_OFFLINE=1 AC_FORCE_MEMORY_STORE=1 PYTHONPATH=src \
  python evaluations/harness.py \
    --dataset evaluations/datasets/ac-travel-core.jsonl \
    --json /tmp/run.json --out /tmp/run.md
```

The harness drives every case in the dataset through the real agent and grades
fourteen dimensions against what the case declared it expected. It exits non-zero when
any case fails, which is the normal state of an honest dataset — see
[Evaluation](04-evaluation.md) for what each dimension rests on and why two of them
report *not measurable* offline rather than passing.

Useful flags: `--only CASE_ID`, `--category "happy path"`, `--json`, `--out`.

To compare two runs — the whole point of the optimization loop — use the shared
comparison tool:

```bash
python ../evaluations/compare_ab.py /tmp/baseline.json /tmp/optimized.json --out /tmp/ab.md
```

It refuses to compare runs whose execution mode, model, dataset or solution differ,
because then the difference between them is not the prompt.

---

## 4. Point it at Azure

Configuration comes from two files and nothing else. The repository root's `.env` holds
the addresses of infrastructure the two solutions genuinely share — subscription,
resource group, Foundry project, Cosmos account, Search service, Application Insights.
Each solution's own `.env` holds everything specific to it. You do not need to set the
names: they are defaulted in `config.py` and listed in each solution's `.env.example`
so that a `grep` answers "what can I change?" without reading code.

```bash
cp .env.example .env                 # repository root: ten shared addresses
cd travel-concierge
cp .env.example .env                 # this solution: everything else, all optional
python -m travel_concierge.api
```

Nothing above the repository root is read. That is worth stating because it briefly was
not true, and the failure mode was unpleasant: the loader reached one level up into the
directory that happened to contain the project during development, so a clone on its own
machine came up with no addresses at all and reported it much later as a 404 from an
endpoint nobody had configured. `test_config.py` in both solutions puts a live `.env` one
level above the project root and proves it is never opened.

Authentication is `DefaultAzureCredential` throughout — no keys, no connection
strings, nothing to rotate. `az login` is enough locally; a managed identity is enough
in a container. The one secret in the system is the Application Insights connection
string, and in a hosted container the platform injects it.

### The sharp edge, stated once

A process environment outranks both files, which is correct — it is how a hosting
runtime and `azd` pass configuration in — and it is the one way this goes wrong:

```bash
set -a; . ./.env; set +a
```

Sourcing this repository's root `.env` is safe, because it holds only the ten shared
addresses and not one name either solution owns. Sourcing *another* project's `.env` is
not: it exports that application's database name and agent name into your shell, and
every process started from it inherits them. Both solutions refuse to start in that
state rather than write into somebody else's database — the host exits, and
`/api/health` reports the offending names under `foreign_names`.

The check is a namespace test, not a blocklist — it does not know which other
workloads exist, only which names are ours. The agent name is the one that matters
most: creating an agent version upserts on the name across the whole Foundry data
plane, so a collision silently replaces someone else's deployed agent and reports
success.

Set it as `AC_AGENT_NAME`. The older `FOUNDRY_AGENT_NAME` still resolves, so an
existing `.env` keeps working, but it is not the one to reach for: Foundry reserves the
`FOUNDRY_` and `AGENT_` prefixes for variables it injects into hosted containers, and a
deployment may not declare them. The name the platform forbids you to set is a poor
choice for the setting that decides whose agent you overwrite.

Open a fresh shell, or unset the variables listed under `OWNED` in `.env.example`.

---

## Where to go next

| If you want to… | Read |
|---|---|
| Understand what the agent actually does per turn | [The agentic lifecycle](02-agentic-lifecycle.md) |
| Find a slow turn or a failed tool call in production | [Observability](03-observability.md) |
| Know what the pass rates mean | [Evaluation](04-evaluation.md) |
| See a measured before/after, including what got worse | [Optimization](06-optimization.md) |
| Deploy it | [Deployment](09-deployment.md) |
| Understand a design choice | [Decisions](10-decisions.md) |
