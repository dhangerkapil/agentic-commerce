"""Tracing, cost accounting and business events — one module, three audiences.

The three audiences are the reason this is not just ``configure_azure_monitor()``:

* **An operator** wants spans in Application Insights, correlated by session, with
  latency and failure on every tool call.
* **An evaluator** wants the same run as a structured record it can assert against,
  offline, seconds after the run, with no ingestion delay and no RBAC on a Log
  Analytics workspace.
* **A business reader** wants funnel counts and cost per successful outcome.

So every event goes to two sinks. OpenTelemetry carries it to Application Insights;
:class:`EventLog` appends the same record as one JSON object per line under
``.ac-telemetry/``. The local sink is not a debugging convenience — it is what makes
``evaluations/run_eval.py`` and ``scripts/kpi_report.py`` produce numbers that can be
re-derived from a file in the repository rather than trusted from a screenshot.

## Isolation on a shared Application Insights

This solution shares its Application Insights component with other workloads. Three
attributes make its telemetry separable, and all three are set here:

1. ``cloud_RoleName`` — from ``OTEL_SERVICE_NAME``, via the OTel ``Resource``.
2. ``ac.solution`` — an explicit span attribute, set on **every** span by
   :class:`SolutionSpanProcessor`, including spans created inside the agent framework
   that this code never touches.
3. ``application_Version`` — from the OTel ``SERVICE_VERSION``, prefixed ``ac-shopping@``.

Dimension 2 is the load-bearing one. A Foundry-hosted *prompt* agent reports
``cloud_RoleName == 'responsesapi'``, shared by every prompt agent in the project, so
a query scoped only by role name is structurally blind to it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.trace import Span, SpanContext, SpanKind, Status, StatusCode

from .config import settings

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("ac.shopping")


# --------------------------------------------------------------------------------
# Lifecycle stages
# --------------------------------------------------------------------------------

#: The agentic lifecycle, as span names. Emitting these as first-class spans is what
#: turns "the agent answered" into a trace you can ask questions of: which stage is
#: slow, which stage fails, how many tool executions one planning step produces.
#: The names are stable because dashboards and the evaluation harness join on them.
STAGES = (
    "intent",            # understand what the shopper is asking for
    "planning",          # decide the next step
    "tool_selection",    # choose among the available tools
    "tool_execution",    # run one tool
    "orchestration",     # the multi-step loop as a whole
    "memory",            # read/write shopper context
    "transaction",       # a state-changing action (checkout)
    "response",          # compose the reply
)


# --------------------------------------------------------------------------------
# Per-request context
# --------------------------------------------------------------------------------

@dataclass
class SessionContext:
    """Everything that identifies one conversation, carried across every span.

    A ContextVar rather than a parameter: the values must reach spans created deep
    inside the agent framework and the Azure SDKs, which this code never touches and
    cannot pass arguments to.
    """

    session_id: str
    user_id: str
    #: One turn of the conversation. A session has many; the funnel counts sessions,
    #: the latency histogram counts turns.
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    trace_id: str = ""
    #: The turn's **root** span, as 16 hex characters. Not the innermost span — the one
    #: a later human annotation has to be attached to, which is the orchestration span
    #: that represents the whole turn. Feedback arrives seconds or minutes after the
    #: turn has ended and its span context is long gone, so the identity has to be
    #: recorded while it still exists. See :func:`human_evaluation`.
    span_id: str = ""


_ctx: ContextVar[SessionContext | None] = ContextVar("ac_session", default=None)


def current_context() -> SessionContext:
    ctx = _ctx.get()
    if ctx is None:
        ctx = SessionContext(
            session_id=f"anon-{uuid.uuid4().hex[:8]}", user_id=settings().demo_user_id
        )
        _ctx.set(ctx)
    return ctx


def bind_session(session_id: str, user_id: str, turn_id: str | None = None) -> SessionContext:
    """Bind the current request to a conversation and a shopper.

    An absent session id is not left empty. Downstream code keys on ``session_id`` —
    most importantly :mod:`offercache` — and an empty value would put every caller
    without the header into one shared keyspace on a replica, which is a cross-shopper
    path however benign the data in it. So it degrades to a *stable per-shopper*
    pseudo-session instead: still one bucket per person, never one bucket for everyone,
    and visibly labelled ``anon-`` so no KPI mistakes it for a real conversation.
    """
    user = user_id or settings().demo_user_id
    if not session_id:
        digest = hashlib.sha256(user.encode("utf-8")).hexdigest()[:12]
        session_id = f"anon-{digest}"
    ctx = SessionContext(
        session_id=session_id,
        user_id=user,
        turn_id=turn_id or uuid.uuid4().hex[:12],
    )
    _ctx.set(ctx)
    return ctx


def bind_trace(span: Span) -> SessionContext:
    """Remember which span *is* this turn, so it can be annotated afterwards.

    Called once, on the turn's root span. Everything else in this module reads the
    *current* span, which is correct while the turn is running and useless once it has
    finished — and human feedback, by definition, arrives after it has finished.
    Foundry requires an annotation to be emitted inside the same trace and span as the
    interaction it judges, so those two ids are the part of the turn that has to
    outlive the turn.
    """
    ctx = current_context()
    span_ctx = span.get_span_context() if span else None
    if span_ctx and span_ctx.trace_id:
        ctx.trace_id = format(span_ctx.trace_id, "032x")
        ctx.span_id = format(span_ctx.span_id, "016x")
    return ctx


# --------------------------------------------------------------------------------
# Local structured sink
# --------------------------------------------------------------------------------

class EventLog:
    """Append-only JSONL of every event this process emits.

    One file per solution, not per run: the KPI report aggregates across runs, and a
    per-run file would make "conversion over the last 50 sessions" a directory walk
    with a parsing step in front of it.

    Writes are best-effort. A telemetry sink that can fail a checkout is a worse bug
    than a missing telemetry record, so every failure here is logged and swallowed.
    """

    def __init__(self, path: Path | None = None) -> None:
        cfg = settings()
        root = Path(os.environ.get("AC_TELEMETRY_DIR", "")) if os.environ.get(
            "AC_TELEMETRY_DIR"
        ) else Path(__file__).resolve().parent.parent.parent / ".ac-telemetry"
        self.path = path or root / f"{cfg.solution}-events.jsonl"
        self._ready = False

    def _ensure(self) -> bool:
        if self._ready:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._ready = True
        except OSError as exc:  # pragma: no cover - read-only filesystem
            logger.warning("event log unavailable at %s: %s", self.path, exc)
        return self._ready

    def write(self, record: dict[str, Any]) -> None:
        if not self._ensure():
            return
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
        except OSError as exc:  # pragma: no cover
            logger.warning("event log write failed: %s", exc)

    def read(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        out: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out


_event_log: EventLog | None = None

#: A bounded in-memory tail of the same records. The UI's activity feed and the
#: evaluation harness both need "what happened during *this* turn", and re-reading and
#: re-parsing a growing JSONL file on every turn to answer it would make the cost of a
#: turn a function of how long the process has been up.
_recent: deque[dict[str, Any]] = deque(maxlen=2000)

#: Where each record goes besides the local file and the tail above. The API registers
#: :mod:`eventstore`'s sink at startup when the store is durable, so the KPI drawer can
#: count every replica's records rather than only its own. A sink must not block; one that
#: raises is skipped for that record, as a failed file write is.
_sinks: list[Callable[[dict[str, Any]], None]] = []


def add_sink(sink: Callable[[dict[str, Any]], None]) -> None:
    if sink not in _sinks:
        _sinks.append(sink)


def remove_sink(sink: Callable[[dict[str, Any]], None]) -> None:
    if sink in _sinks:
        _sinks.remove(sink)


_instance_id: str | None = None


def instance_id() -> str:
    """Which process produced a number, as a stable opaque id.

    Every report built from :func:`event_log` covers one process's traffic and nothing
    else: the log is a file under ``AC_TELEMETRY_DIR``, the hosted deployment mounts no
    volume there, and siblings do not share it. That is a documented property of the
    sink, and until this function existed nothing in a response said which sink a number
    came from -- so two replicas answering the same question with different totals were
    indistinguishable from one replica changing its mind.

    Measured on the deployed release, eight consecutive reads by one caller of an
    unchanged window: ``GET /api/feedback`` returned 0 responses four times and 4 the
    other four, and ``GET /api/kpi`` reported 5 sessions started on five reads and 1 on
    three. Nothing in either body distinguished them.

    Hashed rather than reported plainly. The container's hostname is the replica name,
    which names deployment infrastructure; the only question a reader of two reports
    needs answered is whether they came from the same process, and an opaque token
    answers exactly that and nothing more. Same rule and same shape as the
    ``principal-`` pseudonym the receipts use for a signed-in identity.
    """
    global _instance_id
    if _instance_id is None:
        # Hostname *and* pid: in a container the hostname alone is the replica, but the
        # same host runs a fresh process after a restart, and a report from before the
        # restart and one from after are not the same population either.
        import socket
        raw = f"{socket.gethostname()}:{os.getpid()}"
        _instance_id = f"instance-{hashlib.sha256(raw.encode()).hexdigest()[:8]}"
    return _instance_id


def event_log() -> EventLog:
    global _event_log
    if _event_log is None:
        _event_log = EventLog()
    return _event_log


def use_event_log(path: Path | str) -> EventLog:
    """Write subsequent events to a named log instead of this solution's default.

    For offline tools that operate on one specific log — the annotation CLI, a replay
    harness — where reading from one file and writing to another would split a turn
    and its annotation across two places for no reason the operator asked for. The
    server never calls this: its log is decided by configuration, and a request-time
    caller able to redirect the event sink would be able to hide its own telemetry.
    """
    global _event_log
    _event_log = EventLog(Path(path))
    return _event_log


def turn_events(
    turn_id: str | None = None,
    *,
    kinds: tuple[str, ...] | None = None,
    owner: str | None = None,
) -> list[dict[str, Any]]:
    """Every event emitted during one turn, oldest first.

    ``owner`` narrows the result to one shopper's records and is how an HTTP handler
    uses this: turn and session ids are opaque but short, they travel in URLs, and
    filtering on the id alone means a caller who guesses one reads whatever the turn
    contained — the products another shopper was shown, the totals they were quoted,
    the guardrails that fired on their message.

    It is optional because the in-process callers — :mod:`planner`, the tests —
    already run inside the turn they are asking about, where the filter would be a
    tautology. Every caller reachable from a request passes it, and
    ``test_identity.py::test_api_telemetry_reads_are_owner_scoped`` is what keeps that
    true: it reads ``api.py`` and fails on any call here that forgot ``owner=``.
    """
    wanted = turn_id or current_context().turn_id
    return [
        r for r in _recent
        if r.get("turn_id") == wanted
        and (kinds is None or r.get("kind") in kinds)
        and (owner is None or r.get("user_id") == owner)
    ]


def session_events(
    session_id: str | None = None, *, owner: str | None = None
) -> list[dict[str, Any]]:
    """Every event in one session, oldest first. See :func:`turn_events` for ``owner``."""
    wanted = session_id or current_context().session_id
    return [
        r for r in _recent
        if r.get("session_id") == wanted and (owner is None or r.get("user_id") == owner)
    ]


def turn_trace_ids(turn_id: str, *, owner: str) -> tuple[str, str]:
    """``(trace_id, span_id)`` for one caller's finished turn, or two empty strings.

    Resolved from this process's own records rather than from whatever the client
    sends, which is what stops the feedback endpoint from being a way to write
    annotations onto arbitrary traces: a caller can only annotate a turn this process
    actually served, and only while it is still in the window.

    ``owner`` is required, and the reason is that the sentence above was not enough.
    The turn id is the *only* thing ``POST /api/feedback`` takes, it is guessable in the
    same way any id is, and a lookup that ignored who the turn belonged to handed one
    shopper the trace and span of another's conversation — and then wrote their rating
    onto that span. Owner-filtered reads elsewhere hid the turn from view while this
    call still resolved it, which is the worst version: invisible and writable. A caller
    who names somebody else's turn now gets the same two empty strings as a caller who
    names a turn that has aged out, so the annotation is recorded against their own id
    and correlated to nothing. Deliberately the same answer, because a distinct one
    would confirm that the guessed id exists.

    An empty ``owner`` matches nothing rather than everything. Unbound reads are the
    case that produced this defect, and they fail closed here.

    Narrower than it looks. Records are kept in a bounded tail, so an old turn resolves
    to empty — and :func:`human_evaluation` treats that as *uncorrelated but recorded*
    rather than as a failure, because losing the drill-down is not a reason to lose the
    satisfaction signal.
    """
    if not owner:
        return "", ""
    for record in reversed(_recent):
        if record.get("turn_id") != turn_id or record.get("user_id") != owner:
            continue
        trace_id = str(record.get("trace_id") or "")
        span_id = str(record.get("turn_span_id") or "")
        if trace_id and span_id:
            return trace_id, span_id
    return "", ""


#: Guardrails fired by the annotation path rather than by a turn being served. These
#: carry whatever turn context was current when a *rating* arrived, which is a different
#: claim from "this turn ran for this person" and was being read as the same one.
#:
#: A name list, because the rows this has to catch are already written. Everything
#: emitted from here on also carries ``ownership_evidence=False``, and new entries
#: should rely on that rather than on being remembered here.
ANNOTATION_SIDE_GUARDRAILS = frozenset({"feedback_sanitised"})


def is_ownership_evidence(record: dict[str, Any]) -> bool:
    """Whether ``record`` was written *by a turn running*, rather than about one.

    The question is provenance, not content. A row emitted while this process served a
    turn carries a ``(user_id, turn_id)`` pair it observed; a row emitted because
    somebody named a turn afterwards carries a pair it was handed. Only the first can
    vouch for anybody, and the two are identical once they are in the log.

    Three ways a row fails that, and each one has been a way in:

    * ``kind == "feedback"``. A rating proves only that somebody asked for it to be
      written. The ratings filed before the check upstream existed name turns their
      rater never had, and they are still in the durable log -- so admitting them lets
      one of those vouch for a rating filed today.
    * An annotation-side guardrail. ``feedback_sanitised`` fires while a *comment* is
      being cleaned and is ``kind == "guardrail"``, which the rule above does not reach.
      Under the old code its context was the unchecked target, and a row written then is
      now indistinguishable from one the turn itself produced. The name is the only
      handle such a row offers.
    * Anything stamped ``ownership_evidence: False`` at the point of emission. The
      forward half: the next annotation-side event says so itself instead of depending
      on this module having been told about it.
    """
    if record.get("ownership_evidence") is False:
        return False
    kind = record.get("kind")
    if kind == "feedback":
        return False
    return not (
        kind == "guardrail"
        and str(record.get("name") or "") in ANNOTATION_SIDE_GUARDRAILS
    )


def owns_turn(turn_id: str, *, owner: str) -> bool:
    """Whether ``owner`` is the shopper this solution served ``turn_id`` for.

    Asked separately from :func:`turn_trace_ids` because the two questions have
    different answers and were being treated as one at the feedback endpoint. That
    function answers *can this turn be placed on a trace*, which is also empty for a
    turn the caller genuinely owns but which ran with no exporter configured -- the
    default in an offline demo. Ownership has to survive that, or every rating taken
    during an offline run would be handled as though it named a stranger's turn.

    Two tiers, in cost order. The in-memory tail answers the ordinary case -- somebody
    rating the reply in front of them -- without touching the disk. The event log is
    consulted only when the tail misses.

    Both tiers are **process-local**, and this docstring used to call the second one
    durable. It is a file under ``AC_TELEMETRY_DIR`` on whichever container is serving
    the request: not shared with a sibling replica, and gone with the container unless
    a volume is mounted, which the hosted deployment does not do. A rating filed after
    a restart, or routed to a replica that did not serve the turn, misses both tiers --
    measured on 2026-09-30 at roughly half of a two-replica deployment's requests.
    :func:`turns.owns` adds the tier that actually survives that and is what the
    feedback endpoint asks; this function is its fast path, not its whole answer.

    Both tiers match ``user_id`` as well as ``turn_id``, so neither can confirm that
    somebody else's turn exists. An id that was never real and an id belonging to
    another shopper both return ``False`` -- the same deliberate indistinguishability
    :func:`turn_trace_ids` and ``GET /api/turn/{turn_id}/trace`` are built around, and
    for the same reason: a distinct answer is an enumeration oracle.

    Fails closed on an empty ``owner`` or an empty ``turn_id``. Unbound reads are the
    shape of defect this exists to stop, and a blank turn id would otherwise match
    every record that carries none.
    """
    if not owner or not turn_id:
        return False

    def served(record: dict[str, Any]) -> bool:
        # An annotation is not evidence, and neither is anything the annotation path
        # emitted alongside it -- see :func:`is_ownership_evidence` for why the second
        # half is not implied by the first. The pair has to have been observed by a turn
        # running, not handed to a row written about one.
        return (
            is_ownership_evidence(record)
            and record.get("turn_id") == turn_id
            and record.get("user_id") == owner
        )

    if any(served(r) for r in _recent):
        return True
    # Reached only on a tail miss, so the file read is off the path a rating normally
    # takes. It is the same log ``GET /api/feedback`` already reads in full whenever it
    # is asked for the whole window, so the cost is one this surface already carries.
    return any(served(r) for r in event_log().read())


def trace_ids_in(events: Sequence[dict[str, Any]], turn_id: str) -> tuple[str, str]:
    """The same answer as :func:`turn_trace_ids`, from a log rather than from memory.

    Offline consumers — the annotation CLI, the continuous-evaluation judge, a notebook
    — run in processes that served none of the turns they are about to annotate, so the
    ring buffer is empty and the durable log is the only copy of the mapping.

    Scans every record of the turn rather than reading the ids off its ``turn_completed``
    event, which is emitted after the root span has closed and therefore carries a blank
    ``trace_id`` — indistinguishable, to a caller that does not know this, from a turn
    that ran with no exporter at all.
    """
    for record in reversed(events):
        if record.get("turn_id") != turn_id:
            continue
        trace_id = str(record.get("trace_id") or "")
        span_id = str(record.get("turn_span_id") or "")
        if trace_id and span_id:
            return trace_id, span_id
    return "", ""


#: Which execution mode this process is actually running. Set by the concierge at
#: construction, because the ``AC_OFFLINE`` flag is not the only way to end up
#: offline — a failed agent build falls back too, with no flag set anywhere.
_execution_mode: str = "unknown"


def set_execution_mode(mode: str) -> None:
    global _execution_mode
    _execution_mode = mode


def execution_mode() -> str:
    return _execution_mode


def _emit(kind: str, name: str, **fields: Any) -> dict[str, Any]:
    """Write one record to the local sink and attach it to the active span."""
    cfg = settings()
    ctx = current_context()
    span = trace.get_current_span()
    span_ctx = span.get_span_context() if span else None
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "name": name,
        "solution": cfg.solution,
        "agent": cfg.agent_name,
        "env": cfg.environment,
        "application_version": cfg.application_version,
        "prompt_variant": cfg.prompt_variant,
        # Only when a model was actually in the loop. Stamping the configured
        # deployment on every record of an offline run puts "gpt-5.4" next to work a
        # rule-based planner did — which is the same untruth as reporting an offline
        # latency as a quality result, and it survives into the event log that the
        # KPI and evaluation reports are generated from.
        "model": cfg.model if _execution_mode == "live" else "rule-based",
        "execution_mode": _execution_mode,
        "session_id": ctx.session_id,
        "turn_id": ctx.turn_id,
        "user_id": ctx.user_id,
        "trace_id": format(span_ctx.trace_id, "032x") if span_ctx and span_ctx.trace_id else "",
        # The turn's root span, carried on every record so that "which span do I
        # annotate for turn X" is answerable from the event log alone — by the API
        # minutes later, by the notebook days later, by anyone with the file. A
        # separate turn->span index would be a second thing to keep correct.
        "turn_span_id": ctx.span_id,
        **fields,
    }
    event_log().write(record)
    _recent.append(record)
    for sink in tuple(_sinks):
        try:
            sink(record)
        except Exception as exc:  # noqa: BLE001 - telemetry never fails the caller
            logger.debug("event sink skipped a record: %s", exc)
    if span and span.is_recording():
        span.add_event(
            f"{kind}.{name}",
            attributes={
                k: (v if isinstance(v, (str, int, float, bool)) else json.dumps(v, default=str))
                for k, v in fields.items()
            },
        )
    return record


# --------------------------------------------------------------------------------
# Span helpers
# --------------------------------------------------------------------------------

def _stamp(span: Span) -> None:
    cfg = settings()
    ctx = current_context()
    span.set_attribute("ac.solution", cfg.solution)
    span.set_attribute("ac.agent", cfg.agent_name)
    span.set_attribute("ac.env", cfg.environment)
    span.set_attribute("ac.prompt_variant", cfg.prompt_variant)
    span.set_attribute("ac.session_id", ctx.session_id)
    span.set_attribute("ac.turn_id", ctx.turn_id)
    span.set_attribute("gen_ai.agent.name", cfg.agent_name)
    span.set_attribute("gen_ai.agent.id", cfg.agent_id)
    span.set_attribute("gen_ai.conversation.id", ctx.session_id)


@contextmanager
def stage(name: str, **attrs: Any) -> Iterator[Span]:
    """One lifecycle stage. Records duration, and failure as a span status.

    Exceptions are recorded and **re-raised**. A context manager that swallowed them
    would turn a crashed tool into a successful-looking trace, which is the specific
    thing observability is supposed to prevent.
    """
    started = time.perf_counter()
    with tracer.start_as_current_span(f"ac.{name}", kind=SpanKind.INTERNAL) as span:
        _stamp(span)
        span.set_attribute("ac.stage", name)
        for key, value in attrs.items():
            if isinstance(value, (str, int, float, bool)):
                span.set_attribute(f"ac.{key}", value)
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            _emit(
                "stage",
                name,
                # Same value as the ``ac.stage`` span attribute, in the sink that has no
                # span attributes. Without it the two sinks disagree about what a stage
                # is: the portal can group a turn by lifecycle stage and the event log —
                # which is what the evaluation harness, the KPI report and every number
                # in this repository are derived from — cannot.
                stage=name,
                status="error",
                error_type=type(exc).__name__,
                error=str(exc)[:400],
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise
        else:
            duration = round((time.perf_counter() - started) * 1000, 2)
            span.set_attribute("ac.duration_ms", duration)
            _emit("stage", name, stage=name, status="ok", duration_ms=duration, **{
                k: v for k, v in attrs.items()
                # ``stage`` is set above; a caller passing it as an attribute would be a
                # duplicate keyword and a TypeError raised from inside telemetry, which
                # would take the turn down with it.
                if k != "stage" and isinstance(v, (str, int, float, bool))
            })


@contextmanager
def tool_call(tool_name: str, arguments: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
    """One tool execution. Yields a mutable dict the caller fills with the outcome.

    The yielded dict is how a tool reports *domain* result shape — how many offers it
    returned, whether it hit the simulated-inventory-empty path — without this module
    needing to know anything about retail. Whatever the caller puts in it lands on the
    span and in the event log.
    """
    started = time.perf_counter()
    outcome: dict[str, Any] = {}
    args = arguments or {}
    with tracer.start_as_current_span(
        f"execute_tool {tool_name}", kind=SpanKind.INTERNAL
    ) as span:
        _stamp(span)
        span.set_attribute("ac.stage", "tool_execution")
        span.set_attribute("gen_ai.tool.name", tool_name)
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        if settings().record_content:
            span.set_attribute("gen_ai.tool.arguments", json.dumps(args, default=str)[:4000])
        try:
            yield outcome
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            _emit(
                "tool",
                tool_name,
                # The lifecycle stage a tool execution belongs to, in the sink that has no
                # span attributes. The span has carried ``ac.stage`` since this module was
                # written; the event record did not, so "group this turn by lifecycle
                # stage" was a question the portal could answer and the event log could
                # not — and the event log is what every number in this repository is
                # derived from.
                stage="tool_execution",
                status="error",
                error_type=type(exc).__name__,
                error=str(exc)[:400],
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                arguments=args,
                # Whatever the caller managed to put in the outcome dict before it raised.
                # The success path has always carried these; the failure path dropped them,
                # so a tool that recorded which surface it came from and *then* timed out
                # produced the one record where that attribution matters most and left it
                # out. Same duplicate-keyword guard as the success path, extended to the
                # keys this call sets itself.
                **{
                    k: v for k, v in outcome.items()
                    if k not in {"status", "stage", "error_type", "error", "duration_ms", "arguments"}
                },
            )
            raise
        else:
            duration = round((time.perf_counter() - started) * 1000, 2)
            span.set_attribute("ac.duration_ms", duration)
            status = str(outcome.get("status", "ok"))
            span.set_attribute("ac.tool.status", status)
            for key, value in outcome.items():
                if isinstance(value, (str, int, float, bool)):
                    span.set_attribute(f"ac.tool.{key}", value)
            _emit(
                "tool",
                tool_name,
                stage="tool_execution",
                status=status,
                duration_ms=duration,
                arguments=args,
                # ``status`` and ``stage`` are both set above. A tool putting either into
                # its outcome dict would be a duplicate keyword and a TypeError raised
                # from inside telemetry, which would take the turn down with it.
                **{k: v for k, v in outcome.items() if k not in {"status", "stage"}},
            )


def record_model_call(
    *,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    duration_ms: float,
    purpose: str = "agent",
    retries: int = 0,
    input_cost_per_1k: float | None = None,
    output_cost_per_1k: float | None = None,
) -> dict[str, Any]:
    """Tokens, latency and estimated cost for one model call.

    Cost is *estimated* and says so: it is token counts multiplied by the rates in
    ``AC_COST_PER_1K_*``. Every downstream number that uses it is labelled the same
    way, because the alternative — an unlabelled dollar figure in a business deck —
    is the kind of number that gets quoted back as measured.
    """
    cfg = settings()
    total = prompt_tokens + completion_tokens
    cost = round(
        (prompt_tokens / 1000.0) * (cfg.cost_per_1k_input if input_cost_per_1k is None else input_cost_per_1k)
        + (completion_tokens / 1000.0) * (cfg.cost_per_1k_output if output_cost_per_1k is None else output_cost_per_1k),
        6,
    )
    span = trace.get_current_span()
    if span and span.is_recording():
        span.set_attribute("gen_ai.request.model", model)
        span.set_attribute("gen_ai.usage.input_tokens", prompt_tokens)
        span.set_attribute("gen_ai.usage.output_tokens", completion_tokens)
        span.set_attribute("ac.cost_usd_estimated", cost)
        span.set_attribute("ac.model.retries", retries)
    return _emit(
        "model",
        purpose,
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total,
        duration_ms=round(duration_ms, 2),
        retries=retries,
        cost_usd_estimated=cost,
    )


def business_event(name: str, **fields: Any) -> dict[str, Any]:
    """A funnel event: ``session_started``, ``cart_created``, ``order_placed``…

    Kept distinct from stage and tool events on purpose. The funnel is a *product*
    measurement and has to survive refactoring of the agent's internals — renaming a
    tool must not silently change the conversion rate. So ``kpi.py`` derives every
    funnel stage from events of this kind alone, against a closed list of names it
    holds; tool and model events feed only the technical series beside the funnel.
    """
    return _emit("business", name, **fields)


def guardrail_event(name: str, *, action: str, detail: str = "", **fields: Any) -> dict[str, Any]:
    """A security control firing: injection detected, confirmation required, limit hit.

    Separate from ``business_event`` because these are read by a different audience
    and must never be filtered out as noise: an injection attempt that is blocked is
    a *success* of the system and a *signal* to the operator at the same time.
    """
    span = trace.get_current_span()
    if span and span.is_recording():
        span.set_attribute("ac.guardrail", name)
        span.set_attribute("ac.guardrail.action", action)
    return _emit("guardrail", name, action=action, detail=detail[:400], **fields)


def pseudonym(user_id: str) -> str:
    """The shopper as exported telemetry may name them: stable per person, never the id.

    The id itself is the Cosmos partition key, so it has data-access meaning and stays in
    the local event log. Same digest as the pseudonym the feedback path puts on annotations.
    """
    return "anon-" + hashlib.sha256((user_id or "").encode("utf-8")).hexdigest()[:12]


def trace_anchor() -> SpanContext:
    """Where in a trace the caller is now, to parent records emitted after it has moved on."""
    return trace.get_current_span().get_span_context()


@contextmanager
def exported_span(name: str, *, turn: SessionContext, parent: SpanContext | None) -> Iterator[Span]:
    """A short span of this solution's own, so that the records emitted inside it are exported.

    :func:`_emit` reaches Application Insights only through the current span, and only while
    that span is recording. A hosted turn is settled where neither holds: the platform's trace
    context arrives as a remote parent that records nothing, and a run that ends after its
    request outlives every span that request had. Records emitted in here go out with this
    span: in ``parent``'s trace, or in a trace of their own when there was none, stamped with
    ``turn``'s domain, session and turn, and with the shopper as a :func:`pseudonym`.
    """
    from opentelemetry import context as otel_context
    from opentelemetry.trace import NonRecordingSpan

    token = _ctx.set(turn)
    try:
        within = (
            trace.set_span_in_context(NonRecordingSpan(parent))
            if parent is not None and parent.is_valid else otel_context.Context()
        )
        with tracer.start_as_current_span(f"ac.{name}", context=within, kind=SpanKind.INTERNAL) as span:
            _stamp(span)
            span.set_attribute("enduser.pseudo.id", pseudonym(turn.user_id))
            yield span
    finally:
        _ctx.reset(token)


# --------------------------------------------------------------------------------
# Platform memory, observed from outside the SDK
# --------------------------------------------------------------------------------
#
# ``FoundryMemoryProvider`` does its work in ``before_run``/``after_run`` hooks that
# catch every exception, log a warning and return normally. That is a deliberate and
# correct choice by the SDK — a memory store must not take down a turn — but it has a
# consequence for anyone trying to report health: from the outside, a store that
# answers every request and a store that refuses every request look identical. The
# provider is attached, no exception propagates, and nothing this application writes
# ever fires.
#
# So availability has to be derived from the traces the hooks leave behind, which are:
#
# * ``state["previous_search_id"]`` — set only when a search *returned memories*. A
#   clean positive: the service answered with content.
# * ``state["previous_update_id"]`` — set only when ``begin_update_memories`` returned.
#   A clean positive for the write path.
# * a WARNING on the provider's own logger — the module logs warnings in exactly three
#   places, all of them memory-operation exception handlers, so one appearing during a
#   hook means an operation failed.
#
# None of the three is inferred from configuration, which is the property that matters:
# these say what an operation did, not what somebody enabled.

#: The provider module's logger. Keyed on the name rather than on message text, because
#: the three warnings it emits are the three memory-operation failures and nothing else
#: in that module logs at all — see the module-level audit note above.
MEMORY_PROVIDER_LOGGER = "agent_framework_foundry._memory_provider"


#: Which hook call the record now being logged belongs to.
#:
#: The logger is one object shared by the whole process, so a handler put on it during
#: one request is offered *every* record the provider emits, including another
#: shopper's. Nothing on a ``LogRecord`` says which call produced it — the SDK logs a
#: bare message from inside an exception handler — so the invocation has to be carried
#: by the caller, and a context variable is the one channel that follows an ``await``
#: without being shared across concurrent ones: each task runs in its own copy, and a
#: task the SDK starts underneath us inherits ours.
_WATCHED_INVOCATION: ContextVar[object | None] = ContextVar(
    "ac_memory_watch", default=None
)

#: The hook calls currently watching. Only ever read to answer "is this ambiguous?".
_LIVE_WATCHES: set[object] = set()


class _CaptureWarnings(logging.Handler):
    """Collects WARNING-or-worse records belonging to one hook call.

    ``token`` identifies the call. Every live watcher sees every record, so each one
    has to decide whether the record is its own; a handler that simply kept what it was
    offered reported another request's failure as this one's, under this request's
    shopper and session — the record read as a store that had refused *this* turn, and
    the turn it did refuse read as healthy.
    """

    def __init__(self, token: object) -> None:
        super().__init__(level=logging.WARNING)
        self.token = token
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        owner = _WATCHED_INVOCATION.get()
        if owner is None:
            # Nothing claimed it: logged outside any hook, or from a worker thread,
            # which starts with an empty context rather than a copy of ours. Ambiguous
            # only when more than one call is in flight — so a lone watcher still hears
            # it, as it always did, and concurrent ones all decline rather than all
            # claim it. Guessing is the failure mode being fixed.
            if _LIVE_WATCHES != {self.token}:
                return
        elif owner is not self.token:
            return
        # ``record.getMessage()`` can include an exception's ``str()``, which for an
        # Azure SDK error can name an endpoint. Truncated here and again by
        # ``guardrail_event``; the type and the fact of failure are the useful parts.
        self.messages.append(record.getMessage()[:200])


@contextmanager
def watch_memory_provider() -> Iterator[list[str]]:
    """Capture the provider's own failure warnings while one hook call runs.

    Scoped three ways: to the one logger, so it does not compete with the application's
    logging configuration; to this call, so a request running beside it keeps its own
    failures; and to the block, so nothing survives the return. The list it yields is
    filled in place: read it *after* the block.

    The identity is a plain object rather than a counter or an id, so that two calls
    can never collide however many the process makes, and nothing about the call has to
    be stored to compare it.
    """
    token = object()
    handler = _CaptureWarnings(token)
    provider_logger = logging.getLogger(MEMORY_PROVIDER_LOGGER)
    _LIVE_WATCHES.add(token)
    bound = _WATCHED_INVOCATION.set(token)
    provider_logger.addHandler(handler)
    try:
        yield handler.messages
    finally:
        # All three, in the reverse order, and in a ``finally`` so a hook that raises
        # leaves the process exactly as it found it: no handler on somebody else's
        # logger, no stale invocation in the context, no phantom watcher making a later
        # unattributed record look ambiguous.
        provider_logger.removeHandler(handler)
        _WATCHED_INVOCATION.reset(bound)
        _LIVE_WATCHES.discard(token)


def record_memory_operation(
    operation: str,
    *,
    duration_ms: float,
    served: bool,
    failures: Sequence[str] = (),
) -> dict[str, Any]:
    """One platform-memory hook, and what it was observed to do.

    ``operation`` is ``lookup`` or ``update``. ``served`` is the unambiguous positive:
    a lookup that returned memories, or an update the service accepted.

    Three statuses, and the third one is the honest part:

    * ``error`` — the provider logged a failure. The store was reached for and did not
      answer.
    * ``ok`` — ``served``. The store did a thing.
    * ``inconclusive`` — neither. A first turn with nothing stored yet looks exactly
      like this, and so does a search that silently returned zero rows. Reporting it as
      ``ok`` would be the same overstatement as reading a settings flag as health, so it
      gets its own name and stays out of any availability claim.
    """
    status = "error" if failures else ("ok" if served else "inconclusive")
    record = _emit(
        "memory",
        operation,
        status=status,
        served=served,
        duration_ms=round(duration_ms, 2),
        failure_count=len(failures),
    )
    if failures:
        # Surfaced as a guardrail too, because this is the runtime counterpart of the
        # ``memory_unavailable`` event ``build_memory_provider`` emits: that one means
        # the context would not open, this one means the context opened and the service
        # will not serve. An operator needs to see both in the same place.
        guardrail_event(
            "memory_operation_failed",
            action="degraded",
            operation=operation,
            detail=failures[0],
        )
    return record


# --------------------------------------------------------------------------------
# Human evaluation — annotating a finished trace
# --------------------------------------------------------------------------------
#
# Everything above this line is the machine describing its own work. This section is
# the one place a *person's* judgement enters the telemetry, and it is deliberately
# shaped by Foundry's ``gen_ai.evaluation.result`` convention rather than by this
# codebase's own event vocabulary — so the same thumbs-down a shopper clicks in the UI
# shows up in the portal's Annotation History next to one a reviewer left by hand, and
# both are filterable by the same three dimensions.
#
# Two things about the transport are not obvious and both are load-bearing:
#
# 1. **It is a log record, not a span event.** Span attributes are frozen when a span
#    ends, and feedback by definition arrives afterwards. Annotations are appended to
#    the trace as separate records that carry the trace's ids; nothing is overwritten,
#    which is why a trace can accumulate a history of judgements rather than only the
#    most recent one. ``microsoft.custom_event.name`` is what routes the record to the
#    ``customEvents`` table instead of ``traces``.
#
# 2. **The trace and span ids must be the annotated turn's.** An annotation emitted in
#    whatever context happens to be current is not wrong-looking — it exports cleanly,
#    it appears in the table, it counts in aggregates — it is simply attached to
#    nothing, and the drill-down from "satisfaction dropped" to "here is the
#    conversation" silently stops working. So the ids are reconstituted into a
#    non-recording span and made current for exactly the duration of the emit.

#: The two scales Foundry renders, and the arithmetic each implies. A closed table
#: rather than parameters at the call site: ``threshold`` decides pass/fail, and a
#: caller that could pass its own would be able to declare its own scores passing.
SCALES: dict[str, dict[str, Any]] = {
    # Thumbs up / thumbs down. Every Foundry project is preseeded with this template
    # against the metric name ``task_completion``, so a boolean annotation under that
    # name is readable in the portal with no setup at all.
    "boolean": {"type": "boolean", "min": 0.0, "max": 1.0, "threshold": 1.0},
    # A five-point rating. Three and above passes, which is Foundry's default and is
    # kept rather than tuned — a threshold nobody else shares is a number that has to
    # be explained every time it is quoted.
    "likert5": {"type": "ordinal", "min": 1.0, "max": 5.0, "threshold": 3.0},
}

#: Who formed the judgement. ``builder`` is a reviewer working in a Microsoft
#: observability surface; ``end_user`` is a person using the product. Kept apart
#: because they answer different questions — a builder's thumbs-down is a bug report,
#: a shopper's is a satisfaction signal — and averaging them produces a number that is
#: neither.
SOURCES = ("end_user", "builder")

#: Annotations go out through the standard library's logging, because that is the pipe
#: ``configure_azure_monitor`` attaches its OTel handler to. The logger carries its own
#: INFO level so that raising ``AC_LOG_LEVEL`` to quiet a noisy run cannot also throw
#: away the feedback collected during it.
_annotation_logger = logging.getLogger("ac.shopping.human_evaluation")
_annotation_logger.setLevel(logging.INFO)


def _hex_id(value: str, *, length: int) -> int | None:
    """Parse a trace or span id. ``None`` when the string is not one.

    All-zero ids fail too. They are the OpenTelemetry sentinel for *no span*, and a
    span context built from them is invalid — accepted by the constructor, dropped by
    the exporter, which is the worst of the available failure modes.
    """
    text = (value or "").strip().lower()
    if len(text) != length:
        return None
    try:
        parsed = int(text, 16)
    except ValueError:
        return None
    return parsed or None


@contextmanager
def _annotating(trace_id: str, span_id: str) -> Iterator[bool]:
    """Make a finished turn's span current. Yields whether it worked."""
    tid = _hex_id(trace_id, length=32)
    sid = _hex_id(span_id, length=16)
    if tid is None or sid is None:
        yield False
        return

    from opentelemetry import context as otel_context
    from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState

    span_context = SpanContext(
        trace_id=tid,
        span_id=sid,
        is_remote=True,
        # Sampled, explicitly. An annotation inherits the flags of the context it is
        # emitted in, and an unsampled one is discarded on the way out — which would
        # mean feedback silently disappearing for exactly the traces that were kept.
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
        trace_state=TraceState(),
    )
    token = otel_context.attach(trace.set_span_in_context(NonRecordingSpan(span_context)))
    try:
        yield True
    finally:
        otel_context.detach(token)


