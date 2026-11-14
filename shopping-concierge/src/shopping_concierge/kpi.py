"""Turning the event log into a funnel, a cost ledger and an ROI statement.

## Why this is a module and not a notebook

Every number this project publishes — in the docs, in the blog post, on the deck —
has to be reproducible by someone who was not here when it was produced. A notebook
with a chart in it is an assertion. A function that reads an append-only log and
returns a dict is a claim anyone can re-run and check, which is the only kind of
business metric worth printing next to an architecture diagram.

So: one input (``*-events.jsonl``), one output (:func:`report`), and a renderer that
turns that output into the Markdown the docs include verbatim.

## The honesty rules, which are load-bearing

1. **The order values are invented.** The catalogue is generated, so order value,
   average order value and everything derived from them describe a simulation. Every
   structure below carries ``simulated: True`` and every rendered table says so in its
   own header — not once at the top of the page where a reader skimming to the chart
   will miss it.
2. **The model cost is estimated.** It is token counts multiplied by a configured
   rate (``AC_COST_PER_1K_*``), not an invoice. The rate that produced a figure is
   printed beside it.
3. **Offline runs are labelled.** A turn taken by the deterministic planner has no
   model call, so its cost is genuinely zero and its latency is not comparable to a
   live turn's. Mixing the two silently would make the optimization loop look like it
   achieved a 100% cost reduction. :func:`report` therefore splits every technical
   series by mode and refuses to average across them.
4. **The ROI assumptions are someone's opinion.** Gross margin, return rate, handling
   minutes and hourly cost come from configuration, and the values used are echoed
   into the report so a reader can disagree with the inputs rather than the
   arithmetic.

## How the funnel is derived

From business events only, against the closed list in
:data:`KNOWN_BUSINESS_EVENTS`. The reasoning is in ``telemetry.business_event``: a
conversion rate that moves because a tool was renamed is a conversion rate nobody can
act on. Tool and model events feed the technical series alongside the funnel and never
the funnel itself.

A session counts for a stage if it reached it *at any point* — funnels are about how
far people got, not about ordering, and a shopper who orders, then browses more, has
still ordered.

## Why comparison is not a funnel stage

It is the capability the brief cares most about and it is still not in :data:`FUNNEL`,
because a funnel's stages have to *nest*: each one a subset of the one above, or the
step-conversion column is arithmetic on two unrelated populations. Plenty of shoppers
go straight from a search to the cart without asking anything to be compared, so a
``compared`` stage between discovery and cart would show a collapse followed by a
recovery above 100%. It is reported instead as ``comparison_rate_pct`` beside the
funnel, where it is a rate over discovering sessions and means what it says.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import feedback
from .config import settings
from .policy import VOID_GUARDRAILS
from .telemetry import EventLog, instance_id

#: The funnel, in order. ``(key, label)`` where the key names a predicate on
#: :class:`SessionRoll`. Ordered because the rendered table reads top to bottom and
#: each stage's conversion is expressed against the one above it.
FUNNEL: list[tuple[str, str]] = [
    ("sessions", "Sessions started"),
    ("discovered", "Reached discovery (products presented)"),
    ("cart_created", "Created a cart"),
    ("checkout_requested", "Requested checkout"),
    ("order_completed", "Completed an order"),
]

#: Business event names this module understands. Anything else in the log is ignored
#: rather than guessed at — a new event should have to be added here deliberately,
#: because adding it changes published numbers.
KNOWN_BUSINESS_EVENTS = frozenset({
    "turn_started", "turn_completed", "offline_intent",
    "products_presented", "comparison_presented",
    "cart_created", "cart_updated", "added_unshown_product",
    "budget_set", "budget_exceeded", "promotion_applied",
    "checkout_requested", "order_placed",
    "preference_saved", "preference_forgotten",
})

#: Business events that report a *transaction*, and the fields that name it: the public
#: reference first, then the workflow the ledger is keyed on.
#:
#: These are the only events in the log where a second copy is a factual error rather
#: than a repeated observation. ``turn_completed`` twice is two turns; a second
#: ``order_placed`` for one reference is one basket counted as two, and it reaches the
#: order count, the basket value, the conversion rate, the category mix and the final
#: funnel stage.
#:
#: A second copy is reachable, and pretending otherwise was the gap. Emitting an event
#: and writing the row it describes are two writes that no store makes together, so the
#: emitter can only choose which way to be wrong when a process stops between them —
#: lose the event, or risk sending it twice. ``checkout.confirm_checkout`` chooses to
#: send it again on recovery, because an order the report never counted is a number that
#: is wrong about money with nothing to reconcile against. That choice is only safe
#: because the duplicate is recognisable *here* — see :func:`transaction_identity` for
#: what makes two records the same transaction rather than two of them.
TRANSACTION_EVENT_KEYS: dict[str, tuple[str, str]] = {
    "order_placed": ("order_reference", "cart_id"),
}

#: The transaction event a reversal guardrail is talking about.
#:
#: ``same_turn_confirmation_voided`` and ``order_void_failed`` both carry the same two
#: identifying fields as the ``order_placed`` they reverse, which is what lets a reversal
#: be matched to a sale by identity rather than by which conversation happened to notice
#: it. Named here so that the matching is a stated contract between :mod:`planner` and
#: this module and not a coincidence of two field names.
VOIDED_TRANSACTION_EVENT = "order_placed"

#: The session id a request without one, or work outside any request, is given. Not a
#: conversation, so not a session in any figure here: see :func:`sessionise`.
ANON_SESSION_PREFIX = "anon-"


# --------------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------------

def load_events(
    path: str | Path | None = None,
    *,
    since: datetime | None = None,
    solution: str | None = None,
) -> list[dict[str, Any]]:
    """Read the JSONL sink, oldest first.

    ``path`` defaults to the log this process would write to, so a report taken
    straight after a run needs no arguments. ``solution`` filters a log that somehow
    contains two — it never should, the filename is per-solution, but a report that
    silently blended Shopping and Travel would be worse than one that costs a
    comparison.
    """
    log = EventLog(Path(path) if path else None)
    events = log.read()
    want = solution or settings().solution
    out = [e for e in events if e.get("solution", want) == want]
    if since is not None:
        cutoff = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        out = [e for e in out if _ts(e) and _ts(e) >= cutoff]  # type: ignore[operator]
    return out


def _ts(event: dict[str, Any]) -> datetime | None:
    raw = event.get("ts")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------------
# Per-session roll-up
# --------------------------------------------------------------------------------

@dataclass
class SessionRoll:
    """Everything one conversation did, reduced to the facts the funnel needs."""

    session_id: str
    user_id: str = ""
    started: datetime | None = None
    ended: datetime | None = None
    prompt_variant: str = ""
    modes: set[str] = field(default_factory=set)

    turns: int = 0
    failed_turns: int = 0
    turn_latencies_ms: list[float] = field(default_factory=list)

    products_presented: int = 0
    comparisons: int = 0
    #: Cart ids this session touched. A set, not a counter: ``cart_created`` fires once
    #: per cart and ``cart_updated`` once per change, and a session that adds four
    #: products has created one cart, not five.
    carts: set[str] = field(default_factory=set)
    cart_adds: int = 0
    unshown_adds: int = 0
    checkout_requests: int = 0
    orders: list[dict[str, Any]] = field(default_factory=list)
    budget_exceeded: int = 0
    promotions_applied: int = 0
    promotion_savings_usd: float = 0.0

    tool_calls: int = 0
    tool_failures: int = 0
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    guardrails: Counter = field(default_factory=Counter)

    # -- funnel predicates -------------------------------------------------------

    @property
    def discovered(self) -> bool:
        return self.products_presented > 0

    @property
    def compared(self) -> bool:
        return self.comparisons > 0

    @property
    def cart_created(self) -> bool:
        return bool(self.carts)

    @property
    def checkout_requested(self) -> bool:
        return self.checkout_requests > 0

    @property
    def order_completed(self) -> bool:
        return bool(self.orders)

    @property
    def order_value_usd(self) -> float:
        return sum(float(o.get("order_total_usd") or 0.0) for o in self.orders)

    @property
    def abandoned(self) -> bool:
        """Built a cart and left without ordering it.

        Deliberately not "any session without an order": a session that asked what a
        product costs and got an answer was not abandoned, it was satisfied. Counting
        it as abandonment inflates the number with successful short conversations and
        points the optimization work at the wrong problem — and cart abandonment is the
        one retail metric everybody already has an instinct about, so getting its
        denominator wrong is the fastest way to lose a room.
        """
        return self.cart_created and not self.order_completed

    @property
    def mode(self) -> str:
        """``live``, ``offline``, or ``mixed`` if a session spanned a restart."""
        if len(self.modes) == 1:
            return next(iter(self.modes))
        return "mixed" if self.modes else "unknown"

    @property
    def duration_s(self) -> float:
        if not (self.started and self.ended):
            return 0.0
        return max(0.0, (self.ended - self.started).total_seconds())

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def sessionise(events: Iterable[dict[str, Any]]) -> dict[str, SessionRoll]:
    """Fold the flat event stream into one :class:`SessionRoll` per conversation.

    Events with no session id are dropped rather than bucketed under ``""``. They come
    from direct tool calls in tests and from Playground requests that carry no session
    header; counting them as one enormous shared session would corrupt every
    per-session rate in the report.

    So are events in an ``anon-`` pseudo-session, which is what those requests and any
    work outside a request are given (``telemetry.bind_session``, ``current_context``),
    labelled so that no report mistakes it for a conversation. Counting them made every
    replica start a session of its own, in mode "unknown", in the hosted drawer.
    """
    rolls: dict[str, SessionRoll] = {}
    #: Identities of orders the consent guardrail reversed. Collected here and applied
    #: after the loop rather than inside it, so the result does not depend on the
    #: reversal arriving after the order it reverses. It does today — the void runs in
    #: the response stage, the order in the tool before it — but a rollup whose
    #: correctness rests on the order of two lines in another module is one refactor
    #: away from quietly counting reversed sales again.
    #:
    #: Across all sessions, for the same reason :data:`counted` is, and this one was the
    #: defect: a set scoped to the session that saw the reversal cannot reach the session
    #: that recorded the sale. An order placed in one conversation, replayed by a
    #: recovery in a later one and reversed there, had its replay deduplicated away and
    #: its reversal applied to a roll holding nothing — leaving the original sale in the
    #: revenue with a guardrail beside it saying it had been reversed. Both halves of the
    #: pair now use the same identity, so the scope they meet in is the same too.
    voided: set[str] = set()
    #: :func:`transaction_identity` for every transaction event already folded, across
    #: all sessions rather than within one.
    counted: set[str] = set()

    for event in events:
        session_id = str(event.get("session_id") or "")
        if not session_id or session_id.startswith(ANON_SESSION_PREFIX):
            continue
        roll = rolls.get(session_id)
        if roll is None:
            roll = rolls[session_id] = SessionRoll(session_id=session_id)

        roll.user_id = roll.user_id or str(event.get("user_id") or "")
        roll.prompt_variant = roll.prompt_variant or str(event.get("prompt_variant") or "")
        when = _ts(event)
        if when:
            roll.started = when if roll.started is None else min(roll.started, when)
            roll.ended = when if roll.ended is None else max(roll.ended, when)

        kind = event.get("kind")
        name = event.get("name")

        if kind == "business":
            if _first_copy(str(name), event, counted):
                _fold_business(roll, str(name), event)
        elif kind == "tool":
            roll.tool_calls += 1
            if event.get("status") != "ok":
                roll.tool_failures += 1
        elif kind == "model":
            roll.model_calls += 1
            roll.prompt_tokens += int(event.get("prompt_tokens") or 0)
            roll.completion_tokens += int(event.get("completion_tokens") or 0)
            roll.cost_usd += float(event.get("cost_usd_estimated") or 0.0)
        elif kind == "guardrail":
            roll.guardrails[str(name)] += 1
            # Both the successful reversal and the failed one. A reversal that did
            # not complete leaves a transaction nobody agreed to; counting it as
            # revenue because the *repair* failed is the one reading of the evidence
            # that is wrong under every interpretation.
            if name in VOID_GUARDRAILS:
                identity = transaction_identity(VOIDED_TRANSACTION_EVENT, event)
                if identity is not None:
                    voided.add(identity)

    # A reversed order is not a sale. Applied here, once, because ``orders`` is the base
    # of the order count, the revenue, the average order value, the cost per order, the
    # category mix and the final funnel stage — filtering the list is the only change
    # that reaches all six. The guardrail *count* is deliberately left standing: the
    # reversal happened, and the report should say so.
    #
    # Every roll is swept, not just the one the reversal was seen in, because the sale
    # and its reversal can be in different conversations. Nothing else is disturbed by
    # that: the filter matches on identity, so an unrelated order belonging to another
    # shopper or another cart is not in ``voided`` and is not touched.
    if voided:
        for roll in rolls.values():
            roll.orders = [
                order for order in roll.orders
                if transaction_identity(VOIDED_TRANSACTION_EVENT, order) not in voided
            ]

    return rolls


def transaction_identity(name: str, event: Mapping[str, Any]) -> str | None:
    """What two records have to agree on to be the *same* purchase.

    Returns ``None`` when the event names no transaction at all — either because its
    name is not in :data:`TRANSACTION_EVENT_KEYS`, or because neither identifying field
    is present on it.

    ## Three fields, and why none of them can be dropped

    **The owner.** The identity is the store's, not the report's. ``store.read`` takes a
    container, a document id and a *user id*, and the user id is the partition key: the
    orders container holds ``(order_document_id(cart_id), owner)``. A key without the
    owner merges two shoppers who happen to hold the same public reference, which is
    excluded by nothing in the ledger and which would silently erase a sale.

    **The cart id.** ``order_document_id`` is derived from it, so the owner and the cart
    id between them reproduce the ledger's key from an event. It is what separates two
    purchases belonging to the same shopper.

    **The reference.** This is the one that took a second attempt to get right, and the
    reason is that *the ledger slot is reusable*. ``planner._void_order`` deletes the
    order document and returns the cart to ``active``; the shopper may then decide
    again, agree again, and commit a genuinely new order on the same cart. The owner and
    the cart id are identical across that pair, so a key built from those two alone calls
    the second sale a replay of the first — and the first's reversal then removes the
    only surviving copy, leaving a real, paid, consented order counted **zero** times.
    The reference is minted per commit, so including it names the transaction *instance*
    rather than the slot it occupies.

    ## What "missing" means here

    Both fields are used when both are present, and an absent one contributes an empty
    string rather than removing the record:

    * An ``order_placed`` that carried no cart id, and the ``order_void_failed``
      ``planner`` emits for it carrying only the reference, both reduce to
      ``(owner, "", reference)`` — so a reversal still matches its sale on the one path
      where the cart id genuinely does not exist.
    * Recovery re-emits a completion by reading the ledger, so its copy carries the same
      cart id *and* the same reference as the original and folds onto it.

    Going the other way — dropping a record because a field was missing — would turn a
    telemetry defect into a quietly lower revenue figure, which is the single worst way
    for a reporting bug to present.
    """
    fields = TRANSACTION_EVENT_KEYS.get(name)
    if fields is None:
        return None
    reference_field, workflow_field = fields
    workflow = str(event.get(workflow_field) or "")
    reference = str(event.get(reference_field) or "")
    if not (workflow or reference):
        return None
    owner = str(event.get("user_id") or "")
    # ``\x1f`` — unit separator. A plain colon would let an owner id ending in one and a
    # workflow id starting with one produce the same token as a different pair, and with
    # three variable-length fields there are now two seams where that could happen.
    return "\x1f".join((name, owner, workflow, reference))


def _first_copy(name: str, event: dict[str, Any], seen: set[str]) -> bool:
    """Is this the first time this *transaction* has been folded?

    Everything that is not a transaction event returns ``True`` unconditionally, and so
    does a transaction event that :func:`transaction_identity` cannot name.

    Dedupe is deliberately across sessions and not within one: a replay that arrives
    after a restart carries a new session id, and cross-session is the case that matters
    because basket value is summed over rolls. First copy wins, and since the stream is
    chronological that is the session that actually ordered, which keeps the funnel
    attributing the conversion where it happened rather than to whoever retried.
    """
    identity = transaction_identity(name, event)
    if identity is None:
        return True
    if identity in seen:
        return False
    seen.add(identity)
    return True


def _fold_business(roll: SessionRoll, name: str, event: dict[str, Any]) -> None:
    if name not in KNOWN_BUSINESS_EVENTS:
        return

    if name == "turn_completed":
        roll.turns += 1
        if event.get("failed"):
            roll.failed_turns += 1
        duration = event.get("duration_ms")
        if isinstance(duration, (int, float)):
            roll.turn_latencies_ms.append(float(duration))
        mode = event.get("mode")
        if isinstance(mode, str) and mode:
            roll.modes.add(mode)

    elif name == "products_presented":
        roll.products_presented += int(event.get("count") or 0)

    elif name == "comparison_presented":
        roll.comparisons += 1

    elif name == "cart_created":
        # Registered even though ``cart_updated`` below would also register it, so that
        # a cart created and never populated still counts as created. Without this the
        # "created" stage would silently mean "created and populated" and the drop-off
        # between the two would vanish — which is the drop-off most worth seeing.
        roll.carts.add(str(event.get("cart_id") or ""))

    elif name == "cart_updated":
        roll.carts.add(str(event.get("cart_id") or ""))
        if event.get("action") == "add":
            roll.cart_adds += 1

    elif name == "added_unshown_product":
        roll.unshown_adds += 1

    elif name == "budget_exceeded":
        roll.budget_exceeded += 1

    elif name == "promotion_applied":
        roll.promotions_applied += 1
        roll.promotion_savings_usd += float(event.get("saved_usd") or 0.0)

    elif name == "checkout_requested":
        roll.checkout_requests += 1

    elif name == "order_placed":
        roll.orders.append(event)


# --------------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------------

def _pct(numerator: float, denominator: float) -> float | None:
    """A percentage, or ``None`` when nothing was in the base.

    Returning ``0.0`` for an empty denominator is the tempting shortcut and it is
    wrong in a way that flatters the report. "Cart abandonment 0.0% of sessions that
    created a cart" reads as *no cart was abandoned* when in truth no cart existed;
    "checkout completion 0.0%" reads as *every checkout failed* when none was
    requested. Both turn an absence of data into a result, and the good-looking one
    is the one nobody questions.

    ``None`` renders as an em dash everywhere downstream, which is the honest claim:
    the question has no answer yet.
    """
    if not denominator:
        return None
    return round(100.0 * numerator / denominator, 1)


def _percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile. No interpolation, on purpose.

    Interpolating produces a latency nobody experienced, which is fine for a chart and
    misleading in a table headed "p95". Nearest-rank always returns an observation, so
    every figure here is something that actually happened.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return round(ordered[min(rank, len(ordered)) - 1], 1)


def _series(values: Sequence[float]) -> dict[str, float]:
    if not values:
        return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
    return {
        "count": len(values),
        "mean": round(statistics.fmean(values), 1),
        "p50": _percentile(values, 50),
        "p95": _percentile(values, 95),
        "p99": _percentile(values, 99),
        "max": round(max(values), 1),
    }


def funnel(rolls: Iterable[SessionRoll]) -> list[dict[str, Any]]:
    """The stage table: absolute counts, share of all sessions, step conversion.

    The stages are *not* nested, and a funnel drawn as though they were will eventually
    print a step conversion above 100%. A shopper who knows what they want types "add
    sku-HEAU01 to my cart" and creates a cart having been shown nothing — the session
    reaches ``cart_created`` without ever reaching ``discovered``. Two sessions that
    searched and one that went straight to the SKU gives three carts from two discoveries
    and a step conversion of 150%, which is not a surprising number, it is a broken one:
    step conversion means "of the sessions that got here, how many went on", and that
    sentence is false as soon as somebody arrives from somewhere else.

    So a stage that gained sessions reports ``bypassed`` and no rate. Clamping to 100%
    would have been shorter and would have hidden the one population worth knowing about
    — the same sessions ``business_kpis`` counts under ``unshown_product_adds``.
    """
    rolls = list(rolls)
    total = len(rolls)
    counts = {
        "sessions": total,
        "discovered": sum(1 for r in rolls if r.discovered),
        "cart_created": sum(1 for r in rolls if r.cart_created),
        "checkout_requested": sum(1 for r in rolls if r.checkout_requested),
        "order_completed": sum(1 for r in rolls if r.order_completed),
    }

    stages: list[dict[str, Any]] = []
    previous = total
    for key, label in FUNNEL:
        count = counts[key]
        bypassed = max(0, count - previous)
        stages.append({
            "key": key,
            "label": label,
            "sessions": count,
            "share_of_all_pct": _pct(count, total),
            "step_conversion_pct": None if bypassed else _pct(count, previous),
            "dropped": max(0, previous - count),
            #: Sessions that reached this stage without reaching the one above it.
            #: Non-zero means the funnel is not a nesting and the rate above is absent
            #: on purpose.
            "bypassed": bypassed,
        })
        previous = count
    return stages


def business_kpis(rolls: Sequence[SessionRoll]) -> dict[str, Any]:
    """The KPI set the brief names for Shopping, plus what each one divides by.

    Denominators are in the output rather than only in this docstring. A conversion
    rate without its base is a number two people will read two different ways, and the
    pair of them will be in a meeting about it.
    """
    total = len(rolls)
    discovered = [r for r in rolls if r.discovered]
    compared = [r for r in rolls if r.compared]
    carted = [r for r in rolls if r.cart_created]
    requested = [r for r in rolls if r.checkout_requested]
    ordered_sessions = [r for r in rolls if r.order_completed]
    abandoned = [r for r in rolls if r.abandoned]

    # Two different units live in this function and they must not be confused.
    #
    # The *funnel* counts sessions: "did this conversation reach an order" is a question
    # about the conversation, and every rate above divides sessions by sessions with the
    # denominator named in the output.
    #
    # The *value* metrics count transactions. A session is free to order, start a second
    # cart and order that too — the double-spend guard is per cart, not per session — and
    # when it does, "average order value" must be the mean of the two orders and not
    # their sum reported as one. Deriving values from a session total is how a window
    # whose only orders were $180 each reports a $361 AOV.
    orders = [o for r in ordered_sessions for o in r.orders]
    values = [float(o.get("order_total_usd") or 0.0) for o in orders]
    items = [float(o.get("item_count") or 0) for o in orders]
    total_cost = sum(r.cost_usd for r in rolls)

    return {
        "simulated": True,
        "note": (
            "Order values come from a generated catalogue; model cost is estimated "
            "from token counts at the configured rate. Neither is an invoice."
        ),
        "sessions": total,
        "discovery_success_rate_pct": _pct(len(discovered), total),
        "discovery_success_denominator": "all sessions",
        "comparison_rate_pct": _pct(len(compared), len(discovered)),
        "comparison_denominator": "sessions that reached discovery",
        "cart_creation_rate_pct": _pct(len(carted), total),
        "cart_creation_denominator": "all sessions",
        "checkout_completion_rate_pct": _pct(len(ordered_sessions), len(requested)),
        "checkout_completion_denominator": "sessions that requested checkout",
        "conversion_rate_pct": _pct(len(ordered_sessions), total),
        "conversion_denominator": "all sessions",
        "abandoned_carts": len(abandoned),
        "abandonment_rate_pct": _pct(len(abandoned), len(carted)),
        "abandonment_denominator": "sessions that created a cart",
        # The raw denominators, so :func:`compare` can tell a rate that improved from a
        # rate whose base moved underneath it.
        "discovering_sessions": len(discovered),
        "carts_created": len(carted),
        "checkout_requests": len(requested),
        "orders": len(orders),
        #: Sessions that ordered at least once — the numerator behind the funnel rates
        #: above, kept separately because it is a different quantity from ``orders`` and
        #: the two are equal only until somebody orders twice in one conversation.
        "ordering_sessions": len(ordered_sessions),
        "total_order_value_usd": round(sum(values), 2),
        "average_order_value_usd": round(statistics.fmean(values), 2) if values else 0.0,
        "median_order_value_usd": round(statistics.median(values), 2) if values else 0.0,
        "average_items_per_order": round(statistics.fmean(items), 2) if items else 0.0,
        "cart_adds": sum(r.cart_adds for r in rolls),
        "cost_per_session_usd": round(total_cost / total, 4) if total else 0.0,
        "cost_per_cart_usd": round(total_cost / len(carted), 4) if carted else 0.0,
        "cost_per_order_usd": round(total_cost / len(orders), 4) if orders else 0.0,
        "total_estimated_model_cost_usd": round(total_cost, 4),
        "budget_overruns_flagged": sum(r.budget_exceeded for r in rolls),
        "promotions_applied": sum(r.promotions_applied for r in rolls),
        "promotion_savings_usd": round(sum(r.promotion_savings_usd for r in rolls), 2),
        #: Products added that the shopper was never shown. Should be zero, and is a KPI
        #: rather than only a log line because a non-zero value means the resolution path
        #: put something in a cart on the model's word alone.
        "unshown_product_adds": sum(r.unshown_adds for r in rolls),
        "top_categories": _top_categories(orders),
    }


def _top_categories(orders: Sequence[dict[str, Any]], limit: int = 6) -> list[dict[str, Any]]:
    """Category mix across placed orders, by merchandise value.

    Reads ``by_category`` off the ``order_placed`` event — see ``checkout._by_category``
    for why the value there is merchandise only and does not reconcile to the order
    total. ``orders`` here counts orders *containing* the category, not lines, which is
    the number a merchandiser reads this table for.
    """
    counter: Counter = Counter()
    units: Counter = Counter()
    value: dict[str, float] = defaultdict(float)
    for order in orders:
        for row in order.get("by_category") or []:
            if not isinstance(row, dict):
                continue
            category = str(row.get("category") or "uncategorised")
            counter[category] += 1
            units[category] += int(row.get("quantity") or 0)
            value[category] += float(row.get("value_usd") or 0.0)
    return [
        {
            "category": category,
            "orders": n,
            "units": units[category],
            "merchandise_value_usd": round(value[category], 2),
        }
        for category, n in counter.most_common(limit)
    ]


def technical(events: Sequence[dict[str, Any]], rolls: Sequence[SessionRoll]) -> dict[str, Any]:
    """Latency, tokens, tool reliability and guardrail activity.

    Split by mode, because an offline turn has no model call: averaging a 40 ms scripted
    turn with a 6 s live one produces a p50 that describes neither, and a cost saving
    that is really just a change of execution mode.
    """
    by_mode: dict[str, list[float]] = defaultdict(list)
    for roll in rolls:
        by_mode[roll.mode].extend(roll.turn_latencies_ms)

    tool_events = [e for e in events if e.get("kind") == "tool"]
    model_events = [e for e in events if e.get("kind") == "model"]
    guardrails: Counter = Counter()
    guardrail_actions: Counter = Counter()
    for event in events:
        if event.get("kind") == "guardrail":
            guardrails[str(event.get("name"))] += 1
            guardrail_actions[str(event.get("action") or "unspecified")] += 1

    per_tool: dict[str, dict[str, Any]] = {}
    for name, calls in _group(tool_events, "name").items():
        durations = [float(c.get("duration_ms") or 0.0) for c in calls]
        failures = [c for c in calls if c.get("status") != "ok"]
        per_tool[name] = {
            "capability": str(calls[0].get("capability") or ""),
            "calls": len(calls),
            "success_rate_pct": _pct(len(calls) - len(failures), len(calls)),
            "p50_ms": _percentile(durations, 50),
            "p95_ms": _percentile(durations, 95),
            "errors": dict(Counter(
                str(c.get("error_code") or "unknown") for c in failures
            )),
        }

    turns = sum(r.turns for r in rolls)
    total_tokens = sum(r.total_tokens for r in rolls)

    return {
        "turns": turns,
        "failed_turns": sum(r.failed_turns for r in rolls),
        "turn_success_rate_pct": _pct(turns - sum(r.failed_turns for r in rolls), turns),
        "turns_per_session": round(turns / len(rolls), 2) if rolls else 0.0,
        "latency_ms_by_mode": {mode: _series(values) for mode, values in sorted(by_mode.items())},
        "tool_calls": len(tool_events),
        "tool_success_rate_pct": _pct(
            sum(1 for e in tool_events if e.get("status") == "ok"), len(tool_events),
        ),
        "tool_calls_per_turn": round(len(tool_events) / turns, 2) if turns else 0.0,
        "injected_faults": sum(1 for e in tool_events if e.get("injected_fault")),
        "per_tool": dict(sorted(per_tool.items())),
        "model_calls": len(model_events),
        "model_calls_per_turn": round(len(model_events) / turns, 2) if turns else 0.0,
        "prompt_tokens": sum(r.prompt_tokens for r in rolls),
        "completion_tokens": sum(r.completion_tokens for r in rolls),
        "total_tokens": total_tokens,
        "tokens_per_turn": round(total_tokens / turns, 1) if turns else 0.0,
        "model_retries": sum(int(e.get("retries") or 0) for e in model_events),
        "guardrail_events": sum(guardrails.values()),
        "guardrails_by_name": dict(guardrails.most_common()),
        "guardrails_by_action": dict(guardrail_actions.most_common()),
    }


def _group(events: Sequence[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        out[str(event.get(key) or "")].append(event)
    return out


def roi(kpis: dict[str, Any], cfg: Any | None = None) -> dict[str, Any]:
    """A simulated ROI hypothesis, with its assumptions printed beside it.

    Two benefit lines, each a hypothesis for a pilot to test rather than a result:

    * **Gross margin** on orders that were actually placed, net of the share that comes
      back. Returns are why a shopping funnel's headline conversion overstates realised
      revenue, and a ledger that omitted them would flatter itself by exactly
      ``AC_KPI_RETURN_RATE_PCT`` — the first number a retailer in the room would ask
      about.
    * **Handling time avoided** on conversations that assembled a cart without a human.
      Cost the funnel removed, and it accrues on every cart-building session including
      the ones that did not convert, because the contact-centre agent would have spent
      the time either way. Cart-building is the bar rather than ordering, and rather
      than merely discovering, because that is the point at which a shopper would
      realistically have been talking to a person: browsing is self-service everywhere,
      and assembling a basket with constraints is not.

    Against one cost line: estimated model spend. Infrastructure, operations, integration
    and payment costs are not modelled: this PoC has no measurement of them, so they are
    excluded rather than assumed small, and the result is model-only economics — not a
    net ROI.
    """
    cfg = cfg or settings()
    margin = float(cfg.kpi_margin_pct) / 100.0
    return_rate = float(cfg.kpi_return_rate_pct) / 100.0
    minutes = float(cfg.kpi_human_minutes_per_order)
    hourly = float(cfg.kpi_human_hourly_usd)

    gross_value = float(kpis["total_order_value_usd"])
    returned_value = gross_value * return_rate
    net_value = gross_value - returned_value
    gross_margin = net_value * margin

    assisted = int(kpis["carts_created"])
    labour_avoided = assisted * (minutes / 60.0) * hourly
    agent_cost = float(kpis["total_estimated_model_cost_usd"])
    benefit = gross_margin + labour_avoided
    net = benefit - agent_cost

    return {
        "simulated": True,
        "note": (
            "Illustrative hypothesis, not a result. Order value comes from a generated "
            "catalogue and the assumptions below are configuration, not measurements. "
            "Only estimated model spend is deducted: infrastructure, operations, "
            "integration and payment costs are excluded, so this is not a net ROI. The "
            "arithmetic is reproducible; the inputs are a position, and AC_KPI_* changes them."
        ),
        "assumptions": {
            "margin_pct": cfg.kpi_margin_pct,
            "return_rate_pct": cfg.kpi_return_rate_pct,
            "human_minutes_per_order": minutes,
            "human_hourly_usd": hourly,
            "cost_per_1k_input_usd": cfg.cost_per_1k_input,
            "cost_per_1k_output_usd": cfg.cost_per_1k_output,
            "infrastructure_cost": "not modelled — no measurement in this PoC; excluded, not zero",
        },
        "orders": kpis["orders"],
        "assisted_conversations": assisted,
        "gross_order_value_usd": round(gross_value, 2),
        "returns_deducted_usd": round(returned_value, 2),
        "net_order_value_usd": round(net_value, 2),
        "gross_margin_usd": round(gross_margin, 2),
        "handling_time_avoided_hours": round(assisted * minutes / 60.0, 2),
        "handling_cost_avoided_usd": round(labour_avoided, 2),
        "total_benefit_usd": round(benefit, 2),
        "agent_cost_usd": round(agent_cost, 4),
        "net_benefit_usd": round(net, 2),
        "return_multiple": round(benefit / agent_cost, 1) if agent_cost > 0 else None,
        "return_multiple_note": (
            None if agent_cost > 0 else
            "No model spend in this window — the run was offline, so a ratio would "
            "divide by zero and a large multiple would be an artefact of the mode."
        ),
    }


def report(
    path: str | Path | None = None,
    *,
    since: datetime | None = None,
    events: Sequence[dict[str, Any]] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The whole thing: provenance, funnel, KPIs, technical series, ROI.

    ``events`` is accepted so the evaluation harness can report on a run it already
    holds in memory without a round-trip through the filesystem, and so the tests can
    feed synthetic streams without writing files.

    ``provenance`` adds to the provenance block. The API passes where shared events came
    from (:func:`eventstore.provenance`), which ``source: in-memory`` alone would misstate.
    """
    cfg = settings()
    in_memory = events is not None
    events = list(events) if in_memory else load_events(path, since=since)
    rolls = sessionise(events)
    ordered = sorted(
        rolls.values(),
        key=lambda r: r.started or datetime.min.replace(tzinfo=timezone.utc),
    )

    kpis = business_kpis(ordered)
    variants = sorted({r.prompt_variant for r in ordered if r.prompt_variant})
    modes = sorted({r.mode for r in ordered})

    window = [t for t in (_ts(e) for e in events) if t]
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "solution": cfg.solution,
        "solution_title": cfg.solution_title,
        "agent": cfg.agent_name,
        "simulated": True,
        "provenance": {
            "events": len(events),
            "sessions": len(ordered),
            "source": "in-memory" if in_memory else str(EventLog(Path(path) if path else None).path),
            # Which process counted. ``source`` looks like it answers this and does not:
            # every replica reports the same path, because the path is the same *inside
            # each container* and the containers do not share it. Two replicas of one
            # release therefore published different totals under identical provenance,
            # which is how a disagreement between siblings reads as one instance changing
            # its mind. Measured on the deployed release, one caller, eight reads of an
            # unchanged window: five said five sessions had started and three said one.
            "instance": instance_id(),
            "window_start": min(window).isoformat(timespec="seconds") if window else None,
            "window_end": max(window).isoformat(timespec="seconds") if window else None,
            "prompt_variants": variants,
            "execution_modes": modes,
            "mixed_modes": len(modes) > 1,
            "model": cfg.model,
            "application_version": cfg.application_version,
        },
        "funnel": funnel(ordered),
        "business_kpis": kpis,
        "technical": technical(events, ordered),
        # The only section of this report the system did not write about itself. It sits
        # beside the funnel rather than inside it because satisfaction is not a stage a
        # session reaches — a shopper who completes an order and dislikes the experience
        # converts and is unhappy, and a funnel cannot hold both facts about one person.
        "human_feedback": feedback.summary(events),
        "roi": roi(kpis, cfg),
        "by_prompt_variant": {
            variant: {
                "sessions": len(group),
                "business_kpis": business_kpis(group),
                "technical": technical(
                    [e for e in events if e.get("prompt_variant") == variant], group,
                ),
            }
            for variant in variants
            for group in [[r for r in ordered if r.prompt_variant == variant]]
        } if len(variants) > 1 else {},
    }
    if provenance:
        result["provenance"].update(provenance)
    return result


