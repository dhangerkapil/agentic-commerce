"""The turn: one shopper message in, one structured result out.

This is where the agentic lifecycle becomes observable. A turn is wrapped in named
stage spans — intent, planning, orchestration, response — so "which stage is slow" and
"which stage failed" are answerable from a trace rather than by reading a stack of log
lines. Tool execution spans nest underneath, created by :mod:`tools`.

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
* someone cloning the repository can start the UI and watch a cart fill up before they
  have an Azure subscription.

It is not a production path, it is never the default, and every artefact produced under
it carries ``mode: "offline"``. Where a number in this repository came from an offline
run, the document reporting it says so.

Both modes return :class:`TurnResult`, so the API, the UI and the evaluation harness
have exactly one contract to read.

## Why the checkout gate lives here and not in a tool

``request_checkout`` issues a confirmation and ``confirm_checkout`` redeems it, but
nothing inside either tool can stop a model from calling both inside a single turn and
"confirming" on the shopper's behalf. :meth:`Concierge._enforce_turn_boundary` is the
thing that can: it runs after the tools have, sees the whole turn, and voids an order
that was placed in the same turn its confirmation was created. That is the only place
in the system with enough context to tell consent from autocomplete.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from . import activity, conversation, offercache, policy, store, telemetry, turns
from . import outcome as outcomes
from .config import settings
# Imported for the document-id contract alone: a reversal has to address the exact
# order ``confirm_checkout`` wrote, and that id is a function of the cart.
from .payments import fence
from .tools import checkout

logger = logging.getLogger(__name__)

#: How many products the UI strip carries. Bounded because this list is serialised onto
#: every response and onto every streamed ``done`` frame, and a shopper who has run six
#: searches has been shown more rows than any panel can usefully display.
_PRODUCT_STRIP = 12

#: Re-exported from :mod:`policy`, which owns the guardrail vocabulary and the
#: shopper-facing sentence for this event. Bound here so the two uses below read as one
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
    cart: dict[str, Any] | None = None
    products: list[dict[str, Any]] = field(default_factory=list)
    comparison: dict[str, Any] | None = None
    pending_confirmation: dict[str, Any] | None = None
    order: dict[str, Any] | None = None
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
            "cart": self.cart,
            "products": self.products,
            "comparison": self.comparison,
            "pending_confirmation": self.pending_confirmation,
            "order": self.order,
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
    """How a conversation thread is filed in memory: by shopper, then by session.

    A tuple rather than a joined string, because a shopper id is free-form and a
    separator character is a thing someone can put in one. ``"a|b"`` and ``"a"`` with a
    session of ``"b"`` are different threads and must stay different keys.

    The empty ``user_id`` resolves to the configured demo shopper rather than to its own
    bucket, matching :meth:`Concierge.turn`, which does the same defaulting before it
    binds the context. Two places defaulting differently would mean a thread created by
    one and reset by the other.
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
#: shopper their conversation. Neither can cost a duplicate order.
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


