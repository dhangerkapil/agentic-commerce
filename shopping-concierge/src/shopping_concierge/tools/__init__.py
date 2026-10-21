"""The tool surface, and the single path every call takes to reach it.

Tools are registered with :func:`shop_tool`, which is not a convenience decorator —
it is the enforcement point. Every tool call, without exception, passes through it and
therefore gets:

* **a span and an event-log record** (`telemetry.tool_call`) — no tool can execute
  untraced, which is what makes the observability and evaluation numbers complete
  rather than "complete for the tools someone remembered to instrument";
* **output sanitisation** (`policy.scan_payload`) — results are scanned for
  instruction-shaped content before they re-enter the model's context;
* **structured failure** — an exception becomes `{"status": "error", …}` with a
  remedy the agent can act on, instead of propagating and killing the turn;
* **fault injection** — `AC_FAULT_TOOLS` makes any named tool fail on demand, which is
  how the resilience scenarios in the evaluation suite are executed rather than
  described;
* **its lifecycle stage** (:data:`CAPABILITY_STAGE`) — a memory tool emits the `memory`
  stage and a checkout tool the `transaction` stage, derived from the capability it was
  registered with rather than declared a second time in each tool.

Doing this in one place rather than per tool means the guarantee is structural. A new
tool gets it by virtue of being registered, and `tests/test_tools.py` asserts that
every entry in :data:`REGISTRY` is wrapped.

## Why the agent sees plain functions

The tools exposed to the model are ordinary async callables with typed signatures and
docstrings. The Agent Framework derives the JSON schema from the signature, so the
schema cannot drift from the implementation — there is no second copy of the parameter
list to keep in sync.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, Awaitable, Callable

from .. import policy, telemetry

#: name -> callable. Populated by the decorator at import time; read by ``agent.py``
#: to build the tool list and by the tests to assert the surface has not drifted.
REGISTRY: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {}

#: name -> which lifecycle capability the tool serves. Used by the evaluation suite to
#: score *tool selection* — "did the agent reach for a comparison tool when the shopper
#: asked which of two is better?" — and by the UI to group the activity feed.
CAPABILITY: dict[str, str] = {}

#: Capabilities whose tools put real choices in front of the shopper. The funnel's
#: discovery stage is counted from these — see the ``products_presented`` emit below.
SEARCH_CAPABILITIES = frozenset({"discovery", "search", "recommendation"})

#: capability -> lifecycle stage, for the two stages of
#: :data:`telemetry.STAGES` that are identified by *which tool ran* rather than by where
#: in the turn we are. Reading a shopper's stored preferences **is** the Memory/Context
#: stage; creating or confirming an order **is** the Action/Transaction stage.
#:
#: Emitted from the decorator rather than from inside each tool, for the same reason
#: ``products_presented`` is: a guarantee that lives in one place is structural, and a new
#: checkout tool cannot forget to declare itself part of the transaction stage when the
#: declaration is its capability. The cost is that the stage span wraps exactly one tool
#: call, so a turn that touches memory twice reports two memory stages — which is what
#: happened, and is the number a lifecycle dashboard should show.
CAPABILITY_STAGE: dict[str, str] = {
    "memory": "memory",
    "transaction": "transaction",
}


class ToolError(Exception):
    """A failure the agent can recover from, carrying its own remedy.

    Raised by tools for expected problems — out of stock, unknown category, cart not
    found. The distinction from an unexpected exception matters: a
    ``ToolError`` is reported to the model as actionable guidance, an unexpected
    exception is reported as a generic failure *and* recorded with its traceback,
    because one is a product state and the other is a bug.
    """

    def __init__(self, code: str, message: str, remedy: str = "", **detail: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy
        self.detail = detail

    def to_result(self) -> dict[str, Any]:
        return {
            "status": "error",
            "error_code": self.code,
            "message": self.message,
            "remedy": self.remedy,
            **self.detail,
        }


def shop_tool(capability: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register an async function as a tool and wrap it with the guarantees above."""

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        name = fn.__name__
        if not inspect.iscoroutinefunction(fn):
            raise TypeError(f"{name} must be async — every tool runs on the event loop")

        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
            call_args = _bind(fn, args, kwargs)
            stage_name = CAPABILITY_STAGE.get(capability)
            if stage_name is None:
                return await _execute(fn, name, capability, call_args, args, kwargs)
            # A lifecycle stage span, parent to the tool span. The tool's outcome is
            # copied onto it because the stage's own status cannot carry it: an expected
            # failure is caught inside ``_execute`` and returned as a value, so the stage
            # exits cleanly and would otherwise report a declined checkout as a clean
            # transaction stage.
            with telemetry.stage(stage_name, tool=name) as span:
                result = await _execute(fn, name, capability, call_args, args, kwargs)
                if span.is_recording():
                    span.set_attribute("ac.tool.status", str(result.get("status", "ok")))
                    span.set_attribute("ac.tool.error_code", str(result.get("error_code", "")))
                return result

        REGISTRY[name] = wrapper
        CAPABILITY[name] = capability
        return wrapper

    return decorate