def human_evaluation(
    *,
    metric: str,
    score: float,
    scale: str = "boolean",
    explanation: str = "",
    trace_id: str = "",
    span_id: str = "",
    source: str = "end_user",
    actor: str = "human",
    response_id: str = "",
    conversation_id: str = "",
    enduser_pseudo_id: str = "",
    evaluation_id: str = "",
    tags: dict[str, str] | None = None,
    annotated_turn_id: str | None = None,
) -> dict[str, Any]:
    """Annotate one turn with a human judgement. Returns the local record.

    Emits ``gen_ai.evaluation.result`` inside the annotated turn's trace context, and
    writes the same judgement to the local event log so that satisfaction can be
    reported by ``kpi.py`` and the evaluation harness without a Log Analytics
    workspace, an ingestion delay, or RBAC on either.

    Args:
        metric: What was judged — ``task_completion``, ``recommendation_quality``.
            Free-form by convention, but see :data:`feedback.METRICS`, which is the
            closed set this solution actually collects.
        score: ``0.0``/``1.0`` on the boolean scale, ``1.0``–``5.0`` on likert5.
        scale: A key of :data:`SCALES`.
        explanation: The annotator's own words. Must already be sanitised — this is
            free text from a browser heading for a telemetry pipeline.
        trace_id: 32 hex characters, from the annotated turn.
        span_id: 16 hex characters, from the annotated turn's root span.
        source: One of :data:`SOURCES`.
        actor: ``human``, or ``automated`` for a judge model scoring the same metric.
        response_id: The model response being judged, when there is one.
        conversation_id: The session, so the portal can group a conversation's
            annotations.
        enduser_pseudo_id: A pseudonymous id for the annotator. Never the real one —
            see the note below.
        evaluation_id: Identity of this annotation, for de-duplication.
        tags: Extra dimensions. This solution passes the prompt variant and execution
            mode, which is what makes "did the optimized prompt make people happier"
            answerable in the portal rather than only in the local report.
        annotated_turn_id: Which turn this judgement is *about*, when that is not the
            turn the caller is currently bound to. Defaults to the ambient context,
            which is right for the judge — it binds the turn it is scoring — and wrong
            for the feedback endpoint, where the bound turn belongs to the request and
            the target is whatever ownership check upstream was willing to vouch for.
            Pass ``""`` to say, and mean, *no turn*: every join downstream keys on this
            field, so an annotation that names nothing joins to nothing.

    Raises:
        ValueError: on an unknown scale, or a score outside it.

    Note:
        ``enduser.id`` — the signed-in identity — is deliberately never set. The
        attribute exists and Foundry accepts it; the shopper id here is also the Cosmos
        partition key, so writing it into an events table would put an identifier with
        data-access meaning into a surface with different retention and a much wider
        audience. The pseudonymous id is enough to count distinct annotators, which is
        the only question the satisfaction numbers ask of it.
    """
    spec = SCALES.get(scale)
    if spec is None:
        raise ValueError(f"unknown scale {scale!r}; expected one of {sorted(SCALES)}")
    value = float(score)
    if not spec["min"] <= value <= spec["max"]:
        raise ValueError(
            f"score {value} is outside [{spec['min']}, {spec['max']}] for scale {scale!r}"
        )
    if value != int(value):
        # Foundry's scales are ordinal, not continuous. A 3.5 renders as neither three
        # stars nor four and aggregates into an average nobody can act on.
        raise ValueError(f"score {value} must be a whole number on scale {scale!r}")

    label = "pass" if value >= spec["threshold"] else "fail"
    cfg = settings()
    ctx = current_context()

    internal = {
        "gen_ai.evaluation.type": spec["type"],
        "gen_ai.evaluation.min_value": str(spec["min"]),
        "gen_ai.evaluation.max_value": str(spec["max"]),
        "gen_ai.evaluation.threshold": str(spec["threshold"]),
        # Every metric this solution collects is better when it is larger. Stated
        # anyway, because it is what tells the portal which direction of a trend line
        # to colour, and a metric that means the opposite would be indistinguishable
        # without it.
        "gen_ai.evaluation.desirable_direction": "increase",
        "gen_ai.agent.version": cfg.agent_version,
    }

    attributes: dict[str, Any] = {
        "microsoft.custom_event.name": "gen_ai.evaluation.result",
        "gen_ai.evaluation.name": metric,
        "gen_ai.evaluation.score.value": value,
        "gen_ai.evaluation.score.label": label,
        "microsoft.gen_ai.evaluation.actor.type": actor,
        "gen_ai.agent.id": cfg.agent_id,
        "gen_ai.agent.name": cfg.agent_name,
        "internal_properties": json.dumps(internal),
        # Telemetry isolation, the same three dimensions as every span. An annotation
        # that could not be attributed to this solution would be indistinguishable from
        # one left on a neighbouring workload sharing the component.
        "ac.solution": cfg.solution,
    }
    if actor == "human":
        # Only a human judgement carries a human source. An automated re-score emitted
        # with ``microsoft.gen_ai.human_evaluation.source`` set would be swept into the
        # portal's human-feedback filters and into every satisfaction number derived
        # from them — a model marking its own homework, counted as a customer.
        attributes["microsoft.gen_ai.human_evaluation.source"] = (
            source if source in SOURCES else "end_user"
        )
    if explanation:
        attributes["gen_ai.evaluation.explanation"] = explanation[:1000]
    if response_id:
        attributes["gen_ai.response.id"] = response_id
    if conversation_id:
        attributes["gen_ai.conversation.id"] = conversation_id
    if enduser_pseudo_id:
        attributes["enduser.pseudo.id"] = enduser_pseudo_id
    if evaluation_id:
        attributes["microsoft.gen_ai.human_evaluation.id"] = evaluation_id
    for key, tag in (tags or {}).items():
        attributes[f"microsoft.gen_ai.evaluation.tags.{key}"] = str(tag)

    with _annotating(trace_id, span_id) as correlated:
        _annotation_logger.info("gen_ai.evaluation.result", extra=attributes)

    if not correlated:
        # Recorded, not dropped, and visibly uncorrelated. Feedback on a turn whose
        # span identity this process no longer holds is still a satisfaction data
        # point; what it cannot do is be clicked through to. Reporting it as a normal
        # annotation would overstate how much of the signal is actionable.
        logger.warning(
            "annotation %r for turn %s has no usable trace context — recorded locally "
            "and exported without trace correlation",
            metric, ctx.turn_id,
        )

    return _emit(
        "feedback",
        metric,
        score=value,
        label=label,
        scale=scale,
        evaluation_type=spec["type"],
        threshold=spec["threshold"],
        source=source if actor == "human" else "",
        actor=actor,
        explanation=explanation[:1000],
        correlated=correlated,
        trace_id=trace_id,
        annotated_span_id=span_id,
        annotated_turn_id=ctx.turn_id if annotated_turn_id is None else annotated_turn_id,
        evaluation_id=evaluation_id,
    )


