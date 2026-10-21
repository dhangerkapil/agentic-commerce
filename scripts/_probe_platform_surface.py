"""One live turn, with the toolbox, the skills and the memory store all attached.

Validation, not a feature. It exists because "the toolbox is created" and "the agent
can use the toolbox" are different claims, and only the second one is worth writing in
a report. It builds the real agent against the real project, asks one question that
needs web context, and prints what the platform actually contributed.

What it prints is deliberately laddered, because the rungs are not the same claim:

* **configured** — ``toolbox_active`` / ``memory_active``. Settings predicates: this
  process *will try*. Printed, but never as evidence of anything having happened.
* **constructed** — ``agent.composition()``. What each builder observed: ``disabled``,
  ``failed``, ``empty``, ``entered``. ``entered`` means a client context opened, and
  that is its ceiling — no request has been made at that point.
* **operated** — the ``memory`` and ``tool`` events from the turn. A lookup that
  returned memories, an update the service accepted, a toolbox tool that ran. This is
  the only rung that supports a sentence containing the word "works", and the only one
  worth pasting into a report.

Degradation reads the same way: a ``memory_operation_failed`` guardrail with
``composition()["memory"] == "entered"`` is the case the ladder exists for — attached,
and not serving. An earlier version of this script printed the first rung under a
heading that read like the third.

Usage (from the repository's azure-agentic-commerce directory)::

    FOUNDRY_PROJECT_ENDPOINT=... AC_TOOLBOX_ENABLED=1 AC_MEMORY_ENABLED=1 \
    python scripts/_probe_platform_surface.py travel

It costs one model turn. It is not part of the test suite and nothing imports it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SOLUTIONS = {
    "travel": ("travel-concierge", "travel_concierge", "ac-travel-tools", "ac-travel-memory"),
    "shopping": ("shopping-concierge", "shopping_concierge", "ac-shopping-tools", "ac-shopping-memory"),
}

QUESTION = {
    "travel": (
        "I have about 1200 dollars and four days in October. I am thinking Lisbon. "
        "Is anything on in the city that week, and can you start me an itinerary?"
    ),
    "shopping": (
        "I need a laptop under 900 dollars that is light enough to carry all day. "
        "Has anything I should know changed recently? Then compare two for me."
    ),
}


async def main(which: str) -> int:
    folder, package, toolbox, memory = SOLUTIONS[which]
    sys.path.insert(0, str(ROOT / folder / "src"))
    os.environ.setdefault("TOOLBOX_NAME", toolbox)
    os.environ.setdefault("AC_MEMORY_STORE_NAME", memory)
    os.environ["AC_OFFLINE"] = "0"

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    for noisy in ("azure", "httpx", "httpcore", "mcp", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    agent_mod = __import__(f"{package}.agent", fromlist=["build_agent"])
    store_mod = __import__(f"{package}.store", fromlist=["set_current_user"])
    telemetry = __import__(f"{package}.telemetry", fromlist=["turn_events"])
    config = __import__(f"{package}.config", fromlist=["settings"])

    cfg = config.settings()
    print(f"--- {which} ---")
    print("project      ", "set" if cfg.project_endpoint else "MISSING")
    print("model        ", cfg.model)
    print("toolbox_url  ", cfg.toolbox_url)
    print("configured   ", f"toolbox={cfg.toolbox_active} memory={cfg.memory_active}",
          "(will try; not a claim that anything attached)")

    store_mod.set_current_user("probe-user")
    telemetry.bind_session("probe-session", "probe-user")

    async with AsyncExitStack() as stack:
        agent = await agent_mod.build_agent(stack)
        observed = agent_mod.composition()
        print("constructed  ", f"toolbox={observed['toolbox']}"
              f" skills={observed['skills']} memory={observed['memory']}",
              "(entered = a context opened, nothing more)")
        print("toolbox tools:", sorted(agent_mod.toolbox_tool_names()))
        print("context providers:", [type(p).__name__ for p in (agent.context_providers or [])])

        result = await agent.run(QUESTION[which])
        text = getattr(result, "text", "") or str(result)
        print("\n--- answer (first 700 chars) ---")
        print(text[:700])

    events = telemetry.turn_events()
    calls = [e for e in events if e.get("kind") in {"tool", "stage"}]
    names = [f"{e.get('name')}" for e in calls]
    print("\n--- operated: what the turn was observed to do ---")
    print("events:", len(events))
    print("tool/stage names:", ", ".join(names[:40]))
    selected = [e for e in events if e.get("name") == "tool_selection"]
    for e in selected:
        print(f"  selection: {e.get('tool')} source={e.get('source')} capability={e.get('capability')}")

    # The rung that construction cannot reach. ``ok`` is a lookup that came back with
    # memories or an update the service took; ``error`` is the provider's own swallowed
    # failure, caught off its logger; ``inconclusive`` is a call that neither failed nor
    # demonstrably served — a first turn with an empty store looks like this, and so
    # does a search that silently returned nothing, which is why it is not counted
    # either way.
    memory_ops = [e for e in events if e.get("kind") == "memory"]
    print("memory operations:", len(memory_ops))
    for e in memory_ops:
        print(f"  {e.get('name')}: status={e.get('status')} served={e.get('served')}"
              f" {e.get('duration_ms')}ms failures={e.get('failure_count')}")
    if not memory_ops:
        print("  none — the hooks did not run, so nothing here says the store works")
    elif all(e.get("status") == "inconclusive" for e in memory_ops):
        print("  all inconclusive — attached and exercised, nothing served and nothing"
              " failed; not evidence either way")

    guardrails = [e for e in events if e.get("kind") == "guardrail"]
    print("guardrail events:", len(guardrails))
    for e in guardrails:
        print(f"  guardrail: {e.get('name')} action={e.get('action')} {e.get('detail', '')}")
    return 0


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "travel"
    if which not in SOLUTIONS:
        print(f"usage: {Path(__file__).name} [travel|shopping]", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(asyncio.run(main(which)))
