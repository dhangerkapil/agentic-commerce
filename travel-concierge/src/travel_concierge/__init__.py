"""Travel Concierge — an agentic commerce solution on Microsoft Foundry.

A conversational travel planner that discovers destinations, searches flights, hotels
and activities, builds and revises an itinerary against real constraints, prices it,
and completes a sandbox booking behind an explicit consent gate.

Layering, from the bottom:

``config``      environment → one frozen ``Settings``; claims its own names first
``telemetry``   spans to Application Insights *and* a local JSONL event log
``store``       Cosmos or in-memory, one interface, partitioned per traveller
``inventory``   the simulated supply — deterministic, seeded, reproducible
``pricing``     every number the traveller is shown; no model arithmetic
``policy``      injection scanning, spend limits, the confirmation token
``offercache``  server-side record of what was offered, so ids resolve to real prices
``tools``       the agent's capability surface, each call traced and sanitised
``planner``     the orchestration loop — plan, call tools, observe, repeat
``agent``       the Foundry/Agent Framework binding
``api``         HTTP surface for the UI and the evaluation harness
``kpi``         funnel and unit economics derived from the event log

Nothing here imports from any other application in the repository.
"""

from __future__ import annotations

__all__ = ["__version__", "SOLUTION", "SOLUTION_TITLE"]

__version__ = "1.0.0"

from .config import SOLUTION, SOLUTION_TITLE  # noqa: E402