async def _execute(
    fn: Callable[..., Any],
    name: str,
    capability: str,
    call_args: dict[str, Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> dict[str, Any]:
    """One tool call, traced, fault-injectable, sanitised and never raising.

    Lifted out of :func:`shop_tool` so that the decorator reads as the two decisions it
    makes — which lifecycle stage this capability belongs to, and what to register —
    rather than as forty lines of call handling with those decisions buried in it.
    """
    from ..config import settings

    with telemetry.tool_call(name, call_args) as outcome:
        outcome["capability"] = capability

        if name in settings().fault_tools:
            # Deliberate, configured, and reported as such. The scenario under
            # test is the agent's recovery, so the failure must look like a
            # real one to everything upstream of here.
            outcome["status"] = "error"
            # On the span and the event, not only in the result handed to the
            # model. Without it an outage was the one failure with no code on
            # its trace, while every ordinary business refusal carried one --
            # so grouping traces by error code returned every "out of stock"
            # and no outages at all, which is exactly backwards for the query
            # an operator actually runs.
            outcome["error_code"] = "tool_unavailable"
            outcome["injected_fault"] = True
            outcome["message"] = f"{name} is temporarily unavailable."
            return {
                "status": "error",
                "error_code": "tool_unavailable",
                "message": f"{name} is temporarily unavailable.",
                "remedy": "Try again, or continue with the information already gathered.",
                "injected_fault": True,
            }

        try:
            result = await fn(*args, **kwargs)
        except ToolError as exc:
            outcome["status"] = "error"
            outcome["error_code"] = exc.code
            # The message as well as the code. ``planner._tool_summary`` prefers
            # it and falls back to the code, and until this line existed the
            # fallback was the only path — so the UI's "Result" column showed a
            # machine token ("already_booked") next to a pill already showing
            # the same token. Every ``ToolError`` message is an authored,
            # shopper-safe sentence and is already spoken back to the
            # shopper in the reply, so this is a presentation fix, not a new
            # exposure. It stays off ``PUBLIC_EVENT_FIELDS``, so the streamed
            # activity feed is unaffected.
            outcome["message"] = exc.message
            return exc.to_result()
        except Exception as exc:                      # noqa: BLE001 — deliberate
            # Unexpected. Recorded with its type by ``tool_call``'s except
            # branch (re-raised below would kill the turn), surfaced to the
            # model as a generic, non-leaky failure.
            telemetry.guardrail_event(
                "tool_exception",
                action="contained",
                detail=f"{type(exc).__name__}: {exc}",
                tool=name,
            )
            outcome["status"] = "error"
            outcome["error_code"] = "internal_error"
            # Note what this deliberately does *not* say. ``exc`` is right
            # there, and an exception string is the single most common way an
            # internal path or identifier escapes a process. The verbatim form
            # went to ``guardrail_event`` above, where the audience is an
            # operator reading a trace; what the shopper gets is the tool's
            # name and the fact that it failed.
            outcome["message"] = f"{name} failed unexpectedly."
            return {
                "status": "error",
                "error_code": "internal_error",
                "message": f"{name} failed unexpectedly.",
                "remedy": "Try a different approach or ask the shopper to rephrase.",
            }

        if not isinstance(result, dict):
            result = {"result": result}
        result.setdefault("status", "ok")

        sanitised, findings = policy.scan_payload(result, source=f"tool:{name}")
        if findings:
            # An injection pattern in *catalogue or review data* is notable:
            # this code generates both, so a hit means either a pattern is too
            # loose or something external reached the catalogue. Review text is
            # the classic indirect-injection carrier in a shopping agent, which
            # is why it is scanned on the way out of every tool and not only
            # where it is first read.
            telemetry.guardrail_event(
                "prompt_injection_in_tool_output",
                action="sanitised",
                detail=",".join(findings),
                tool=name,
            )
            outcome["sanitised"] = True
            sanitised["_sanitised"] = True

        # Normalised to the two values the telemetry record is allowed to
        # carry. A tool that returns a *domain* status here — "confirmed",
        # "draft" — would otherwise land verbatim on the record and every
        # dashboard gating on ``status == 'ok'`` would count that call as a
        # failure. That has happened before, to a confirmation tool that
        # returned its own domain status, and it reported a 0% success rate
        # for the one tool that had never failed. Collapsing
        # anything that is not "error" to "ok" makes the class of bug
        # unreachable rather than fixed.
        reported = str(sanitised.get("status", "ok"))
        outcome["status"] = "error" if reported == "error" else "ok"
        if reported not in {"ok", "error"}:
            outcome["nonstandard_status"] = reported
        # A closed list, not everything the tool returned. These are the fields
        # the activity feed and the evaluators read off a tool record, and each
        # is a scalar that is safe in a trace. Anything richer — an order
        # reference, a confirmation id, a product row — belongs on a business
        # event, where the emitting tool chose to put it deliberately.
        for key in (
            "count", "products_returned", "total_usd", "within_budget",
            "can_fulfil", "cancelled",
        ):
            if key in sanitised and isinstance(sanitised[key], (int, float, bool, str)):
                outcome[key] = sanitised[key]

        if capability in SEARCH_CAPABILITIES and outcome["status"] == "ok":
            # The funnel's discovery stage, emitted here rather than inside each
            # search tool so that adding a fifth one cannot forget it. Counted
            # as a business event for the reason given on
            # ``telemetry.business_event``: the funnel has to survive tools
            # being renamed, split or merged, and a discovery rate that moves
            # because someone refactored is a discovery rate nobody trusts.
            shown = sanitised.get("products_returned", sanitised.get("count", 0))
            if isinstance(shown, int) and shown > 0:
                telemetry.business_event(
                    "products_presented", category=capability, count=shown,
                )
        return sanitised


def _bind(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Best-effort argument capture for the trace. Never raises.

    A tool called with the wrong arity must still produce a telemetry record — losing
    the trace for exactly the calls that went wrong is the opposite of useful.
    """
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs)
        return policy.redact(dict(bound.arguments))
    except TypeError:
        return policy.redact({"args": list(args), "kwargs": kwargs})


def tool_list() -> list[Callable[..., Awaitable[dict[str, Any]]]]:
    """Every registered tool, in a stable order.

    Stable because the order appears in the model's tool list, and an unstable one
    would make prompt caching miss and make two evaluation runs incomparable for a
    reason unrelated to anything being measured.
    """
    _load_all()
    return [REGISTRY[name] for name in sorted(REGISTRY)]


def tool_names() -> list[str]:
    _load_all()
    return sorted(REGISTRY)


def _load_all() -> None:
    """Import every tool module so the decorators run.

    Explicit rather than a package walk: the import list is the tool surface, and it
    should be readable in one place and reviewable in a diff.
    """
    from . import (  # noqa: F401
        budget,
        cart,
        checkout,
        compare,
        discovery,
        memory,
        products,
        reviews,
        search,
    )