# --------------------------------------------------------------------------------
# Exporter wiring
# --------------------------------------------------------------------------------

class SolutionSpanProcessor(SpanProcessor):
    """Stamps solution identity on spans this code did not create.

    ``SpanProcessor`` is the only hook that reaches spans created inside the agent
    framework and the Azure SDKs. Without it, ``ac.solution`` would be present on the
    handful of spans this module opens and absent from every ``chat`` and HTTP span
    beneath them — and telemetry isolation dimension 2 would be a claim rather than a
    property.

    Attributes can only be written at ``on_start``: OpenTelemetry freezes them once a
    span ends, and a write at ``on_end`` is dropped with a warning.

    Subclassing the SDK's base class rather than duck-typing the four public methods,
    because ``MultiSpanProcessor`` also calls a *private* ``_on_ending`` hook on each
    child, and a processor that does not have it raises ``AttributeError`` from inside
    ``span.end()`` — which surfaces as a 500 on every request that opens a span.

    The reason that is worth a paragraph: the failure only happens when an exporter is
    actually installed. With no connection string this processor is never registered,
    so the entire test suite passed and the first sign of it was a real server with
    real configuration returning 500 to every turn.
    """

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        cfg = settings()
        existing = span.attributes or {}
        if not existing.get("ac.solution"):
            span.set_attribute("ac.solution", cfg.solution)
        if not existing.get("gen_ai.agent.name"):
            span.set_attribute("gen_ai.agent.name", cfg.agent_name)
        if not existing.get("gen_ai.agent.id"):
            span.set_attribute("gen_ai.agent.id", cfg.agent_id)
        ctx = _ctx.get()
        if ctx is not None:
            span.set_attribute("ac.session_id", ctx.session_id)
            span.set_attribute("ac.turn_id", ctx.turn_id)

    def on_end(self, span: Any) -> None:  # pragma: no cover - interface requirement
        pass

    def shutdown(self) -> None:  # pragma: no cover
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:  # pragma: no cover
        return True


