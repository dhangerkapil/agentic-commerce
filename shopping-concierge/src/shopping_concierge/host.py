"""The container entry point for the Foundry-hosted agent.

``azd deploy`` builds this package into an image, pushes it, and registers it as a new
immutable version of the agent named by ``FOUNDRY_AGENT_NAME``. The platform then sends
Responses-protocol traffic to this process.

## Why this refuses to start where the API falls back

``api.py`` degrades to the offline planner when the model is unreachable, because a
laptop with no subscription is a legitimate way to run the UI. This process does the
opposite: missing configuration is a hard failure.

The difference is who is watching. A developer sees ``mode: "offline"`` on the screen
and understands it. A hosted agent that quietly answers from a rule-based planner looks
exactly like a working deployment — the version registers, the health probe goes green,
the Playground returns text — while every quality number measured against it is
measuring the wrong system. Failing the container start is loud; serving a shadow
implementation is silent, and silent is worse.

## The two things that break a hosted deployment silently

* **``APPLICATIONINSIGHTS_CONNECTION_STRING`` is reserved.** Setting it in
  ``azure.yaml`` is a hard 400 at deploy time. The platform injects its own; this
  process reads whatever it is given and never sets it. :func:`_assert_not_reserved`
  turns the confusing platform error into a sentence that says what to delete.
* **The agent name is an upsert key.** Every ``create_version`` call in the Foundry data
  plane overwrites by name without an error, so a name collision with another workload
  is indistinguishable from a successful deploy until someone else's agent starts
  answering shopping questions — or, worse, until this one starts answering theirs while
  holding a checkout tool. The name is defaulted in ``config`` to this solution's own
  namespace and logged at startup so the deploy log shows what was claimed.
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import AsyncExitStack
from typing import Any

from . import identity, store, telemetry
from .agent import UserScopeMiddleware, build_agent
from .config import settings

logger = logging.getLogger(__name__)

#: The Responses protocol version this container speaks. 1.0.0 and 2.0.0 are not
#: compatible and the mismatch does not surface at deploy time — the version registers
#: cleanly and every invocation fails afterwards.
PROTOCOL_VERSION = "2.0.0"

#: Environment variables the platform owns. Setting any of them on a hosted agent is
#: rejected by the control plane, with an error that names the variable but not the file
#: it came from.
RESERVED_ENV = ("APPLICATIONINSIGHTS_CONNECTION_STRING",)


def _assert_not_reserved() -> None:
    """Warn if a reserved variable was set by our own configuration rather than by the
    platform.

    Only a warning, not a failure: in the hosted container the platform sets these itself
    and finding one is completely normal. What is not normal is finding one while
    ``azure.yaml`` also lists it, and that combination is what the deploy-time check in
    ``scripts/check_name_collisions.py`` catches. This is the runtime half of the same
    message, for whoever is reading container logs at the time.
    """
    for name in RESERVED_ENV:
        if os.environ.get(name):
            logger.info(
                "%s is set. That is expected when the platform injects it; it must "
                "NOT appear in azure.yaml's env list, where it is a deploy-time 400.",
                name,
            )


async def serve() -> None:
    """Build the agent and serve the Responses protocol until SIGTERM."""
    telemetry.configure()
    _assert_not_reserved()

    cfg = settings()
    if cfg.offline:
        raise SystemExit(
            "AC_OFFLINE=1 is set in a hosted container. The offline planner is a "
            "development and testing mode; serving it here would register a version "
            "that answers without a model while looking healthy. Unset AC_OFFLINE."
        )

    missing = cfg.missing(for_live_agent=True)
    if missing:
        raise SystemExit(
            "Refusing to start — missing configuration: "
            + ", ".join(missing)
            + ". These are set from azure.yaml's env list for a hosted agent, or from "
            ".env locally. See .env.example."
        )

    # Fatal here and only a report on ``/api/health``, because this is the process that
    # calls ``create_version``. That call upserts on the agent name across the whole
    # Foundry data plane: starting under a name from another namespace does not fail, it
    # replaces somebody else's deployed agent and looks like a successful deploy.
    foreign = cfg.foreign_names()
    if foreign:
        raise SystemExit(
            "Refusing to start — these names belong to another workload: "
            + ", ".join(foreign)
            + ". They reached this process from the shell environment, which outranks "
            "any .env file; `set -a; . ./.env` in the repository root is the usual way. "
            "Unset them and let this solution's own defaults apply."
        )

    # Same check the API runs, and fatal here for the same reason everything else in this
    # function is: a hosted agent serving strangers under whatever shopper id they send
    # looks identical to a working deployment from the outside.
    #
    # The honest position for this process is narrower than for the API. Foundry's data
    # plane authenticates the *caller* before any request reaches this container and
    # injects ``x-agent-user-id``, but this code has no way to confirm that an inbound
    # header of that name is stripped first, so it is not treated as verified. A hosted
    # deployment therefore runs in ``demo`` with ``AC_AUTH_ALLOW_DEMO=1`` set explicitly
    # in azure.yaml — visible in configuration and on ``/health``, rather than a default
    # that reads as authentication and is not.
    problem = identity.startup_problem()
    if problem:
        raise SystemExit("Refusing to start — " + problem)

    from agent_framework.foundry import ResponsesHostServer

    async with AsyncExitStack() as stack:
        # Streamed outcomes: this host reads the coordinator's stream itself, so a stopped
        # or failed turn must end that stream with its reply, not raise through it.
        agent = await build_agent(stack, streamed_outcomes=True)
        server = ResponsesHostServer(agent)
        server.register_server_version(f"shopping-concierge/{cfg.application_version}")

        # Identity before anything else runs. Registered here rather than inside the
        # agent because every tool reads the shopper from a ContextVar that has to be set
        # on the request's own context, and middleware is the only place that is true.
        server.add_middleware(UserScopeMiddleware)

        server.add_route("/health", _health, methods=["GET"], include_in_schema=False)
        server.add_route("/ready", _health, methods=["GET"], include_in_schema=False)

        # Flush the telemetry sink before Hypercorn drains. A turn whose spans are still
        # buffered when the container stops is a turn that never happened as far as the
        # evaluation and KPI reports are concerned — and an order placed in it is a sale
        # with no trace behind it.
        server.register_pre_shutdown_callback(_flush)

        port = int(os.environ.get("PORT") or os.environ.get("AC_HOST_PORT") or 8088)
        logger.info(
            "serving %r | protocol=%s | model=%s | prompt=%s | port=%d | store=%s",
            cfg.agent_id, PROTOCOL_VERSION, cfg.model, cfg.prompt_variant, port,
            "cosmos" if cfg.cosmos_enabled else "memory",
        )
        try:
            await server.run_async(host="0.0.0.0", port=port)
        finally:
            await store.close()


async def _health(request: Any) -> Any:
    """Liveness and readiness in one route.

    Deliberately does not call the model. A probe that costs a completion turns a
    transient quota error into a restart loop, and the restart loop into a longer quota
    error.
    """
    from starlette.responses import JSONResponse

    cfg = settings()
    return JSONResponse({
        "status": "ok",
        "solution": cfg.solution,
        "agent": cfg.agent_id,
        "version": cfg.application_version,
        "protocol": PROTOCOL_VERSION,
        "prompt_variant": cfg.prompt_variant,
        "simulated": True,
    })


def _flush() -> None:
    logger.info("SIGTERM — flushing telemetry before drain")
    try:
        telemetry.flush()
    except Exception:  # noqa: BLE001 — shutdown must not raise out of a signal handler
        logger.exception("telemetry flush failed during shutdown")


def main() -> None:  # pragma: no cover - process entry point
    telemetry.configure_logging()
    asyncio.run(serve())


if __name__ == "__main__":  # pragma: no cover
    main()