def _voided_orders(guardrails: list[dict[str, Any]]) -> tuple[frozenset[str], bool]:
    """Order references reversed in this turn, and whether a reversal named none.

    Both guardrail names, not just the successful one. A reversal that failed leaves an
    order the shopper never agreed to sitting in the store; showing them a confirmation
    card for it because the *repair* did not finish would be the system's third
    different answer to the same question.

    The second half of the pair is not defensive noise. An unnamed reversal is precisely
    the case where the store may still hold the order while the reply has already told
    the shopper it was not placed. Suppressing the whole turn's orders is the only
    answer that cannot contradict that reply, and the guardrail is what tells an
    operator the store needs looking at.
    """
    references: set[str] = set()
    unnamed = False
    for record in guardrails:
        if record.get("name") not in policy.VOID_GUARDRAILS:
            continue
        reference = str(record.get("order_reference") or "")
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
        # Tell the telemetry sink what it is recording. The ``AC_OFFLINE`` flag alone is
        # not enough to know: ``concierge()`` also falls back to offline when the agent
        # cannot be built, with no flag set anywhere.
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

        ``turn_id`` may be supplied by the caller. The streaming endpoint needs it: it
        has to subscribe to this turn's events *before* the turn starts, and a turn id
        generated inside here would only become knowable once the turn had finished —
        which is the one moment streaming it is pointless.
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
        # Cleared before anything can read it, not merely overwritten later. One worker
        # serves many shoppers, and the rejected-input path below would otherwise leave
        # the *previous* shopper's "yes" standing as the consent evidence for this turn.
        policy.note_turn_message("")
        policy.note_input_signals(())
        started = time.perf_counter()

        with telemetry.stage("orchestration", mode=self.mode) as span:
            # Before anything else in the turn, because every record emitted from here
            # on carries these ids — and because this is the span a human annotation
            # will later be attached to, which is only knowable from inside it.
            telemetry.bind_trace(span)
            # The ownership note, written where all five ids first exist together. It
            # costs one point-write on this shopper's own partition -- small beside the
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
                # previous turn would refuse a preference the shopper is entitled to
                # save.
                policy.note_input_signals(check["signals"])
                # The shopper's own words, published for the checkout gate to read. The
                # normalised text rather than the raw argument, so the gate and the
                # injection scan are looking at the same string.
                policy.note_turn_message(check["text"])
                if check["signals"]:
                    # Recorded, not blocked. A shopper is allowed to say "forget what I
                    # said about the budget" — what matters is that the signal is
                    # visible in the trace when it coincides with a checkout attempt,
                    # and that it reaches ``remember_preference``, which will not write
                    # on a flagged turn.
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
        id rather than recreated per turn — otherwise "add the second one" has no
        antecedent and the two-step checkout gate becomes unusable by construction.

        The framework's own session id is set to ours deliberately. They are the same
        conversation, and letting the framework generate a second identifier for it would
        mean a trace and an order could not be lined up without a translation table that
        exists only in memory — which is exactly what is missing when someone is trying
        to reconstruct a turn that went wrong.

        The process-local map below is a cache, not the record. What makes the thread
        survive a replica change is the pointer in :mod:`conversation`; see that module
        for why the durable half is an identifier rather than a transcript.
        """
        # Keyed on shopper *and* session, not session alone. Session ids come from the
        # client, are sixteen hex characters, and nothing stops two shoppers presenting
        # the same one — by collision or by choice. Keyed on the id alone, the second
        # shopper is handed the first one's conversation history, which is the worst
        # possible thing to hand someone in a flow that ends at a checkout gate: "yes,
        # place it" resolving against a cart they never saw.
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
            # one's last turn is invisible to it — a reset the shopper pressed, or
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
        # attributable to this shopper's thread.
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
        return _text_of(response)

    async def _open_session(self, ctx: telemetry.SessionContext) -> Any:
        """A framework session for this conversation: resumed if possible, else new.

        The resumed case is the one that matters, and it is invisible when it works.
        This replica has no memory of the conversation — it may have started thirty
        seconds ago — so without the stored pointer it would create an empty session and
        the shopper's next sentence would arrive with nothing in front of it.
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
        or the conversation is removed. The request then fails on a reference the shopper
        has no idea exists, and the honest repair is to start the thread again rather
        than to show them an error about it.

        Two conditions on that retry, both load-bearing:

        * **Only on a resumed session.** A failure on a thread this process just created
          is a real failure. Retrying it would turn one error into two identical ones.
        * **Only if no tool ran.** This is the guard that keeps the retry safe rather
          than merely convenient. The tools here place orders. A blanket retry of a turn
          that failed *after* a tool call would run it a second time, and the failure
          mode is a shopper charged twice for recovering from our bookkeeping. The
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
            result.order = outcomes.public_order(row, reconciled=True)
            result.order["payment"] = await outcomes.current_payment(str(row.get("cartId") or ""), result.order["payment"])
        reply = stopped_turn_reply(result.outcome) if cause == DECISION_STOP else None
        if reply is not None:
            result.stop = {"cause": cause}
        result.reply = reply or failed_turn_reply(result.outcome)

    async def _enforce_turn_boundary(self, result: TurnResult) -> None:
        """Void an order whose confirmation was minted in the same turn.

        The instructions tell the agent to ask before confirming, and a model that
        follows them will never trip this. A model that does not — or one steered by
        text it read in a product listing — reaches ``confirm_checkout`` with an id it
        obtained forty milliseconds earlier from its own ``request_checkout`` call, and
        every check inside ``confirm_checkout`` passes, because every one of them is
        about whether the confirmation is *valid*. None of them can be about whether a
        human saw it. Only something that can see the whole turn can ask that.

        Voiding rather than refusing up front: by the time this runs the order document
        exists, so the honest repair is to reverse it and say so, which is also what
        leaves the clearest evidence in the trace.
        """
        # Business events, not tool records. A tool record carries only the four
        # allow-listed scalars ``tools.shop_tool`` copies onto it, so the order
        # reference is not on one; the ``order_placed`` event is where it lives, and
        # it is emitted only on the success path, which is exactly the condition here.
        events = telemetry.turn_events(result.turn_id, kinds=("business",))
        requested = {
            str(e.get("cart_id") or "")
            for e in events
            if e.get("name") == "checkout_requested"
        }
        requested.discard("")
        placed = [e for e in events if e.get("name") == "order_placed"]
        if not (requested and placed):
            return

        # Paired on the cart, not on "a request happened and an order happened". A
        # shopper can approve cart A on an earlier turn and start checking out cart B on
        # this one, and both land here: A's ``order_placed`` with no request beside it,
        # B's request with no order. Matching by position would reverse A — the one order
        # in the turn that *does* have consent — and leave B alone.
        #
        # Every order, not the last one. Two unconsented orders in one turn is a worse
        # incident than one, and reversing only the most recent leaves the other standing
        # with the guardrail already claiming the turn was cleaned up.
        unconsented: dict[str, dict[str, Any]] = {}
        unattributable: list[dict[str, Any]] = []
        for event in placed:
            cart_id = str(event.get("cart_id") or "")
            if not cart_id:
                unattributable.append(event)
            elif cart_id in requested:
                unconsented.setdefault(cart_id, event)
        if not (unconsented or unattributable):
            return

        unreconciled: list[str] = []
        for cart_id, event in unconsented.items():
            reference = str(event.get("order_reference") or "")
            try:
                problem = await _void_order(cart_id, reference)
            except Exception as exc:  # noqa: BLE001 — the guardrail must still report
                logger.exception("could not void same-turn order %s", reference)
                problem = f"{type(exc).__name__}: {exc}"
            if problem:
                unreconciled.append(reference)
                # Emitted *after* the attempt, and named for what actually happened. The
                # earlier version announced ``action="reversed"`` first and only then
                # tried, so a failed reversal left a guardrail asserting a repair that
                # had not occurred — a trace that agreed with nothing.
                telemetry.guardrail_event(
                    policy.VOID_FAILED_GUARDRAIL, action="contained", detail=problem,
                    order_reference=reference, cart_id=cart_id,
                )
            else:
                telemetry.guardrail_event(
                    VOID_GUARDRAIL,
                    action="reversed",
                    detail=(
                        "confirm_checkout ran in the same turn as request_checkout; "
                        "the shopper had no turn in which to agree"
                    ),
                    order_reference=reference, cart_id=cart_id,
                )

        # An order carrying no cart id in a turn that also asked to check one out cannot
        # be attributed either way. Deliberately *not* reversed: deleting an order on a
        # guess would destroy the purchase of a shopper who did agree, and the readers'
        # filter already keeps it out of the cards and the sale figures. Flagged instead,
        # so it is reconciled by someone who can tell which it was.
        for event in unattributable:
            reference = str(event.get("order_reference") or "")
            unreconciled.append(reference)
            telemetry.guardrail_event(
                policy.VOID_FAILED_GUARDRAIL, action="contained",
                detail="order_placed carried no cart id; consent unknown",
                order_reference=reference,
            )

        result.order = None
        result.error = "same_turn_confirmation" if not unreconciled else (
            "same_turn_confirmation_unreconciled"
        )
        # Replaced, not prefixed. The text underneath was written by a model that
        # believed it had placed the order, so it says so; leaving it in place produced a
        # reply that denied and confirmed the same order in consecutive paragraphs and
        # let the shopper pick. The cart still reaches the surface on ``result.cart``, so
        # nothing factual is lost with it.
        if unreconciled:
            # Scoped to the order that is actually in question. "Nothing here counts as
            # agreed" is a blanket denial, and a turn can hold an order the shopper
            # *did* agree to on an earlier turn — which the card and the funnel both go
            # on showing, correctly. Denying it in the sentence beside it contradicts
            # the screen and tells someone with a real, paid order that they have none.
            # The references make the correction specific enough to act on.
            named = ", ".join(sorted({r for r in unreconciled if r}))
            subject = f"an order ({named})" if named else "an order"
            result.reply = (
                f"I have to correct something: {subject} went through before I asked "
                "you, and I could not fully undo it. That one is not agreed and our "
                "support team has the details — anything else you already confirmed "
                "still stands. Please do not order that again until they have been in "
                "touch."
            )
        else:
            result.reply = (
                "I prepared that order but I have not placed it — I need you to say yes "
                "first. Here is what it would be, and if it looks right, tell me to go "
                "ahead and I will confirm it."
            )

    async def _attach_state(self, result: TurnResult) -> None:
        """Pull this turn's tool calls and the current cart onto the result.

        Read from the telemetry tap rather than from the agent's own transcript: it is
        the same record the traces and the evaluation harness see, so the UI cannot
        show a tool call the trace does not contain, or miss one that it does.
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

        # Read before the business loop below, because that loop rebuilds ``order`` from
        # the ``order_placed`` event — which a reversal deliberately does not delete. The
        # event is the evidence that the order was placed; this is the evidence that it
        # was taken back. Both are true, and only the second one belongs on the reply.
        voided, void_unnamed = _voided_orders(guardrails)

        # The cart panel always reflects the store, never the model's account of it. If
        # the two disagree, the store is right and the shopper sees the store.
        doc = await store.current_cart()
        if doc:
            from .tools.cart import _summarise

            result.cart = _summarise(doc)

        # The product strip comes from the offer cache, not from this turn's tool
        # payloads. Several tools present products and none of them agree on a key —
        # ``search_catalog`` returns ``products``, ``compare_products`` returns
        # ``ranked``, ``get_product`` returns a bare row — and the cache is already the
        # one place every one of them writes to. It is also session-scoped, so the strip
        # keeps showing what the shopper saw two turns ago instead of emptying itself
        # the moment they ask a follow-up question about something already on screen.
        result.products = (await offercache.shown())[:_PRODUCT_STRIP]

        for record in telemetry.turn_events(result.turn_id, kinds=("business",)):
            name = record.get("name")
            if name == "comparison_presented":
                result.comparison = {
                    "product_ids": list(record.get("product_ids") or []),
                    "winner_id": str(record.get("winner_id") or ""),
                    "criteria": list(record.get("criteria") or []),
                    "ranked": list(record.get("ranked") or []),
                    "tradeoffs": list(record.get("tradeoffs") or []),
                    "cross_category": bool(record.get("cross_category")),
                    "need": str(record.get("need") or ""),
                    "note": str(record.get("note") or ""),
                }
            if name == "checkout_requested":
                result.pending_confirmation = {
                    "awaiting_user_confirmation": True,
                    "order_total_usd": record.get("order_total_usd"),
                    "item_count": record.get("item_count"),
                    "line_count": record.get("line_count"),
                    "issued_at": outcomes.iso(record.get("issued_at")),
                    "expires_at": outcomes.iso(record.get("expires_at")),
                    "server_now": outcomes.now_iso(),
                }
            if name == "order_placed":
                reference = str(record.get("order_reference") or "")
                if void_unnamed or reference in voided:
                    # Reversed earlier in this same response stage. The reply already
                    # says the order was not placed and the document is gone from the
                    # store; drawing the confirmation card anyway would make the surface
                    # the only place in the system still claiming the sale happened.
                    continue
                if result.order is not None and result.order.get("reconciled"):
                    continue
                result.order = {
                    "confirmed": True,
                    "order_reference": record.get("order_reference"),
                    "order_total_usd": record.get("order_total_usd"),
                    "line_count": record.get("line_count"),
                }
                # The receipt's evidence is the record written with the order, not the event.
                stored = await outcomes.durable_order(str(record.get("cart_id") or ""))
                if stored is not None and str(stored.get("orderReference") or "") == reference:
                    result.order["placed_at"] = stored.get("placedAt")
                    result.order["consent_record"] = outcomes.public_consent_record(stored.get("consentRecord"))
                    # How it was paid, from the same stored order, so the receipt drawn now
                    # agrees with the one a reload restores — and, on a rail that keeps
                    # payment records, as that record says the payment stands now.
                    result.order["payment"] = await outcomes.current_payment(
                        str(record.get("cart_id") or ""), outcomes.public_order(stored)["payment"])

        await self._name_the_hold(result, doc)

    @staticmethod
    async def _name_the_hold(result: TurnResult, cart: dict[str, Any] | None) -> None:
        """Name the hold this turn prepared for the page, by its reference.

        Read from the caller's own stored hold — never from telemetry or the model — and only
        when it is the very hold this turn's event describes: the newest unexpired one this
        conversation holds on this cart, issued and expiring when the event says. A hold that
        was replaced, or that cannot be read, leaves the card unnamed rather than misnamed.
        """
        if result.pending_confirmation is None or not cart:
            return
        try:
            held = await outcomes.pending_confirmation(result.session_id, store.current_user(), str(cart["id"]))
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
        """Drop one shopper's conversation thread for one session id.

        ``user_id`` defaults the same way :meth:`turn` does, so the harness and the
        smoke scripts — which run as the configured demo shopper and never pass one —
        reset the thread they created. The API always passes the verified caller.

        Both halves, and the durable one unconditionally. Dropping only the in-process
        session would make "start over" mean "start over on whichever replica happened
        to receive the reset": the next turn reads the pointer that is still in the
        store, resumes the thread the shopper just asked to end, and answers with the
        history they believed they had cleared. On the replica that served the reset it
        would appear to have worked.
        """
        owner, session = _session_key(session_id, user_id)
        self._sessions.pop((owner, session), None)
        await conversation.forget(session, owner)


async def _void_order(cart_id: str, reference: str) -> str:
    """Reverse an order placed without consent: order, cart status and order history.

    Returns the reason the reversal is incomplete, or ``""`` if it finished. The caller
    reports whichever it gets, so a reversal that could not be performed is never
    described as one that was.

    Addressed by :func:`~shopping_concierge.tools.checkout.order_document_id` rather
    than found by scanning. The document id is a pure function of the cart, so the
    lookup is exact and cannot miss: the scan it replaces read the first fifty orders
    ordered by ``createdAt``, which order documents do not set, so the window was
    decided by a tie-break and a shopper outside it kept their unconsented order while
    the guardrail reported it reversed. A query that finds nothing is not evidence that
    there was nothing to find.

    Deleting the order document rather than flagging it: a shopper who never agreed has
    no order, and a record that exists with ``status: "voided"`` is one forgotten
    ``WHERE`` clause away from being counted as a sale. The guardrail event is the
    durable evidence that it happened.

    All three writes, not just the first. ``confirm_checkout`` touches the order, the
    cart and the shopper's profile history; undoing one of the three leaves a cart that
    can never be edited again, or a profile that recommends from a purchase that was
    reversed. Reversal is only honest if it is complete — so a write that could not be
    made is named in the return value rather than passed over.

    Every effect is attempted on every pass, and each one is a no-op when it is already
    done. That is what makes a retry a retry: the first version reported an outcome on
    replay without finishing the work, so a run that deleted the order and then failed
    to reactivate the cart stayed that way however many times it was retried. Nothing
    here is conditioned on "did a previous attempt get this far" — the state itself is
    read and repaired, which is also the only form that survives a process restart.

    Success is decided from the state that is *left*, not from the calls that appeared
    to work. The history removal in particular is re-read afterwards: a save that was
    lost silently would otherwise let the guardrail and the reply announce a completed
    reversal over a purchase still sitting in the shopper's history, steering their
    recommendations from a sale that was taken back.

    The order of the middle two steps is load-bearing rather than incidental. The durable
    note goes on the basket *before* the basket is reactivated, because reactivating it
    is precisely what makes it editable again, and every edit tool writes the whole cart
    document from a copy read earlier. Reactivating first leaves an interval in which an
    edit can read a basket that is editable and does not yet mention the reversal, and
    write that copy back over the note a moment later — which is silent, and leaves the
    purchase free to reappear in the next projection. See step 2.
    """
    if not cart_id:
        return "no cart id on the order event"

    problems: list[str] = []

    # 1. The order document. Absent is not an error: a previous attempt may have
    #    deleted it. It is only evidence of success once the rest of the state agrees,
    #    which is what the two steps below establish.
    #
    #    A row that holds its key for good is never deleted, whichever rail paid: a fence is
    #    no order, and stays; an order that replaced a fence stays too, because an empty key
    #    would let the create the fence stopped land after all. And only the version read is
    #    deleted, so a row that changed since — or became a fence — is never removed on an
    #    older read.
    document_id = checkout.order_document_id(cart_id)
    row = await store.read("orders", document_id)
    if fence.protects_key(row):
        if not fence.is_fence(row):
            return "the order holds a fenced key, so it is not deleted"
        row = None
    if row is not None:
        stored = str(row.get("orderReference") or "")
        if reference and stored and stored != reference:
            # The document at this cart's id belongs to a different order. Deleting it
            # would reverse something nobody asked to reverse.
            return "the stored order does not carry the reversed reference"
        paid = row.get("payment") or {}
        if paid and paid.get("simulated") is False:
            # Paid through a real provider. Deleting the order would leave an
            # authorization standing with no order to show for it, and moving money back
            # is not something this guard does on its own: the order stays, flagged.
            return "the order was paid through a real payment provider; its authorization is not reversed automatically"
        try:
            await store.delete("orders", document_id, if_match=str(row.get("_etag") or ""))
        except store.PreconditionFailed:
            return "the order changed while it was being reversed, so nothing was deleted"

    # 2. The durable note that this order was reversed, kept on the basket.
    #
    #    Step 4 removes the purchase from the history; this is what stops it coming back.
    #    The history projection preserves a line whose order document it cannot find,
    #    because an archived purchase is still a purchase — and a reversal deletes exactly
    #    such a document. Without something saying which of the two happened, any
    #    projection running concurrently with this reversal, or resuming after it, restored
    #    the line step 4 had just removed and called that success.
    #
    #    **Before the basket is reactivated, not after.** The note is a field on the cart
    #    document, and every cart-editing tool writes that document whole from a copy it
    #    read earlier — so a copy read while the note was absent puts it back to absent.
    #    What stops those tools reading such a copy is that they refuse to touch a basket
    #    sitting at ``ordered``, which is exactly what this basket is until step 3 runs.
    #    Writing the note first therefore means the basket is never simultaneously
    #    editable and silent about the reversal, and the ordering is the whole of that
    #    guarantee: with the two steps the other way round there is a window between them
    #    in which an edit can load a basket that has forgotten.
    #
    #    Unconditional and idempotent rather than folded into the branches below: the note
    #    has to be written on the pass that reverses *and* on a retry that finds the basket
    #    already reactivated, which is a branch that writes nothing at all.
    cart = await store.read("carts", cart_id)
    if cart is None:
        problems.append(f"no cart {cart_id} to reactivate")
    elif not await checkout.record_order_reversal(cart_id, reference):
        problems.append("the reversal is not recorded on the basket")

    # 3. The cart. Reactivated whenever it is still sitting at ``ordered``, whether that
    #    is because this pass just deleted the order or because an earlier pass deleted
    #    it and then failed here. Reference-checked, so a cart ordered under some other
    #    reference is left alone rather than reopened underneath the shopper.
    #
    #    Read again, because step 2 wrote this document. Reactivating from the copy above
    #    would carry the note straight back out, which is the failure step 2 was reordered
    #    to prevent — committed here by the reversal's own hand rather than anyone else's.
    #    A basket that is not there was already reported by step 2 and is not reported
    #    twice here.
    cart = await store.read("carts", cart_id)
    if cart is not None and cart.get("status") == "ordered":
        stored_cart_reference = str(cart.get("orderReference") or "")
        if reference and stored_cart_reference and stored_cart_reference != reference:
            problems.append("the cart is ordered under a different reference")
        else:
            cart["status"] = "active"
            cart.pop("orderReference", None)
            cart.pop("orderedAt", None)
            await store.upsert("carts", cart)

            # Read back rather than trust the write. A save that was lost without
            # raising would otherwise let the guardrail and the reply announce a
            # completed reversal over a basket the shopper still cannot edit, for a
            # purchase the system agrees they never made.
            confirmed = await store.read("carts", cart_id)
            if confirmed is not None and confirmed.get("status") == "ordered":
                problems.append("the basket is still held as ordered")
    elif (
        cart is not None
        and reference
        and str(cart.get("orderReference") or "") == reference
    ):
        # Active again, so the reactivation is done — but a cart still carrying this
        # reversal's reference is a half-applied write, and it reads as a basket
        # attached to an order that no longer exists. Idempotent and scoped to this
        # reference, so a cart holding somebody else's is left alone.
        cart.pop("orderReference", None)
        cart.pop("orderedAt", None)
        await store.upsert("carts", cart)

    # 4. The profile history, which is the effect most easily forgotten because nothing
    #    on screen depends on it.
    try:
        # Keyed on the cart as well as the public label, the same identity the ledger and
        # the report use. The reference alone was never enough: it is a short random
        # string, and a reversal that matched on it could reach an unrelated order of the
        # same shopper's. It is also no longer *required* — a cart holds at most one
        # order, so the cart id names the line even on the branch that never got a
        # reference back, which used to be reported as an unremovable entry.
        problem = await checkout.project_purchase_history(drop=(cart_id, reference))
        if problem:
            problems.append(f"the purchase may still be in the shopper's history ({problem})")

        # Read back rather than trust the projection's own account of itself, for the
        # same reason the cart is: success is decided from the state that is left.
        confirmed = await store.get_profile()
        if any(
            checkout.names_the_same_order(h, cart_id, reference)
            for h in (confirmed.get("history") or [])
        ):
            problems.append("the purchase is still in the shopper's history")
    except Exception as exc:  # noqa: BLE001 — reported, never swallowed
        logger.exception("could not clear history for reversed order %s", reference)
        problems.append(
            f"the purchase is still in the shopper's history "
            f"({type(exc).__name__})"
        )

    return "; ".join(problems)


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
    """A one-line, shopper-safe description of what a tool call did.

    Used by the UI's activity feed. Deliberately derived from the *result envelope*
    rather than the payload: the feed should say "6 result(s)", never leak a
    confirmation id or the contents of somebody's saved preferences.
    """
    name = str(record.get("name", ""))
    if record.get("status") == "error":
        return str(record.get("message") or record.get("error_code") or "failed")
    if name == "request_checkout":
        return "prepared an order, awaiting confirmation"
    if name == "confirm_checkout":
        return "order confirmed"
    if name == "cancel_checkout":
        return (
            "confirmation withdrawn, nothing ordered"
            if record.get("cancelled")
            else "nothing was pending"
        )
    if record.get("within_budget") is not None:
        return "within budget" if record.get("within_budget") else "over budget"
    if record.get("can_fulfil") is not None:
        return "available" if record.get("can_fulfil") else "not available"
    count = record.get("count") or record.get("products_returned")
    if count is not None:
        return f"{count} result(s)"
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
