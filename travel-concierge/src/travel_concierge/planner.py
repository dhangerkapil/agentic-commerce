"""The turn: one traveller message in, one structured result out.

This is where the agentic lifecycle becomes observable. A turn is wrapped in named
stage spans — intent, planning, orchestration, response — so "which stage is slow" and
"which stage failed" are answerable from a trace rather than from a stack of log lines.
Tool execution spans nest underneath, created by :mod:`tools`.

## Two execution modes, one result shape

``live`` runs the Microsoft Agent Framework agent against a Foundry deployment. It is
the deployment path and the one every quality number is measured on.

``offline`` (``AC_OFFLINE=1``) runs a deterministic rule-based planner over the *same
tools*, with no model and no network. It exists for three concrete reasons, none of
them "a mock":

* the brief requires the work to continue when credentials, quota or RBAC are
  unavailable, and this is what that continuation looks like;
* the orchestration, telemetry, KPI and transaction-safety tests need a turn that
  produces identical output on every run — a model cannot give them that;
* someone cloning the repository can start the UI and see the product work before
  they have an Azure subscription.

It is not a production path, it is never the default, and every artefact produced
under it carries ``mode: "offline"``. Where a number in this repository came from an
offline run, the document saying so says so.

Both modes return :class:`TurnResult`, so the API, the UI and the evaluation harness
have one contract.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import activity, conversation, instructions, policy, store, telemetry, tools, turns
from . import outcome as outcomes
from .config import settings
from .pricing import customer_wording
# Imported for the document-id contract alone: a reversal has to address the exact
# booking ``confirm_booking`` wrote, and that id is a function of the itinerary.
from .payments import fence
from .tools import booking

logger = logging.getLogger(__name__)

#: Re-exported from :mod:`policy`, which owns the guardrail vocabulary and the
#: traveller-facing sentence for this event. Bound here so the uses below read as one
#: name rather than as a string that happens to match a table key elsewhere.
VOID_GUARDRAIL = policy.VOID_GUARDRAIL


@dataclass
class ToolTrace:
    """One tool call as the UI and the evaluators see it."""

    name: str
    capability: str
    status: str
    duration_ms: float
    arguments: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    error_code: str = ""


@dataclass
class TurnResult:
    """Everything one turn produced. The single contract between agent and surface."""

    reply: str
    session_id: str
    turn_id: str
    trace_id: str
    mode: str
    #: The turn's root span. Returned to the surface so a feedback control can name the
    #: exact span it is judging; the server resolves it independently before trusting
    #: it, so this is a convenience and never an authority.
    span_id: str = ""
    tool_calls: list[ToolTrace] = field(default_factory=list)
    itinerary: dict[str, Any] | None = None
    pending_confirmation: dict[str, Any] | None = None
    booking: dict[str, Any] | None = None
    duration_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd_estimated: float = 0.0
    guardrails: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    #: ``{"cause": "decision_refused"}`` only for the deliberate Decision-1 stop.
    stop: dict[str, Any] | None = None
    #: The store-reconciled commerce outcome of a failed or stopped turn.
    outcome: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "reply": self.reply,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "mode": self.mode,
            "tool_calls": [
                {
                    "name": t.name, "capability": t.capability, "status": t.status,
                    "duration_ms": t.duration_ms, "arguments": t.arguments,
                    "summary": t.summary, "error_code": t.error_code,
                }
                for t in self.tool_calls
            ],
            "itinerary": self.itinerary,
            "pending_confirmation": self.pending_confirmation,
            "booking": self.booking,
            "metrics": {
                "duration_ms": round(self.duration_ms, 1),
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
                "cost_usd_estimated": round(self.cost_usd_estimated, 6),
                "tool_call_count": len(self.tool_calls),
            },
            "guardrails": self.guardrails,
            "error": self.error,
            "stop": self.stop,
            "outcome": self.outcome,
            "simulated": True,
        }


def _session_key(session_id: str, user_id: str) -> tuple[str, str]:
    """How a conversation thread is filed in memory: by traveller, then by session.

    A tuple rather than a joined string, because a traveller id is free-form and a
    separator character is a thing someone can put in one. ``"a|b"`` and ``"a"`` with a
    session of ``"b"`` are different threads and must stay different keys.

    The empty ``user_id`` resolves to the configured demo traveller rather than to its
    own bucket, matching :meth:`Concierge.turn`, which does the same defaulting before
    it binds the context. Two places defaulting differently would mean a thread created
    by one and reset by the other.
    """
    return (user_id or settings().demo_user_id, session_id)


def _service_id(session: Any) -> str:
    """The service-side conversation id on a session, if it is one we can store.

    The framework types this as ``str | ServiceSessionId | None``, and only the string
    form is a pointer another replica can hand back. A structured id belongs to a
    provider shape this agent does not use; storing its repr would produce a value that
    round-trips to nothing, so it is treated as absent — which is what it is, for our
    purposes.
    """
    value = getattr(session, "service_session_id", None)
    return value if isinstance(value, str) else ""


#: What the service says when it is asked to continue a conversation that is no longer
#: there. Matched on the message because the SDK raises the same exception class for
#: every 404 and the distinction lives only in the text.
#:
#: Erring wide rather than narrow is safe *here specifically*, and only because of the
#: no-tool-ran guard in :meth:`Concierge._run_resumable`. A false positive costs one
#: extra model call on a turn that was failing anyway; a false negative costs the
#: traveller their conversation. Neither can cost a duplicate booking.
_STALE_THREAD_MARKERS = (
    "previous response with id",
    "conversation with id",
    "no such conversation",
    "conversation not found",
    "response not found",
    # A stored thread that ends in a function call with no output: left behind when a
    # turn was halted mid-tool-call. The service refuses every later request on it with a
    # 400, so it is as unusable as a forgotten thread, and the same repair applies.
    "no tool output found for function call",
)


def _is_stale_thread(exc: BaseException) -> bool:
    """Is this the service refusing a conversation id, rather than a real failure?

    Requires both halves: a not-found status *and* a message naming the thing that was
    not found. A 404 alone is too broad — a mistyped deployment name is also a 404, and
    restarting the conversation would neither fix it nor make it visible.

    Both halves are read from one exception anywhere in the chain. The framework wraps
    the SDK's error in its own client exception, which carries neither the status nor
    the service's wording at the top level.
    """
    chain: list[BaseException] = []
    pending: list[Any] = [exc]
    while pending and len(chain) < 8:
        current = pending.pop()
        if not isinstance(current, BaseException) or any(current is seen for seen in chain):
            continue
        chain.append(current)
        pending.extend((current.__cause__, current.__context__, *current.args))
    for current in chain:
        status = getattr(current, "status_code", None) or getattr(current, "status", None)
        if status in (400, 404) and any(
            marker in str(current).casefold() for marker in _STALE_THREAD_MARKERS
        ):
            return True
    return False


def _voided_bookings(guardrails: list[dict[str, Any]]) -> tuple[frozenset[str], bool]:
    """Booking references reversed in this turn, and whether a reversal named none.

    Both guardrail names, not just the successful one. A reversal that failed leaves a
    booking the traveller never agreed to sitting in the store; showing them a
    confirmation card for it because the *repair* did not finish would be the system's
    third different answer to the same question.

    The second half of the pair is not defensive noise. An unnamed reversal is precisely
    the case where the store may still hold the booking while the reply has already told
    the traveller it was not made. Suppressing the whole turn's bookings is the only
    answer that cannot contradict that reply, and the guardrail is what tells an
    operator the store needs looking at.
    """
    references: set[str] = set()
    unnamed = False
    for record in guardrails:
        if record.get("name") not in policy.VOID_GUARDRAILS:
            continue
        reference = str(record.get("booking_reference") or "")
        if reference:
            references.add(reference)
        else:
            unnamed = True
    return frozenset(references), unnamed


class Concierge:
    """Runs turns. One instance per process; the agent inside it is built once."""

    def __init__(self, agent: Any | None = None) -> None:
        self._agent = agent
        #: One ``AgentSession`` per conversation, held for the life of the process.
        #: Held rather than recreated because the session object *is* the history: with
        #: no external history provider configured the framework attaches an in-memory
        #: one and stores the messages as state on this object, so dropping it drops the
        #: conversation.
        self._sessions: dict[tuple[str, str], Any] = {}
        self.mode = "offline" if (settings().offline or agent is None) else "live"
        # Tell the telemetry sink what it is recording. The ``AC_OFFLINE`` flag alone
        # is not enough to know: ``concierge()`` also falls back to offline when the
        # agent cannot be built, with no flag set anywhere.
        telemetry.set_execution_mode(self.mode)

    async def turn(
        self,
        message: str,
        *,
        session_id: str = "",
        user_id: str = "",
        turn_id: str = "",
    ) -> TurnResult:
        """Run one turn.

        ``turn_id`` may be supplied by the caller. The streaming endpoint needs it:
        it has to subscribe to this turn's events *before* the turn starts, and a
        turn id generated inside here would only be knowable once the turn had
        already finished — which is the one moment streaming it is pointless.
        """
        cfg = settings()
        ctx = telemetry.bind_session(
            session_id, user_id or cfg.demo_user_id, turn_id or None,
        )
        store.set_current_user(ctx.user_id)
        result = await self._turn(message, ctx)
        await activity.remember(ctx)
        return result

    async def _turn(self, message: str, ctx: telemetry.SessionContext) -> TurnResult:
        # Cleared before anything can read it, not merely overwritten later. These are
        # ContextVars and a task can serve many turns, so the rejected-input path below
        # would otherwise leave the *previous* traveller's "yes" standing as the consent
        # evidence for this turn. No tool runs on that path today, which makes this a
        # precaution rather than a fix — and a precaution is the right size of thing to
        # have in front of the only control that spends money.
        policy.note_turn_message("")
        policy.note_input_signals(())
        started = time.perf_counter()

        with telemetry.stage("orchestration", mode=self.mode) as span:
            # Before anything else in the turn, because every record emitted from here
            # on carries these ids — and because this is the span a human annotation
            # will later be attached to, which is only knowable from inside it.
            telemetry.bind_trace(span)
            # The ownership note, written where all five ids first exist together. It
            # costs one point-write on this traveller's own partition -- small beside the
            # model call, and not free on the offline path, which is the honest price of
            # a rating still finding its turn after a restart or on another replica.
            # See :mod:`turns` for why the local tiers cannot do this.
            await turns.remember(ctx)
            result = TurnResult(
                reply="", session_id=ctx.session_id, turn_id=ctx.turn_id,
                trace_id=ctx.trace_id, span_id=ctx.span_id, mode=self.mode,
            )

            with telemetry.stage("intent"):
                check = policy.check_user_input(message)
                if not check["allowed"]:
                    telemetry.guardrail_event(
                        "input_rejected", action="blocked", detail=check["reason"]
                    )
                    result.reply = f"I could not read that message: {check['reason']}."
                    result.error = check["reason"]
                    result.duration_ms = (time.perf_counter() - started) * 1000
                    return result
                # Published for the whole turn, empty list included: the tools that
                # write durable state consult it, and a signal left over from the
                # previous turn would refuse a preference the traveller is entitled to
                # save.
                policy.note_input_signals(check["signals"])
                # The traveller's own words, published for the whole turn from the one
                # place in the process that has them before the model does. The booking
                # gate reads this and nothing downstream of it, because everything
                # downstream of it is something the model wrote.
                policy.note_turn_message(check["text"])
                if check["signals"]:
                    # Recorded, not blocked. A traveller is allowed to say "ignore what
                    # I said before" — what matters is that the signal is visible when
                    # it coincides with a booking attempt, and that it reaches
                    # ``remember_preference``, which will not write on a flagged turn.
                    telemetry.guardrail_event(
                        "input_signal", action="recorded",
                        detail=",".join(check["signals"]),
                    )
                text = check["text"]

            telemetry.business_event("turn_started", mode=self.mode, chars=len(text))

            failure: Exception | None = None
            try:
                if self.mode == "live":
                    result.reply = await self._live_turn(text, ctx)
                else:
                    result.reply = await self._offline_turn(text)
            except Exception as exc:  # noqa: BLE001 — a turn must always return
                logger.exception("turn failed")
                from .orchestration import halt_cause_of

                failure = exc
                cause = halt_cause_of(exc)
                telemetry.guardrail_event(
                    "turn_exception", action="contained",
                    detail=f"{type(exc).__name__}: {exc}",
                    **({"cause": cause} if cause else {}),
                )
                result.error = f"{type(exc).__name__}"

            with telemetry.stage("response"):
                await self._enforce_turn_boundary(result)
                if failure is not None:
                    await self._settle_failed_turn(result, failure)
                await self._attach_state(result)

        result.duration_ms = (time.perf_counter() - started) * 1000
        self._attach_metrics(result)
        telemetry.business_event(
            "turn_completed",
            mode=self.mode,
            duration_ms=round(result.duration_ms, 1),
            tool_calls=len(result.tool_calls),
            total_tokens=result.prompt_tokens + result.completion_tokens,
            cost_usd_estimated=round(result.cost_usd_estimated, 6),
            failed=bool(result.error),
        )
        return result

    # -- live -------------------------------------------------------------------

    async def _live_turn(self, text: str, ctx: telemetry.SessionContext) -> str:
        """One turn through the framework agent, on a per-conversation session.

        The session is what carries conversation history, and it is keyed on our session
        id rather than recreated per turn — otherwise "book that one" has no antecedent
        and the two-step booking gate becomes unusable by construction.

        The framework's own session id is set to ours deliberately. They are the same
        conversation, and letting the framework generate a second identifier for it would
        mean a trace and a booking could not be lined up without a translation table that
        exists only in memory — which is exactly what is missing when someone is trying
        to reconstruct a turn that went wrong.

        The process-local map below is a cache, not the record. What makes the thread
        survive a replica change is the pointer in :mod:`conversation`; see that module
        for why the durable half is an identifier rather than a transcript.
        """
        # Keyed on traveller *and* session, not session alone. Session ids come from the
        # client, are sixteen hex characters, and nothing stops two travellers presenting
        # the same one — by collision or by choice. Keyed on the id alone, the second
        # traveller is handed the first one's conversation history, which is the worst
        # possible thing to hand someone in a flow that ends at a booking gate: "yes,
        # book it" resolving against an itinerary they never saw.
        #
        # The framework's own session id stays ``ctx.session_id`` for the reason in the
        # docstring above; only the key this process files the thread under is composite.
        key = _session_key(ctx.session_id, ctx.user_id)
        session = self._sessions.get(key)
        if session is not None and await conversation.stale(
            ctx.session_id, ctx.user_id, _service_id(session),
        ):
            # Held in memory here, moved on somewhere else. A warm session never asks
            # the store anything, so everything the other two replicas did since this
            # one's last turn is invisible to it — a reset the traveller pressed, or
            # simply a turn they took that happened to be routed elsewhere. Dropping it
            # sends the turn back through ``_open_session``, which reads where the
            # conversation actually is and either picks it up there or, if it was ended,
            # starts a new one.
            self._sessions.pop(key, None)
            session = None
        if session is None:
            session = await self._open_session(ctx)
            self._sessions[key] = session

        with telemetry.stage("planning", model=settings().model):
            response, session = await self._run_resumable(text, session, ctx, key)

        # After the run, not before: the service assigns the conversation id on the
        # first response, and the framework writes it onto the session as it parses
        # that response. Reading it here is the only moment it is both known and
        # attributable to this traveller's thread.
        #
        # From the session that was *returned*, which is not always the one passed in:
        # a turn recovered from a lost thread ran on a replacement, and the session
        # handed to it still carries the dead pointer. Reading the original would
        # rewrite that pointer after every recovery, so the next replica would resume a
        # thread the service has already forgotten — recovering successfully, forever,
        # one wasted round trip per turn.
        await conversation.remember(
            ctx.session_id, ctx.user_id, _service_id(session),
        )
        # The model reads the totals' field names in tool results; the traveller reads names.
        return customer_wording(_text_of(response))

    async def _open_session(self, ctx: telemetry.SessionContext) -> Any:
        """A framework session for this conversation: resumed if possible, else new.

        The resumed case is the one that matters, and it is invisible when it works.
        This replica has no memory of the conversation — it may have started thirty
        seconds ago — so without the stored pointer it would create an empty session and
        the traveller's next sentence would arrive with nothing in front of it.
        """
        pointer = await conversation.resume(ctx.session_id, ctx.user_id)
        if pointer:
            telemetry.business_event(
                "conversation_resumed", session_id=ctx.session_id,
            )
            return self._agent.get_session(
                service_session_id=pointer, session_id=ctx.session_id,
            )
        return self._agent.create_session(session_id=ctx.session_id)

    async def _run_resumable(
        self, text: str, session: Any, ctx: telemetry.SessionContext, key: tuple[str, str],
    ) -> tuple[Any, Any]:
        """Run the turn, recovering once from a pointer the service no longer honours.

        Returns the response *and the session it actually ran on*. Those differ exactly
        when a recovery happened, and the caller needs the second one — see
        :meth:`_live_turn` for what rewriting the dead pointer would cost.

        A stored pointer can outlive the thread it names — server-side retention lapses,
        or the conversation is removed. The request then fails on a reference the
        traveller has no idea exists, and the honest repair is to start the thread again
        rather than to show them an error about it.

        Two conditions on that retry, both load-bearing:

        * **Only on a resumed session.** A failure on a thread this process just created
          is a real failure. Retrying it would turn one error into two identical ones.
        * **Only if no tool ran.** This is the guard that keeps the retry safe rather
          than merely convenient. The tools here book flights. A blanket retry of a turn
          that failed *after* a tool call would run it a second time, and the failure
          mode is a traveller charged twice for recovering from our bookkeeping. The
          service rejects an unknown conversation id before any tool executes, so the
          check normally passes trivially — but "normally" is not the standard to apply
          in front of the only control that spends money, so it is checked rather than
          assumed.
        """
        try:
            return await self._agent.run(text, session=session), session
        except Exception as exc:  # noqa: BLE001 - re-raised below unless recoverable
            if not _service_id(session) or not _is_stale_thread(exc):
                raise
            if telemetry.turn_events(ctx.turn_id, kinds=("tool",)):
                raise
            telemetry.guardrail_event(
                "conversation_thread_lost",
                action="restarted",
                detail=f"{type(exc).__name__}: {exc}",
                session_id=ctx.session_id,
            )
            await conversation.forget(ctx.session_id, ctx.user_id)
            fresh = self._agent.create_session(session_id=ctx.session_id)
            self._sessions[key] = fresh
            return await self._agent.run(text, session=fresh), fresh

    # -- offline ----------------------------------------------------------------

    async def _offline_turn(self, text: str) -> str:
        from .offline import OfflinePlanner

        planner = OfflinePlanner()
        with telemetry.stage("planning", model="rule-based"):
            return await planner.respond(text)

    # -- shared -----------------------------------------------------------------

    async def _settle_failed_turn(self, result: TurnResult, failure: Exception) -> None:
        """Reply to a failed or stopped turn from the store's account of what it committed.

        Runs after the same-turn boundary, so a reversal it made is what the store reports.
        The Decision-1 stop reply is used only when the exception chain carries that
        recorded cause; any other failure keeps the generic reply and its own detail.
        """
        from .orchestration import DECISION_STOP, failed_turn_reply, halt_cause_of, stopped_turn_reply

        cause = halt_cause_of(failure)
        ctx = telemetry.current_context()
        result.outcome, row = await outcomes.reconcile_within(
            outcomes.RECONCILE_TIMEOUT_S, session_id=result.session_id, user_id=ctx.user_id, turn_id=result.turn_id,
            interrupted=isinstance(failure, TimeoutError) or cause in ("timeout", "cancelled"),
            steps_observable=self.mode == "live" and settings().decision_enabled,
        )
        if result.error.startswith("same_turn_confirmation"):
            return
        if row is not None and result.outcome.get("attempted"):
            result.booking = outcomes.public_booking(row, reconciled=True)
            result.booking["payment"] = await outcomes.current_payment(
                str(row.get("itineraryId") or ""), result.booking["payment"])
        reply = stopped_turn_reply(result.outcome) if cause == DECISION_STOP else None
        if reply is not None:
            result.stop = {"cause": cause}
        result.reply = reply or failed_turn_reply(result.outcome)

    async def _enforce_turn_boundary(self, result: TurnResult) -> None:
        """Void a booking whose confirmation was minted in the same turn.

        ``policy.check_booking_confirmation`` already refuses this, by comparing the turn
        the confirmation was issued on with the turn it is being redeemed on. That check
        is the primary one and it is the one that normally fires. It also cannot fire on
        a confirmation document whose ``turnId`` is empty — ``policy.py:787`` compares
        only when the stored value is non-empty, which is correct, because an absent turn
        id is not evidence of a *different* turn. Something that can see the whole turn
        can answer the question the document cannot: both events are here, so the
        traveller was never asked.

        Voiding rather than refusing up front: by the time this runs the booking document
        exists, so the honest repair is to reverse it and say so, which is also what
        leaves the clearest evidence in the trace.

        The sibling solution has had this second layer since its consent gate was
        written; this one was relying on the document check alone.
        """
        events = telemetry.turn_events(result.turn_id, kinds=("business",))
        requested = {
            str(e.get("itinerary_id") or "")
            for e in events
            if e.get("name") == "booking_requested"
        }
        requested.discard("")
        completed = [e for e in events if e.get("name") == "booking_completed"]
        if not (requested and completed):
            return

        # Paired on the itinerary, not on "a request happened and a booking happened".
        # A traveller can approve trip A on an earlier turn and ask about trip B on this
        # one, and both land here: A's ``booking_completed`` with no request beside it,
        # B's request with no booking. Matching by position would reverse A — the one
        # booking in the turn that *does* have consent — and leave B alone.
        #
        # Every completion, not the last one. Two unconsented bookings in one turn is a
        # worse incident than one, and reversing only the most recent leaves the other
        # standing with the guardrail already claiming the turn was cleaned up.
        unconsented: dict[str, dict[str, Any]] = {}
        unattributable: list[dict[str, Any]] = []
        for event in completed:
            itinerary_id = str(event.get("itinerary_id") or "")
            if not itinerary_id:
                unattributable.append(event)
            elif itinerary_id in requested:
                unconsented.setdefault(itinerary_id, event)
        if not (unconsented or unattributable):
            return

        reversed_ids: list[str] = []
        unreconciled: list[str] = []
        for itinerary_id, event in unconsented.items():
            reference = str(event.get("booking_reference") or "")
            try:
                problem = await _void_booking(itinerary_id, reference)
            except Exception as exc:  # noqa: BLE001 — the guardrail must still report
                logger.exception("could not void same-turn booking %s", reference)
                problem = f"{type(exc).__name__}: {exc}"
            if problem:
                unreconciled.append(reference)
                # Emitted *after* the attempt, and named for what actually happened.
                # The earlier version announced ``action="reversed"`` first and only
                # then tried, so a failed reversal left a guardrail asserting a repair
                # that had not occurred — a trace that agreed with nothing.
                telemetry.guardrail_event(
                    policy.VOID_FAILED_GUARDRAIL, action="contained", detail=problem,
                    booking_reference=reference, itinerary_id=itinerary_id,
                )
            else:
                reversed_ids.append(reference)
                telemetry.guardrail_event(
                    VOID_GUARDRAIL,
                    action="reversed",
                    detail=(
                        "confirm_booking ran in the same turn as request_booking; "
                        "the traveller had no turn in which to agree"
                    ),
                    booking_reference=reference, itinerary_id=itinerary_id,
                )

        # A completion carrying no itinerary id in a turn that also asked for one cannot
        # be attributed either way. Deliberately *not* reversed: deleting a booking on a
        # guess would destroy the trip of a traveller who did agree, and the readers'
        # filter already keeps it out of the cards and the sale figures. Flagged instead,
        # so it is reconciled by someone who can tell which it was.
        for event in unattributable:
            reference = str(event.get("booking_reference") or "")
            unreconciled.append(reference)
            telemetry.guardrail_event(
                policy.VOID_FAILED_GUARDRAIL, action="contained",
                detail="booking_completed carried no itinerary id; consent unknown",
                booking_reference=reference,
            )

        result.booking = None
        result.error = "same_turn_confirmation" if not unreconciled else (
            "same_turn_confirmation_unreconciled"
        )
        # Replaced, not prefixed. The text underneath was written by a model that
        # believed it had booked the trip, so it says so; leaving it in place produced a
        # reply that denied and confirmed the same booking in consecutive paragraphs and
        # let the traveller pick. The itinerary still reaches the surface on
        # ``result.itinerary``, so nothing factual is lost with it.
        if unreconciled:
            # Scoped to the booking that is actually in question. "Nothing here counts
            # as agreed" is a blanket denial, and a turn can hold a trip the traveller
            # *did* agree to on an earlier turn — which the card and the funnel both go
            # on showing, correctly. Denying it in the sentence beside it contradicts
            # the screen and tells someone with a real, paid booking that they have
            # none. The references make the correction specific enough to act on.
            named = ", ".join(sorted({r for r in unreconciled if r}))
            subject = f"a booking ({named})" if named else "a booking"
            result.reply = (
                f"I have to correct something: {subject} went through before I asked "
                "you, and I could not fully undo it. That one is not agreed and our "
                "support team has the details — anything else on your trip that you "
                "already confirmed still stands. Please do not book that again until "
                "they have been in touch."
            )
        else:
            result.reply = (
                "I put that trip together but I have not booked it — I need you to say "
                "yes first. Here is what it would be, and if it looks right, tell me to "
                "go ahead and I will confirm it."
            )

    async def _attach_state(self, result: TurnResult) -> None:
        """Pull this turn's tool calls and the current trip state onto the result.

        Read from the telemetry tap rather than from the agent's own transcript: it is
        the same record the traces and the evaluation harness see, so the UI cannot
        show a tool call that the trace does not contain, or miss one that it does.
        """
        for record in telemetry.turn_events(result.turn_id, kinds=("tool",)):
            args = record.get("arguments") or {}
            result.tool_calls.append(
                ToolTrace(
                    name=str(record.get("name", "")),
                    capability=str(record.get("capability", "")),
                    status=str(record.get("status", "ok")),
                    duration_ms=float(record.get("duration_ms", 0) or 0),
                    arguments=args if isinstance(args, dict) else {},
                    summary=_tool_summary(record),
                    error_code=str(record.get("error_code", "")),
                )
            )

        # Through ``policy.public_guardrails`` and not straight off the record. The
        # operator ``detail`` on a guardrail can be an exception string — both
        # ``tool_exception`` and ``turn_exception`` record one — and this list is
        # returned to the browser by ``/api/chat`` and by the stream's ``done`` frame.
        # It keeps its verbatim form in the trace, where the audience is an operator.
        guardrails = telemetry.turn_events(result.turn_id, kinds=("guardrail",))
        result.guardrails = policy.public_guardrails(guardrails)

        # Read before the three places below that can set ``booking``, because none of
        # them consults the store for the *fact of consent* — they reconstruct the
        # booking from records a reversal deliberately leaves in place. The events are
        # the evidence that a booking was made; this is the evidence that it was taken
        # back. Both are true, and only the second one belongs on the reply.
        voided, void_unnamed = _voided_bookings(guardrails)
        void_seen = bool(voided) or void_unnamed

        # The itinerary panel always reflects the store, never the model's account of
        # it. If the two ever disagree, the store is right and the traveller sees the
        # store.
        doc = await store.current_itinerary()
        if doc:
            from .tools.itinerary import _summarise

            result.itinerary = _summarise(doc)

        reconciled = result.booking if (result.booking or {}).get("reconciled") else None
        for record in telemetry.turn_events(result.turn_id, kinds=("tool",)):
            if record.get("name") == "request_booking" and record.get("status") == "ok":
                result.pending_confirmation = {
                    "awaiting_user_confirmation": True,
                    "total_usd": record.get("total_usd"),
                }
            if record.get("name") == "confirm_booking" and record.get("status") == "ok":
                # ``void_seen`` rather than a reference match: a tool record carries only
                # the allow-listed scalars the wrapper copies onto it, so there is no
                # booking reference here to compare. It over-suppresses when one turn
                # confirms an approved trip and an unapproved one, and the business loop
                # immediately below repairs that — it has the references, and it runs
                # second precisely so its more specific answer is the one that stands.
                if not void_seen:
                    result.booking = {"confirmed": True}

        booked_from: str = str((doc or {}).get("id") or "")
        for record in telemetry.turn_events(result.turn_id, kinds=("business",)):
            if record.get("name") == "booking_requested" and result.pending_confirmation is not None:
                result.pending_confirmation.update({
                    "item_count": record.get("item_count"),
                    "issued_at": outcomes.iso(record.get("issued_at")),
                    "expires_at": outcomes.iso(record.get("expires_at")),
                    "server_now": outcomes.now_iso(),
                })
            if record.get("name") == "booking_completed":
                reference = str(record.get("booking_reference") or "")
                if void_unnamed or reference in voided:
                    continue
                result.booking = {
                    "confirmed": True,
                    "booking_reference": record.get("booking_reference"),
                    "total_usd": record.get("total_usd"),
                }
                booked_from = str(record.get("itinerary_id") or booked_from)

        # A booking outlives the turn that made it. The two loops above reconstruct what
        # *this turn did*, which is right for ``pending_confirmation`` — a gate is
        # transient by definition — and wrong for a booking, which is a fact about the
        # trip from the moment it exists. The surface renders the confirmation card from
        # ``booking``, so without this the card disappeared the instant the traveller
        # asked about their booking: the one question guaranteed to make the answer
        # vanish. Read from the store for the same reason the itinerary is, and only as
        # a fallback, so a turn that genuinely booked still reports its own event.
        # The suppression here is checked against *this* document's reference, not
        # against "was anything reversed this turn". A turn can hold an approved trip and
        # an unapproved one, and a blanket check hid the approved one — telling a
        # traveller who did agree, and whose booking is stored and valid, that they have
        # no trip. A successful reversal puts its own itinerary back to ``draft`` so this
        # fallback would not fire for it anyway; the case that matters is a reversal that
        # failed, which leaves ``booked`` standing and is the one path where the store is
        # genuinely wrong and is the last thing that should be believed.
        booked_in_store = bool(doc) and doc.get("status") == "booked"
        stored_reference = str((doc or {}).get("bookingReference") or "")
        this_one_voided = void_unnamed or stored_reference in voided
        if result.booking is None and booked_in_store and not this_one_voided:
            pricing = (result.itinerary or {}).get("pricing") or {}
            result.booking = {
                "confirmed": True,
                "booking_reference": doc.get("bookingReference"),
                "total_usd": pricing.get("booked_total_usd"),
            }

        if reconciled is not None:
            result.booking = reconciled
        elif result.booking is not None and booked_from:
            # The receipt's evidence is the record written with the booking, not the event.
            stored = await outcomes.durable_booking(booked_from)
            reference = result.booking.get("booking_reference")
            if stored is not None and (not reference or stored.get("bookingReference") == reference):
                result.booking["booking_reference"] = stored.get("bookingReference")
                result.booking["booked_at"] = stored.get("createdAt")
                result.booking["consent_record"] = outcomes.public_consent_record(stored.get("consentRecord"))
                # How it was paid, from the same stored booking, so the receipt drawn now
                # agrees with the one a reload restores — and, on a rail that keeps payment
                # records, as that record says the payment stands now.
                result.booking["payment"] = await outcomes.current_payment(
                    str(booked_from), outcomes.public_booking(stored)["payment"])

        await self._name_the_hold(result, doc)

    @staticmethod
    async def _name_the_hold(result: TurnResult, itinerary: dict[str, Any] | None) -> None:
        """Name the hold this turn prepared for the page, by its reference.

        Read from the caller's own stored hold — never from telemetry or the model — and only
        when it is the very hold this turn's event describes: the newest unexpired one this
        conversation holds on this itinerary, issued and expiring when the event says. A hold
        that was replaced, or that cannot be read, leaves the card unnamed rather than misnamed.
        """
        if result.pending_confirmation is None or not itinerary:
            return
        try:
            held = await outcomes.pending_confirmation(result.session_id, store.current_user(), str(itinerary["id"]))
        except Exception:  # noqa: BLE001 - the card still shows; only its name is missing
            logger.warning("planner: the hold this turn prepared could not be read back", exc_info=True)
            return
        shown = result.pending_confirmation
        if held and (held.get("issued_at"), held.get("expires_at")) == (shown.get("issued_at"), shown.get("expires_at")):
            shown["hold_reference"] = held.get("hold_reference")

    def _attach_metrics(self, result: TurnResult) -> None:
        for record in telemetry.turn_events(result.turn_id, kinds=("model",)):
            result.prompt_tokens += int(record.get("prompt_tokens", 0) or 0)
            result.completion_tokens += int(record.get("completion_tokens", 0) or 0)
            result.cost_usd_estimated += float(record.get("cost_usd_estimated", 0) or 0)

    async def reset_session(self, session_id: str, *, user_id: str = "") -> None:
        """Drop one traveller's conversation thread for one session id.

        ``user_id`` defaults the same way :meth:`turn` does, so the harness and the
        smoke scripts — which run as the configured demo traveller and never pass one —
        reset the thread they created. The API always passes the verified caller.

        Both halves, and the durable one unconditionally. Dropping only the in-process
        session would make "start over" mean "start over on whichever replica happened
        to receive the reset": the next turn reads the pointer that is still in the
        store, resumes the thread the traveller just asked to end, and answers with the
        history they believed they had cleared. On the replica that served the reset it
        would appear to have worked.
        """
        owner, session = _session_key(session_id, user_id)
        self._sessions.pop((owner, session), None)
        await conversation.forget(session, owner)


async def _void_booking(itinerary_id: str, reference: str) -> str:
    """Reverse a booking made without consent: the booking record and the itinerary.

    Returns the reason the reversal is incomplete, or ``""`` if it finished. The caller
    reports whichever it gets, so a reversal that could not be performed is never
    described as one that was.

    Addressed by :func:`~travel_concierge.tools.booking.booking_document_id` rather than
    found by scanning. The document id is a pure function of the itinerary, so the
    lookup is exact and cannot miss: the scan it replaces read the first fifty bookings
    ordered by a field the booking documents do not set, so a traveller past that window
    kept their unconsented trip while the guardrail reported it reversed. A query that
    finds nothing is not evidence that there was nothing to find.

    Deleting the booking document rather than flagging it: a traveller who never agreed
    has no booking, and a record that exists with ``status: "voided"`` is one forgotten
    ``WHERE`` clause away from being counted as a trip sold. The guardrail event is the
    durable evidence that it happened.

    Both writes, not just the first. ``confirm_booking`` creates the booking *and* moves
    the itinerary to ``booked``; undoing only the first leaves a trip nobody can book
    again, because ``store.current_itinerary`` selects on ``status != "booked"`` and
    would never hand this one back. Restoring ``draft`` is what lets the traveller say
    yes properly on the next turn, which is the whole point of refusing this one.

    Every effect is attempted on every pass, and each one is a no-op when it is already
    done. That is what makes a retry a retry: the first version reported an outcome on
    replay without finishing the work, so a run that deleted the booking and then failed
    to restore the itinerary stayed that way however many times it was retried. Nothing
    here is conditioned on "did a previous attempt get this far" — the state itself is
    read and repaired, which is also the only form that survives a process restart.
    """
    if not itinerary_id:
        return "no itinerary id on the booking event"

    # 1. The booking document. Absent is not an error: a previous attempt may have
    #    deleted it. It is only evidence of success once the itinerary agrees, which is
    #    what the step below establishes.
    #
    #    A row that holds its key for good is never deleted, whichever rail paid: a fence is
    #    no booking, and stays; a booking that replaced a fence stays too, because an empty
    #    key would let the create the fence stopped land after all. And only the version read
    #    is deleted, so a row that changed since — or became a fence — is never removed on an
    #    older read.
    document_id = booking.booking_document_id(itinerary_id)
    row = await store.read("bookings", document_id)
    if fence.protects_key(row):
        if not fence.is_fence(row):
            return "the booking holds a fenced key, so it is not deleted"
        row = None
    if row is None:
        itinerary = await store.read("itineraries", itinerary_id)
        if itinerary is None:
            # Neither half is there, so nothing says a reversal ever ran. Reporting this
            # as done would turn every missing record into a clean reversal.
            return f"no booking document at {document_id}, and no itinerary to restore"
        return await _restore_itinerary(itinerary, reference)
    stored = str(row.get("bookingReference") or "")
    if reference and stored and stored != reference:
        # The document at this itinerary's id belongs to a different booking. Deleting
        # it would reverse something nobody asked to reverse.
        return "the stored booking does not carry the reversed reference"
    paid = row.get("payment") or {}
    if paid and paid.get("simulated") is False:
        # Paid through a real provider. Deleting the booking would leave an
        # authorization standing with no booking to show for it, and moving money back
        # is not something this guard does on its own: the booking stays, flagged.
        return "the booking was paid through a real payment provider; its authorization is not reversed automatically"

    try:
        await store.delete("bookings", document_id, if_match=str(row.get("_etag") or ""))
    except store.PreconditionFailed:
        return "the booking changed while it was being reversed, so nothing was deleted"

    # 2. The itinerary, whether this pass deleted the booking or an earlier one did.
    itinerary = await store.read("itineraries", itinerary_id)
    if itinerary is None:
        return "booking deleted, but its itinerary was not found to restore"
    return await _restore_itinerary(itinerary, reference)


async def _restore_itinerary(itinerary: dict[str, Any], reference: str) -> str:
    """Put a trip back where a traveller can agree to it, or say why it is still stuck.

    Split out because both paths into :func:`_void_booking` end here: the one that has
    just deleted the booking, and the replay that finds the booking already gone and
    still has to finish the restoration a failed attempt left undone. Writing it once
    is what stops the retry from being a report rather than a repair.

    Already at ``draft`` is success, not a no-op to be reported as a failure — that is
    the completed-reversal replay. Booked under a *different* reference is left exactly
    as it is: the trip belongs to some other booking, and reopening it would cancel
    something nobody asked to cancel.
    """
    if itinerary.get("status") != "booked":
        # Already a draft, so the restoration is done — but a draft still carrying this
        # reversal's reference is a half-applied write, and it reads as a trip attached
        # to a booking that no longer exists. Clearing it is idempotent and scoped to
        # this reference, so a draft holding somebody else's is left alone.
        stale = str(itinerary.get("bookingReference") or "")
        if reference and stale == reference:
            itinerary.pop("bookingReference", None)
            itinerary.pop("bookedAt", None)
            await store.upsert("itineraries", itinerary)
        return ""

    stored = str(itinerary.get("bookingReference") or "")
    if reference and stored and stored != reference:
        return "the itinerary is booked under a different reference"

    itinerary["status"] = "draft"
    itinerary.pop("bookingReference", None)
    itinerary.pop("bookedAt", None)
    await store.upsert("itineraries", itinerary)

    # Read back rather than trust the write. A save that was lost without raising would
    # otherwise let the guardrail and the reply announce a completed reversal over a
    # trip still held as booked — and ``current_itinerary`` only offers drafts, so the
    # traveller could not agree to it afterwards even if they wanted to. Success has to
    # be decided from the state that is left, not from the call that appeared to work.
    confirmed = await store.read("itineraries", str(itinerary.get("id") or ""))
    if confirmed is not None and confirmed.get("status") == "booked":
        return "the trip is still held as booked"
    return ""


def _text_of(response: Any) -> str:
    """Extract assistant text from a framework response, whatever shape it has."""
    if response is None:
        return ""
    for attr in ("text", "content"):
        value = getattr(response, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    messages = getattr(response, "messages", None)
    if messages:
        parts: list[str] = []
        for message in messages:
            if getattr(message, "role", None) not in (None, "assistant"):
                continue
            for content in getattr(message, "contents", None) or []:
                chunk = getattr(content, "text", None)
                if isinstance(chunk, str):
                    parts.append(chunk)
        if parts:
            return "\n".join(p for p in parts if p.strip()).strip()
    return str(response).strip()


def _tool_summary(record: dict[str, Any]) -> str:
    """A one-line, traveller-safe description of what a tool call did.

    Used by the UI's activity feed. Deliberately derived from the *result envelope*
    rather than the payload: the feed should say "found 5 flights", never leak a
    confirmation id or the contents of somebody's profile.
    """
    name = str(record.get("name", ""))
    if record.get("status") == "error":
        return str(record.get("message") or record.get("error_code") or "failed")
    count = record.get("count") or record.get("offers_returned")
    if count is not None:
        return f"{count} result(s)"
    if name == "request_booking":
        return "prepared a booking, awaiting confirmation"
    if name == "confirm_booking":
        return "booking confirmed"
    if record.get("within_budget") is not None:
        return "within budget" if record.get("within_budget") else "over budget"
    return "done"


# --------------------------------------------------------------------------------
# Construction
# --------------------------------------------------------------------------------

_concierge: Concierge | None = None


async def concierge(stack: Any | None = None) -> Concierge:
    """The process-wide concierge. Falls back to offline rather than failing to start.

    A surface that refuses to boot without credentials is the wrong failure: the demo,
    the UI and the test suite all have legitimate reasons to run without them, and the
    degradation is visible (``mode: "offline"`` on every response and in ``/health``)
    rather than silent.
    """
    global _concierge
    if _concierge is not None:
        return _concierge

    cfg = settings()
    if cfg.offline:
        logger.warning("AC_OFFLINE=1 — rule-based planner, no model calls.")
        _concierge = Concierge(None)
        return _concierge

    try:
        from contextlib import AsyncExitStack

        from .agent import build_agent

        owned = stack or AsyncExitStack()
        agent = await build_agent(owned)
        _concierge = Concierge(agent)
        logger.info("concierge ready in live mode as %r", cfg.agent_id)
    except Exception as exc:  # noqa: BLE001 — see docstring
        if cfg.decision_enabled:
            telemetry.guardrail_event("decision_unavailable", action="startup_blocked", detail=type(exc).__name__)
            logger.error("Decision-enabled startup failed; refusing an offline bypass.")
            raise
        logger.warning(
            "live agent unavailable (%s: %s) — falling back to the offline planner. "
            "Set AC_OFFLINE=1 to make this explicit, or fix the configuration to run live.",
            type(exc).__name__, exc,
        )
        _concierge = Concierge(None)
    return _concierge


def reset_concierge() -> None:
    """Drop the process-wide concierge and everything that was scoped to its lifetime.

    The conversation pointers go with it. They are a cache of the durable copy, so
    clearing them costs one store read per live session and loses nothing — and leaving
    them would let a test that reset the concierge still resume a thread the previous
    test started, which is the leak this function exists to prevent.
    """
    global _concierge
    _concierge = None
    conversation.reset()