_configured = False


def connection_string_problem(value: str | None) -> str | None:
    """Why ``value`` cannot export, or ``None`` when nothing is obviously wrong.

    Deliberately narrow: it asks one question — does the string say *where* to send
    anything — because that is the only part whose absence fails silently. A malformed
    key or a wrong region fails loudly and needs no help from here.

    Two fields answer that question and either is enough. ``IngestionEndpoint`` gives
    the address outright. ``EndpointSuffix`` names the cloud and the SDK assembles
    ``dc.<suffix>`` from it, or ``<location>.dc.<suffix>`` when ``Location`` is present
    as well; both are documented shapes and both land under an allow-listed domain, so
    neither reaches the failure below. ``Location`` on its own is *not* enough — the
    SDK has no suffix to attach it to, ignores it, and falls back exactly as a key-only
    string does.

    A connection string carrying only ``InstrumentationKey`` is accepted by
    ``configure_azure_monitor``, by the Bicep that stores it and by every deployment
    tool that moves it, and then exports nothing at all. The exporter defaults its
    endpoint to the legacy ``dc.services.visualstudio.com``; that host redirects to a
    regional ``*.applicationinsights.azure.com`` one; and the exporter refuses the
    redirect, because its allow-list compares *suffixes* and those two hosts sit under
    different entries. Every export ends ``FAILED_NOT_RETRYABLE``. The only symptom is
    a repeated ``Refusing cross-origin redirect`` line from inside the SDK, which names
    neither this variable nor the missing field.

    This is not hypothetical, which is why it is worth a function. Both Container Apps
    ran this way: the value reached them through an azd environment where an unquoted
    ``;`` had truncated it at the first field, so provisioning and deployment both
    reported success and no telemetry ever arrived. ``tests/test_telemetry.py`` pins
    the two SDK behaviours this reasoning rests on, so that if a future version stops
    defaulting to the legacy endpoint the test fails rather than this text quietly
    describing a bug that no longer exists.
    """
    if not value:
        return None
    fields = {
        part.split("=", 1)[0].strip().lower()
        for part in value.split(";")
        if "=" in part
    }
    # Either field answers "where", so either one clears the guard. ``location`` is
    # deliberately absent from this set: accepting it would clear precisely the values
    # that still fall back, which is the one mistake a guard like this cannot afford.
    if not fields & {"ingestionendpoint", "endpointsuffix"}:
        return (
            "APPLICATIONINSIGHTS_CONNECTION_STRING has neither an IngestionEndpoint "
            "nor an EndpointSuffix field, so the exporter falls back to the legacy "
            "endpoint and every export is refused as a cross-origin redirect. "
            "Telemetry will appear to be configured and will reach nothing. Copy the "
            "whole connection string from the Application Insights resource — it has "
            "four fields — and quote it, because an unquoted ';' truncates it at the "
            "first."
        )
    return None