# --------------------------------------------------------------------------------
# Comparison — the optimization loop's arithmetic
# --------------------------------------------------------------------------------

#: Metrics the optimization loop moves, as
#: ``(path, label, higher_is_better, unit, denominator_path)``.
#:
#: The denominator is not decoration. Injecting an availability-check failure into this
#: project's own fixture made *cart abandonment* improve, because fewer sessions reached
#: a cart at all and the metric's base shrank faster than its numerator. A before/after
#: table that reported that as a win — and a naive one would — would have recommended
#: breaking the stock check. So every rate declares what it divides by, and
#: :func:`compare` refuses to call a direction when that base moved.
COMPARED: list[tuple[str, str, bool, str, str]] = [
    ("business_kpis.discovery_success_rate_pct", "Discovery success", True, "%",
     "provenance.sessions"),
    ("business_kpis.cart_creation_rate_pct", "Cart creation", True, "%",
     "provenance.sessions"),
    ("business_kpis.checkout_completion_rate_pct", "Checkout completion", True, "%",
     "business_kpis.checkout_requests"),
    ("business_kpis.conversion_rate_pct", "Conversion", True, "%",
     "provenance.sessions"),
    ("business_kpis.abandonment_rate_pct", "Cart abandonment", False, "%",
     "business_kpis.carts_created"),
    ("business_kpis.average_order_value_usd", "Average order value", True, "USD",
     "business_kpis.orders"),
    ("business_kpis.cost_per_cart_usd", "Cost per cart", False, "USD",
     "business_kpis.carts_created"),
    ("business_kpis.cost_per_order_usd", "Cost per completed order", False, "USD",
     "business_kpis.orders"),
    # Satisfaction, first among the technical rows and last in the list of things a
    # prompt change is allowed to break. Its denominator is the *number of annotations*,
    # not the number of turns, which is the whole reason it needs one: a change that
    # makes people stop bothering to rate the agent shrinks the base and can move this
    # rate in either direction without anyone's opinion having changed.
    ("human_feedback.by_metric.task_completion.pass_rate_pct",
     "Shopper-rated task completion", True, "%",
     "human_feedback.by_metric.task_completion.responses"),
    ("human_feedback.response_rate_pct", "Feedback response rate", True, "%",
     "human_feedback.turns"),
    ("technical.turn_success_rate_pct", "Turn success", True, "%", "technical.turns"),
    ("technical.tool_success_rate_pct", "Tool success", True, "%", "technical.tool_calls"),
    ("technical.tool_calls_per_turn", "Tool calls per turn", False, "", "technical.turns"),
    ("technical.tokens_per_turn", "Tokens per turn", False, "", "technical.turns"),
]