def configure(force: bool = False) -> bool:
    """Wire OpenTelemetry to Application Insights. Returns whether it took.

    Idempotent, because both the API server and the agent host call it and in a
    single-process local run that is the same process.

    Returns ``False`` with a warning rather than raising when there is no connection
    string. A missing exporter must not stop the agent from serving — the local event
    log still captures everything, so evaluations and KPIs are unaffected, and the
    only thing lost is the portal view.
    """
    global _configured
    if _configured and not force:
        return True

    cfg = settings()
    if not cfg.appinsights_connection_string:
        logger.warning(
            "APPLICATIONINSIGHTS_CONNECTION_STRING unset — spans stay local "
            "(%s). Evaluations and KPIs are unaffected.",
            event_log().path,
        )
        _configured = True
        return False

    # Warn and carry on, rather than refusing to attach the exporter. The operator
    # asked for telemetry; declining to configure it would trade a loud failure for a
    # quiet one, and the suffix analysis above is specific to the public cloud. One
    # line naming the variable and the missing field is the whole improvement — it
    # replaces several hundred SDK redirect errors that name neither.
    problem = connection_string_problem(cfg.appinsights_connection_string)
    if problem:
        logger.warning("%s", problem)

    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
        from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
    except ImportError as exc:  # pragma: no cover - optional dependency
        logger.warning("azure-monitor-opentelemetry not installed (%s)", exc)
        _configured = True
        return False

    configure_azure_monitor(
        connection_string=cfg.appinsights_connection_string,
        resource=Resource.create(
            {
                # -> cloud_RoleName. Telemetry isolation dimension 1.
                SERVICE_NAME: cfg.otel_service_name,
                # -> application_Version. Dimension 3.
                SERVICE_VERSION: cfg.application_version,
            }
        ),
        # Keep every span. With neither `sampling` nor `sampling_ratio` set,
        # azure-monitor-opentelemetry falls back to a rate-limited sampler at a few
        # spans per second, and one orchestrated turn emits well over that inside a
        # second. The cost is not throughput, it is truth: the sampler drops whole
        # spans and marks survivors with an itemCount, so portal aggregates stay
        # roughly right while individual traces lose their *parent*. Everything
        # downstream of this — evaluations, the funnel, the ROI ledger — joins on
        # those parents.
        sampling_ratio=1.0,
    )

    # After configure_azure_monitor, which installs the provider this attaches to.
    # Registering first would attach the processor to the no-op default provider and
    # silently do nothing — spans would export without the attribute, which looks
    # exactly like the bug it exists to prevent.
    provider = trace.get_tracer_provider()
    if hasattr(provider, "add_span_processor"):
        provider.add_span_processor(SolutionSpanProcessor())
    else:  # pragma: no cover
        logger.warning("tracer provider has no add_span_processor — spans unattributed")

    _configured = True
    logger.info(
        "tracing configured: role=%s version=%s",
        cfg.otel_service_name,
        cfg.application_version,
    )
    return True


#: Requests that get no span. Each of these is either answered identically for every
#: caller or polled on a timer, so a span per request measures nothing and is billed for
#: anyway — ``sampling_ratio=1.0`` above means nothing downsamples them later.
#: ``/api/health`` is read continuously by the platform's probe; the rest is the built
#: UI, which is static and cached by the browser. Comma-delimited regexes, searched
#: against the URL, which is the form the instrumentation takes.
_DEFAULT_EXCLUDED_URLS = r"/api/health,/assets/,favicon,\.(js|css|map|png|jpg|svg|woff2?|ico)$"


def instrument_asgi(app: Any, tracer_provider: Any = None) -> bool:
    """Give every HTTP request a span. Returns whether instrumentation was installed.

    Without one, a request has no span until the turn opens its own — and the controls
    that run *before* the turn then have nowhere to record. :func:`_emit` writes to the
    local event log unconditionally and reaches Application Insights only through
    ``span.add_event`` under ``is_recording()``, so an edge control such as
    ``client_identity_ignored``, raised by ``api._IdentityMiddleware`` before any handler
    is reached, was written into the container's own file and never exported — with an
    empty ``trace_id`` on the record, because there was no trace to name it after. A
    guardrail that fires only where nobody can read it is indistinguishable from one that
    does not fire, and that is how it was found: a spoofed identity header was correctly
    ignored, the control correctly fired, and every view outside the container showed
    nothing at all.

    Explicit, rather than left to the distro. ``configure_azure_monitor`` does instrument
    FastAPI, by replacing ``fastapi.FastAPI`` with an instrumented subclass — which
    covers applications constructed *after* it runs and cannot retrofit one that already
    exists. This application is constructed in ``api.create_app`` and configured from its
    lifespan, which is strictly later, so the automatic path never applied to it. The
    symptom is identical to the library not being installed, which is the reason this
    carried on for so long.

    Safe to call before :func:`configure`. The instrumentation resolves its tracer
    through the API's proxy provider, which forwards to whichever provider is installed
    afterwards; the ordering hazard documented in :func:`configure` is specific to span
    *processors*, which attach to a provider instance and cannot be moved.

    ``tracer_provider`` exists so a test can read the spans this produces without
    installing a global provider — the same reason the fixtures here swap
    :data:`tracer` rather than calling ``set_tracer_provider``. The server never passes
    it.
    """
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    except ImportError as exc:  # pragma: no cover - optional dependency
        logger.warning(
            "opentelemetry-instrumentation-fastapi not installed (%s) — controls that "
            "fire at the edge stay in %s", exc, event_log().path,
        )
        return False

    if getattr(app, "_is_instrumented_by_opentelemetry", False):
        return True
    # ``None`` means "read OTEL_PYTHON_FASTAPI_EXCLUDED_URLS", so an operator who has set
    # that keeps it; the default only fills the silence.
    excluded = (
        None if os.environ.get("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS")
        else _DEFAULT_EXCLUDED_URLS
    )
    # Wraps the whole Starlette stack rather than joining it, so the request span is
    # outermost however much middleware is added beside it, and every one of them —
    # identity first — runs inside the span.
    #
    # ``exclude_spans`` is not a preference. By default this instrumentation opens a
    # child span per ASGI message, and ``/api/chat/stream`` is server-sent events: one
    # message per token-ish chunk, so a single streamed answer would produce dozens of
    # spans that say nothing the request span does not, at ``sampling_ratio=1.0``, on the
    # latency-sensitive path. The request span is the unit of work here; the chunks are
    # transport.
    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls=excluded,
        tracer_provider=tracer_provider,
        exclude_spans=["send", "receive"],
    )
    return bool(getattr(app, "_is_instrumented_by_opentelemetry", False))