#: How far a denominator may move before the metric above it stops being comparable, as
#: a fraction. Ten percent is a judgement call and a deliberately low bar: the cost of a
#: false "not comparable" is a sentence asking someone to look, and the cost of a false
#: "improved" is a decision.
DENOMINATOR_TOLERANCE = 0.10


def _dig(data: dict[str, Any], path: str) -> Any:
    node: Any = data
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Before/after across :data:`COMPARED`, with the direction of good declared.

    ``improved`` is computed from ``higher_is_better`` rather than from the sign of the
    delta. Half of these metrics improve by going down, and a report that renders every
    increase green is a report that will one day celebrate a rise in abandonment.
    """
    rows: list[dict[str, Any]] = []
    for path, label, higher_is_better, unit, denom_path in COMPARED:
        before = _dig(baseline, path)
        after = _dig(candidate, path)
        if not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
            continue
        delta = after - before

        denom_before = _dig(baseline, denom_path)
        denom_after = _dig(candidate, denom_path)
        shifted = False
        if isinstance(denom_before, (int, float)) and isinstance(denom_after, (int, float)):
            shifted = bool(denom_before) and (
                abs(denom_after - denom_before) / abs(denom_before) > DENOMINATOR_TOLERANCE
            )

        if not delta:
            improved: bool | None = None
        elif shifted:
            improved = None
        else:
            improved = (delta > 0) == higher_is_better

        rows.append({
            "metric": label,
            "path": path,
            "unit": unit,
            "before": round(float(before), 4),
            "after": round(float(after), 4),
            "delta": round(float(delta), 4),
            "delta_pct": _pct(delta, abs(before)) if before else None,
            "higher_is_better": higher_is_better,
            "improved": improved,
            "denominator": denom_path.rsplit(".", 1)[-1],
            "denominator_before": denom_before,
            "denominator_after": denom_after,
            "denominator_shifted": shifted,
        })

    judged = [r for r in rows if r["improved"] is not None]
    not_comparable = [r for r in rows if r["denominator_shifted"] and r["delta"]]
    return {
        "baseline": _dig(baseline, "provenance.prompt_variants") or [],
        "candidate": _dig(candidate, "provenance.prompt_variants") or [],
        "baseline_sessions": _dig(baseline, "provenance.sessions"),
        "candidate_sessions": _dig(candidate, "provenance.sessions"),
        "baseline_mode": _dig(baseline, "provenance.execution_modes") or [],
        "candidate_mode": _dig(candidate, "provenance.execution_modes") or [],
        "rows": rows,
        "improved": sum(1 for r in judged if r["improved"]),
        "regressed": sum(1 for r in judged if not r["improved"]),
        "unchanged": sum(1 for r in rows if not r["delta"]),
        "not_comparable": len(not_comparable),
        "same_mode": (
            _dig(baseline, "provenance.execution_modes")
            == _dig(candidate, "provenance.execution_modes")
        ),
        "caveat": (
            "Both sides must be the same execution mode and the same dataset for this "
            "table to mean anything. Rows marked *not comparable* are ones whose "
            f"denominator moved by more than {DENOMINATOR_TOLERANCE:.0%} — the rate "
            "may have changed only because its base did."
        ),
    }


# --------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------

def _money(value: Any) -> str:
    return f"${float(value):,.2f}" if isinstance(value, (int, float)) else "—"


def _pct_str(value: Any) -> str:
    """Render a rate, or an em dash where :func:`_pct` found no base to divide by.

    Deliberately not ``f"{value}%"`` at the call sites: a ``None`` formatted inline
    produces the string ``None%``, which is how a missing denominator escapes into a
    report that is otherwise careful about them.
    """
    return f"{value}%" if isinstance(value, (int, float)) else "—"


def _rate(value: Any) -> str:
    """Money that is meaningfully smaller than a cent.

    Token rates and per-session costs live in the third and fourth decimal place, and
    two-decimal formatting renders all of them as ``$0.00`` — which reads as free and
    makes the entire cost half of the ROI statement look like it was not measured.
    """
    if not isinstance(value, (int, float)):
        return "—"
    value = float(value)
    if value == 0:
        return "$0.00"
    if abs(value) >= 1:
        return f"${value:,.2f}"
    return f"${value:.5f}".rstrip("0")


def _human_feedback_section(human: dict[str, Any]) -> list[str]:
    """The satisfaction section, or an honest sentence saying there is none.

    Split out because it is the one section that must refuse to render a number when
    the number would mislead. Everything else here summarises what the system did and
    is always true at whatever sample size; this summarises what people thought, and
    four opinions rendered as a percentage is worse than no percentage.
    """
    if not human:
        return []

    responses = int(human.get("responses") or 0)
    if not responses:
        return [
            "## Human feedback",
            "",
            "> No turn in this window was rated by a person. The quality numbers above "
            "are the system's account of itself; nothing here is corroborated.",
            "",
        ]

    lines = [
        "## Human feedback",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Annotations | {responses:,} |",
        f"| Turns rated | {human.get('annotated_turns', 0):,} of {human.get('turns', 0):,} |",
        f"| Response rate | {_pct_str(human.get('response_rate_pct'))} |",
        "",
    ]

    if human.get("outside_window"):
        n = human["outside_window"]
        lines += [
            f"> {n} annotation{'' if n == 1 else 's'} "
            f"{'names' if n == 1 else 'name'} a turn from outside this "
            "reporting window — counted above, and excluded from the response rate, "
            "whose denominator is this window's turns.",
            "",
        ]

    # The base is printed before the rates and again beside each one, because a pass
    # rate is a claim about a population and the population here is self-selected:
    # the people who chose to answer.
    if human.get("by_metric"):
        lines += [
            "| Question | Scale | Responses | Pass rate | Mean | With comment |",
            "|---|---|---:|---:|---:|---:|",
        ]
        for name, row in human["by_metric"].items():
            # On a graded scale the mean carries the top of that scale, because a bare
            # "3.5" in a report that gets pasted into a deck is read as a proportion at
            # least as often as a rating. On a yes/no question the mean *is* the pass
            # rate, so printing both is the same number twice in different clothes.
            top = row.get("max")
            mean = (
                "—" if row.get("scale") == "boolean"
                else f"{row.get('mean_score', 0)}{f' / {top:g}' if top else ''}"
            )
            lines.append(
                f"| `{name}` | {row.get('scale', '—')} | {row.get('responses', 0):,} | "
                f"{row.get('pass_rate_pct', 0)}% | {mean} | "
                f"{row.get('with_comment', 0):,} |"
            )
        lines.append("")

    sources = human.get("by_source") or {}
    if len(sources) > 1:
        # Builder and shopper verdicts are different evidence and are never pooled: one
        # is a team member reviewing a trace they went looking for, the other is a
        # customer reacting to their own outcome.
        lines += ["| Source | Annotations |", "|---|---:|"]
        lines += [f"| `{src}` | {count:,} |" for src, count in sources.items()]
        lines.append("")

    if human.get("by_prompt_variant"):
        lines += [
            "### By prompt variant",
            "",
            "| Variant | Responses | Pass rate |",
            "|---|---:|---:|",
        ]
        for variant, row in human["by_prompt_variant"].items():
            lines.append(
                f"| `{variant}` | {row.get('responses', 0):,} | {row.get('pass_rate_pct', 0)}% |"
            )
        lines.append("")

    pact = human.get("agreement") or {}
    machine = int(human.get("machine_scores") or 0)
    if machine or pact.get("compared"):
        rate = pact.get("agreement_pct")
        lines += [
            "### Judge agreement",
            "",
            "| Metric | Value |",
            "|---|---:|",
            f"| Automated scores | {machine:,} |",
            f"| Turns scored both ways | {pact.get('compared', 0):,} |",
            f"| Same verdict | {rate}% |" if rate is not None else "| Same verdict | — |",
            "",
        ]
        if pact.get("note"):
            # The caveat travels with the number or the number should not be printed.
            lines += [f"> {pact['note']}.", ""]
        else:
            lines += [
                "> Agreement is what licenses continuous evaluation: it says how far the "
                "automated judge can be trusted on the turns nobody rated.",
                "",
            ]

    uncorrelated = sum(
        int(row.get("uncorrelated") or 0) for row in (human.get("by_metric") or {}).values()
    )
    if uncorrelated:
        lines += [
            f"> {uncorrelated} annotation{'' if uncorrelated == 1 else 's'} could not be "
            "attached to the original "
            "trace — the turn had aged out of the in-process window before the rating "
            "arrived. The score still counts; the drill-down from the portal does not.",
            "",
        ]

    return lines


def render_markdown(data: dict[str, Any]) -> str:
    """The report as the Markdown the docs include verbatim.

    Written here rather than in a docs script so the number and the sentence around it
    are produced by the same code. A hand-written caption beside a generated table
    drifts on the first re-run, and it drifts silently.
    """
    prov = data["provenance"]
    kpis = data["business_kpis"]
    tech = data["technical"]
    ledger = data["roi"]
    lines: list[str] = []

    lines += [
        f"# {data['solution_title']} — KPI report",
        "",
        "> **Simulated.** Inventory, prices and therefore every currency figure below "
        "come from a generated catalogue. No merchant was contacted and no money moved: "
        "payments are simulated, or sandbox authorizations that are never captured. "
        "Model cost is estimated from token counts at the configured rate, not "
        "billed. See `docs/07-kpis-and-roi.md` for what this does and does not "
        "demonstrate.",
        "",
        f"Generated {data['generated_at']} · agent `{data['agent']}` · "
        f"version `{prov['application_version']}`",
        "",
        "| Provenance | |",
        "|---|---|",
        f"| Events | {prov['events']:,} |",
        f"| Sessions | {prov['sessions']:,} |",
        f"| Window | {prov['window_start'] or '—'} → {prov['window_end'] or '—'} |",
        f"| Execution mode | {', '.join(prov['execution_modes']) or '—'} |",
        f"| Prompt variant | {', '.join(prov['prompt_variants']) or '—'} |",
        f"| Model | `{prov['model']}` |",
        # Named in the report because two of these reports can disagree honestly. The
        # counts above cover one process's traffic, so a reader comparing a before and
        # an after needs to know whether they are reading one population twice or two
        # populations once.
        f"| Reported by | `{prov.get('instance', '—')}` |",
        *([f"| Counted from | {prov.get('source')} |"] if prov.get("shared") else []),
        "",
    ]

    if prov["mixed_modes"]:
        lines += [
            "> ⚠ This window mixes live and offline turns. Latency and cost series are "
            "split by mode below and must not be read as one population.",
            "",
        ]

    lines += [
        "## Funnel",
        "",
        "| Stage | Sessions | % of all | Step conversion | Dropped | Entered here |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for stage in data["funnel"]:
        lines.append(
            f"| {stage['label']} | {stage['sessions']:,} | {_pct_str(stage['share_of_all_pct'])} | "
            f"{_pct_str(stage['step_conversion_pct'])} | {stage['dropped']:,} | "
            f"{stage.get('bypassed', 0):,} |"
        )
    if any(s.get("bypassed") for s in data["funnel"]):
        # The em dash in the step-conversion column needs its reason beside it. An
        # unexplained blank in a funnel reads as missing instrumentation, which is a
        # worse conclusion than the true one and points the next person at the wrong code.
        lines += [
            "",
            "*Entered here* counts sessions that reached a stage without reaching the one "
            "above it — a shopper who names a SKU outright creates a cart having been "
            "shown nothing. Those stages report no step conversion, because the sessions "
            "in them are not a subset of the stage above.",
        ]

    lines += [
        "",
        "## Business KPIs (simulated)",
        "",
        "| KPI | Value | Denominator |",
        "|---|---:|---|",
        f"| Discovery success | {_pct_str(kpis['discovery_success_rate_pct'])} | {kpis['discovery_success_denominator']} |",
        f"| Comparison rate | {_pct_str(kpis['comparison_rate_pct'])} | {kpis['comparison_denominator']} |",
        f"| Cart creation | {_pct_str(kpis['cart_creation_rate_pct'])} | {kpis['cart_creation_denominator']} |",
        f"| Checkout completion | {_pct_str(kpis['checkout_completion_rate_pct'])} | {kpis['checkout_completion_denominator']} |",
        f"| Conversion | {_pct_str(kpis['conversion_rate_pct'])} | {kpis['conversion_denominator']} |",
        f"| Cart abandonment | {_pct_str(kpis['abandonment_rate_pct'])} | {kpis['abandonment_denominator']} |",
        f"| Orders | {kpis['orders']:,} | — |",
        f"| Average order value | {_money(kpis['average_order_value_usd'])} | per order |",
        f"| Median order value | {_money(kpis['median_order_value_usd'])} | per order |",
        f"| Average items per order | {kpis['average_items_per_order']} | per order |",
        f"| Total order value | {_money(kpis['total_order_value_usd'])} | window |",
        f"| Promotions applied | {kpis['promotions_applied']:,} | "
        f"{_money(kpis['promotion_savings_usd'])} saved |",
        f"| Budget overruns flagged | {kpis['budget_overruns_flagged']:,} | — |",
        f"| Cost per session | {_rate(kpis['cost_per_session_usd'])} | estimated model spend |",
        f"| Cost per cart | {_rate(kpis['cost_per_cart_usd'])} | estimated model spend |",
        f"| Cost per completed order | {_rate(kpis['cost_per_order_usd'])} | estimated model spend |",
        "",
    ]

    if kpis["unshown_product_adds"]:
        # Loud, and above the pretty tables. Every other row here is a business
        # observation; this one is a defect report.
        lines += [
            f"> ⚠ **{kpis['unshown_product_adds']} product(s) were added to a cart "
            "without having been shown to the shopper first.** This should be zero — "
            "see `added_unshown_product` in the trace.",
            "",
        ]

    if kpis["top_categories"]:
        lines += [
            "### Ordered categories",
            "",
            "| Category | Orders | Units | Merchandise value |",
            "|---|---:|---:|---:|",
        ]
        lines += [
            f"| {row['category']} | {row['orders']:,} | {row['units']:,} | "
            f"{_money(row['merchandise_value_usd'])} |"
            for row in kpis["top_categories"]
        ]
        lines += [
            "",
            "> Merchandise value is line value before order-level discount, shipping "
            "and tax, so it does not sum to total order value.",
            "",
        ]

    lines += _human_feedback_section(data.get("human_feedback") or {})

    lines += [
        "## Technical",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Turns | {tech['turns']:,} |",
        f"| Turn success rate | {_pct_str(tech['turn_success_rate_pct'])} |",
        f"| Turns per session | {tech['turns_per_session']} |",
        f"| Tool calls | {tech['tool_calls']:,} |",
        f"| Tool success rate | {_pct_str(tech['tool_success_rate_pct'])} |",
        f"| Tool calls per turn | {tech['tool_calls_per_turn']} |",
        f"| Model calls per turn | {tech['model_calls_per_turn']} |",
        f"| Tokens per turn | {tech['tokens_per_turn']:,} |",
        f"| Total tokens | {tech['total_tokens']:,} |",
        f"| Guardrail events | {tech['guardrail_events']:,} |",
        "",
    ]

    if tech["latency_ms_by_mode"]:
        lines += [
            "### Turn latency by execution mode",
            "",
            "| Mode | Turns | p50 | p95 | p99 | Max |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for mode, s in tech["latency_ms_by_mode"].items():
            lines.append(
                f"| {mode} | {s['count']:,} | {s['p50']:,.0f} ms | {s['p95']:,.0f} ms | "
                f"{s['p99']:,.0f} ms | {s['max']:,.0f} ms |"
            )
        lines.append("")

    if tech["per_tool"]:
        lines += [
            "### Tools",
            "",
            "| Tool | Capability | Calls | Success | p50 | p95 |",
            "|---|---|---:|---:|---:|---:|",
        ]
        for name, s in tech["per_tool"].items():
            lines.append(
                f"| `{name}` | {s['capability']} | {s['calls']:,} | {_pct_str(s['success_rate_pct'])} | "
                f"{s['p50_ms']:,.0f} ms | {s['p95_ms']:,.0f} ms |"
            )
        lines.append("")

    if tech["guardrails_by_name"]:
        lines += ["### Guardrails", "", "| Event | Count |", "|---|---:|"]
        lines += [f"| `{name}` | {count:,} |" for name, count in tech["guardrails_by_name"].items()]
        lines.append("")

    assumptions = ledger["assumptions"]
    multiple = f"{ledger['return_multiple']}×" if ledger["return_multiple"] else "—"
    lines += [
        "## ROI (simulated)",
        "",
        f"> {ledger['note']}",
        "",
        "| Assumption | Value |",
        "|---|---:|",
        f"| Gross margin | {assumptions['margin_pct']}% |",
        f"| Return rate | {assumptions['return_rate_pct']}% |",
        f"| Agent handling time per assisted sale | {assumptions['human_minutes_per_order']:.0f} min |",
        f"| Agent cost | {_money(assumptions['human_hourly_usd'])}/hour |",
        f"| Model input | {_rate(assumptions['cost_per_1k_input_usd'])} / 1K tokens |",
        f"| Model output | {_rate(assumptions['cost_per_1k_output_usd'])} / 1K tokens |",
        f"| Infrastructure | {assumptions['infrastructure_cost']} |",
        "",
        "| Line | Value |",
        "|---|---:|",
        f"| Gross order value | {_money(ledger['gross_order_value_usd'])} |",
        f"| Less returns | −{_money(ledger['returns_deducted_usd'])} |",
        f"| Net order value | {_money(ledger['net_order_value_usd'])} |",
        f"| Gross margin retained | {_money(ledger['gross_margin_usd'])} |",
        f"| Assisted conversations | {ledger['assisted_conversations']:,} |",
        f"| Handling time avoided | {ledger['handling_time_avoided_hours']:,.1f} h |",
        f"| Handling cost avoided | {_money(ledger['handling_cost_avoided_usd'])} |",
        f"| **Total benefit** | **{_money(ledger['total_benefit_usd'])}** |",
        f"| Estimated agent cost | {_rate(ledger['agent_cost_usd'])} |",
        f"| **Benefit less estimated model cost** | **{_money(ledger['net_benefit_usd'])}** |",
        f"| Multiple on estimated model cost | {multiple} |",
        "",
    ]
    if ledger["return_multiple_note"]:
        lines += [f"> {ledger['return_multiple_note']}", ""]

    return "\n".join(lines)


def render_comparison(data: dict[str, Any]) -> str:
    """Before/after as Markdown, for ``docs/06-optimization.md``."""
    lines = [
        "| Metric | Before | After | Δ | Verdict | Base (before → after) |",
        "|---|---:|---:|---:|---|---|",
    ]
    for row in data["rows"]:
        unit = row["unit"]
        fmt = _rate if unit == "USD" else (lambda v, u=unit: f"{v:g}{u}")
        if not row["delta"]:
            verdict = "unchanged"
        elif row["denominator_shifted"]:
            verdict = "not comparable ❓"
        elif row["improved"]:
            verdict = "improved ✅"
        else:
            verdict = "regressed ⚠"
        sign = "+" if row["delta"] > 0 else ""
        base = f"{row['denominator']} {row['denominator_before']} → {row['denominator_after']}"
        lines.append(
            f"| {row['metric']} | {fmt(row['before'])} | {fmt(row['after'])} | "
            f"{sign}{row['delta']:g} | {verdict} | {base} |"
        )
    lines += [
        "",
        f"**{data['improved']} improved · {data['regressed']} regressed · "
        f"{data['unchanged']} unchanged · {data['not_comparable']} not comparable** "
        f"({data['baseline_sessions']} baseline sessions vs "
        f"{data['candidate_sessions']} candidate sessions)",
        "",
    ]
    if not data["same_mode"]:
        lines += [
            f"> ⚠ **Execution modes differ** — baseline {data['baseline_mode']}, "
            f"candidate {data['candidate_mode']}. Latency and cost rows compare "
            "different kinds of run and mean nothing here.",
            "",
        ]
    lines.append(f"> {data['caveat']}")
    return "\n".join(lines)


# --------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m shopping_concierge.kpi",
        description="Aggregate the event log into a funnel, KPI set and simulated ROI ledger.",
    )
    parser.add_argument("--events", help="Path to a *-events.jsonl file. Defaults to this solution's log.")
    parser.add_argument("--since", help="ISO-8601 cutoff, e.g. 2026-01-01 or 2026-01-01T09:00:00Z.")
    parser.add_argument("--json", dest="json_out", help="Write the full report as JSON to this path.")
    parser.add_argument("--markdown", dest="md_out", help="Write the rendered report to this path.")
    parser.add_argument(
        "--compare-to",
        help="A previously written JSON report to treat as the baseline. Prints a before/after table.",
    )
    parser.add_argument("--quiet", action="store_true", help="Write files but print nothing.")
    args = parser.parse_args(argv)

    since = None
    if args.since:
        try:
            since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
        except ValueError:
            print(f"--since is not ISO-8601: {args.since!r}", file=sys.stderr)
            return 2

    data = report(args.events, since=since)

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    if args.md_out:
        out = Path(args.md_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_markdown(data), encoding="utf-8")

    if data["provenance"]["sessions"] == 0:
        # Not an error: a fresh checkout has an empty log. But it must not look like a
        # report of zero conversion, which is what an all-zeroes table looks like.
        print(
            "No sessions in the event log"
            + (f" at {args.events}" if args.events else "")
            + ". Run the agent or the evaluation suite first.",
            file=sys.stderr,
        )
        return 1

    if not args.quiet:
        if args.compare_to:
            baseline = json.loads(Path(args.compare_to).read_text(encoding="utf-8"))
            print(render_comparison(compare(baseline, data)))
        else:
            print(render_markdown(data))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