def flush(timeout_ms: int = 5000) -> bool:
    """Push buffered spans to Application Insights. Returns whether it completed.

    Called on SIGTERM, before the server drains. The exporter batches — which is the
    right default, one HTTP call per span would dominate the latency of a turn — but
    it means the last few seconds of a container's life are sitting in a queue when
    the process is told to stop. In a hosted agent that is precisely the window that
    contains the failure someone is about to go looking for.

    The event log needs no flushing: it opens, appends and closes per record, so a
    ``kill -9`` loses at most the record being written. Slower per event, and worth
    it — the KPI and evaluation reports read that file, and a truncated tail there is
    a wrong number rather than a missing one.
    """
    provider = trace.get_tracer_provider()
    force = getattr(provider, "force_flush", None)
    if force is None:
        return False
    try:
        return bool(force(timeout_millis=timeout_ms))
    except Exception:  # noqa: BLE001 — shutdown paths must not raise
        logger.exception("span flush failed")
        return False


#: Loggers that emit one or more INFO records per outbound HTTP call — including the
#: telemetry uploads this process makes itself, which makes them self-sustaining at
#: volume. Damped by name rather than by lowering the root level, because the point of
#: configuring logging at all is to see this package's own ``logger.exception`` output.
#: This started as a volume problem and turned out to be a disclosure one. Reading the
#: hosted container's logs showed the Cosmos SDK printing every request and response
#: header at INFO: the account host name, the managed identity client id, and
#: ``x-ms-documentdb-partitionkey`` — which in this schema *is* the shopper id, so one
#: routine read published a user identifier into platform logs. The SDK redacts
#: ``authorization`` and ``traceparent``, so no token escaped; everything around them did.
#:
#: The reason it escaped is worth more than the fix. ``azure.core.pipeline.policies.
#: http_logging_policy`` was already here — Cosmos does not use it. It ships its own
#: ``azure.cosmos._cosmos_http_logging_policy``, a sibling under a name this list had
#: never heard of, and an exact-match list silences exactly what somebody thought of.
#: So the entries below are now *namespaces* wherever a namespace is what is meant.
#: ``logging`` propagates a level to descendants, so ``azure.cosmos`` covers the policy
#: and anything added beside it later, while real warnings and errors still come through.
#:
#: ``httpx2`` is the same shape of miss, without the disclosure: a second copy of httpx
#: vendored under a different module name, so ``httpx`` above never applied to it.
_NOISY_LOGGERS = (
    "azure.core.pipeline.policies.http_logging_policy",
    "azure.cosmos",
    "azure.identity",
    "azure.monitor.opentelemetry.exporter",
    "urllib3.connectionpool",
    "httpx",
    "httpx2",
)


def configure_logging(level: str | None = None) -> str:
    """Set up process logging for an entry point. Returns the level applied.

    Both entry points need this and neither gets it for free. Uvicorn installs handlers
    on its own loggers and leaves the root logger alone, so without an explicit
    ``basicConfig`` every ``logger.exception`` in this package goes nowhere: a turn
    fails, the shopper is told something went wrong, and the access log shows a clean
    ``200 OK``. That is not a hypothetical — a ``ValueError`` in the offline planner
    survived a full HTTP smoke test that way, and had to be reproduced in-process
    before it could be read at all.
    """
    level = (level or os.environ.get("AC_LOG_LEVEL") or "info").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return level


def snapshot() -> dict[str, Any]:
    """What the health endpoint reports about telemetry. No secret material."""
    cfg = settings()
    return {
        "otel_service_name": cfg.otel_service_name,
        "application_version": cfg.application_version,
        "solution_attribute": cfg.solution,
        "exporter": "application-insights" if cfg.appinsights_connection_string else "local-only",
        "event_log": str(event_log().path),
    }


__all__ = [
    "SCALES",
    "SOURCES",
    "STAGES",
    "SessionContext",
    "bind_session",
    "bind_trace",
    "business_event",
    "configure",
    "configure_logging",
    "current_context",
    "event_log",
    "execution_mode",
    "flush",
    "guardrail_event",
    "human_evaluation",
    "instrument_asgi",
    "record_model_call",
    "session_events",
    "set_execution_mode",
    "snapshot",
    "stage",
    "tool_call",
    "trace_ids_in",
    "turn_events",
    "turn_trace_ids",
    "use_event_log",
]
