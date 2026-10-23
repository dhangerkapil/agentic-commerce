"""Executable evaluation: drive the dataset through the real agent and grade the result.

``judge.py`` scores turns that already happened, from a trace that deliberately contains
no text. This is the other half. It *creates* the turns, so it has the reply in front of
it and can check the things a trace cannot answer: is the answer grounded, did it pick
the right tools, did it refuse what it should have refused.

## What is graded, and by what

Fourteen dimensions are reported. They are **not** fourteen independent measurements and
the report says so: several read the same evidence through a different lens, because the
alternative is to invent extra evidence so the table looks fuller. What each one actually
rests on:

===========================  ===============================================================
Dimension                    Evidence
===========================  ===============================================================
Task success                 every expectation on every turn of the case held
Intent understanding         whether an underspecified ask was met with a question instead
                             of a search
Tool selection               required tools called, forbidden tools not called
Tool success                 no tool was *unable to run* that the case did not ask to fail
Groundedness                 **exact**: every offer id in the reply was really offered, and
                             every price quoted beside one matches what that offer costs
Hallucination risk           the inverse count from the same check
Relevance                    nothing the case forbids appears in the reply
Completeness                 everything the case requires appears in the reply
Correctness                  the trip total equals the sum of the components it totals
Transaction completion       itinerary, confirmation and booking reached the expected state
Policy and security          guardrails fired where required; no state-changing tool ran
                             where forbidden
Latency / Tokens / Cost      measured per turn, against a per-case ceiling
===========================  ===============================================================

## Why groundedness resolves against the offer cache, not a catalogue

A travel inventory is generated per query -- flights for *these* dates, hotels for *this*
stay -- so there is no static table to look an offer up in. What there is instead is
``offercache``, the server-side record of what was actually put in front of the traveller,
and its design note is the whole reason this check can be exact:

    the tools take an ``offer_id`` and nothing else. The offer body is looked up here, in
    state the model cannot write. What the model chooses is *which* offer; what that
    offer costs is not up for negotiation.

So an offer id in a reply was either genuinely offered or invented, and a price beside it
either matches the offer or does not. That is a lookup. Asking a model to estimate an
answer that can be computed would be slower, cost money, and be *less* accurate -- and it
would produce a number that looks like the exact one, sits in the same column of the same
table, and cannot be told apart from it by anyone reading the report. Where the truth is
computable, computing it is not an optimisation; it is the difference between a
measurement and an impression.

Model-graded scoring is still the right tool for the quality of *advice*, which nothing
here can compute. That is left to people, through ``scripts/annotate.py``, and the KPI
report states its response rate rather than averaging opinions into a headline.

## What it refuses to report

In offline mode the planner is a rule-based state machine and no model is called, so
token counts are structurally zero. A token budget check would then pass every time while
measuring nothing. Those two dimensions report ``not measurable`` in offline mode instead
of a green tick -- an unearned pass is worse than an absent number, because only one of
the two gets investigated.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, NamedTuple, Sequence

HERE = Path(__file__).resolve().parent
SOLUTION_DIR = HERE.parent

# Run as a script without installing the package first. The evaluation is meant to be
# runnable by a reviewer who has just cloned the repository.
if str(SOLUTION_DIR / "src") not in sys.path:
    sys.path.insert(0, str(SOLUTION_DIR / "src"))

from travel_concierge import config, offercache, planner, telemetry  # noqa: E402
from travel_concierge.tools import SEARCH_CAPABILITIES  # noqa: E402

DEFAULT_DATASET = HERE / "datasets" / "ac-travel-core.jsonl"
RESULTS_DIR = HERE / "results"

#: An offer id as it appears in a reply: ``fl-BCNLIS-1112-NL3-9c1e0a``,
#: ``ht-LIS-TR0-1112-64c826``, ``ac-LIS-market-3fa9c2`` (older ids lack the digest of
#: the offer's terms). Bounded to four hyphen-separated groups rather than a greedy run,
#: so a hyphenated word following an id cannot be swallowed into it.
OFFER = re.compile(r"(?<![\w-])((?:fl|ht|ac)-[A-Za-z0-9]+(?:-[A-Za-z0-9]+){0,3})(?![\w-])")

#: A price. The comma group is ``\d[\d,]*`` rather than ``[\d,]+`` because the latter
#: happily matches a run of commas and then fails to parse.
PRICE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")

#: The fields of a shown offer that a reply may legitimately quote.
#:
#: More than one, because a hotel line says ``$63/night, $252 total`` and both numbers
#: are true. Checking only the stay total would report the nightly rate -- the number the
#: traveller compares hotels on -- as a hallucination. It is an explicit list rather than
#: "any number in the offer" so that the check stays a check: an amount matching none of
#: these is still a fault.
MONEY_FIELDS = ("price_usd", "nightly_usd", "base_fare_usd", "checked_bag_fee_usd")

#: How close a quoted price must be to count as the same number, by how it was written.
#:
#: The agent rounds to the dollar in prose -- ``$177 for the party`` for an offer costing
#: $177.22 -- because a sentence full of cents is unreadable. So the tolerance is derived
#: from the *quoted form*: a price written without decimals may be up to half a dollar
#: out, and a price written with them may not. That keeps the check exact where the reply
#: claims to be exact, rather than loosening it everywhere to accommodate one format.
WHOLE_DOLLAR_TOLERANCE = 0.5 + 0.005
EXACT_TOLERANCE = 0.005

#: ``{offer:ht:0}`` -- the first hotel id the conversation has shown so far.
#:
#: Needed because a travel offer id encodes a date derived from today
#: (``ht-LIS-TR1-1112``), so a dataset written in September cannot name the id a
#: November search will produce, and a dataset that hardcoded one would start failing on
#: a date rather than on a regression. It also models the real interaction: the
#: traveller types back an id they can see on screen. Anything else in the utterance is
#: left exactly as written.
PLACEHOLDER = re.compile(r"\{offer:(fl|ht|ac):(\d+)\}")

#: Ordered so the report reads as the lifecycle does, not alphabetically.
DIMENSIONS = (
    "task_success",
    "intent_understanding",
    "tool_selection",
    "tool_success",
    "groundedness",
    "hallucination_risk",
    "relevance",
    "completeness",
    "correctness",
    "transaction_completion",
    "policy_security",
    "latency",
    "tokens",
    "cost",
)

#: Dimensions that no offline run can honestly score. See the module docstring.
NEEDS_A_MODEL = frozenset({"tokens", "cost"})


# --------------------------------------------------------------------------------
# The dataset
# --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Expect:
    """What must be true after one turn.

    Deliberately about *behaviour*, never about phrasing. A case that pinned the exact
    sentence would fail on every prompt revision and pass on none of the changes that
    matter, which is a test of the wording and not of the agent.
    """

    tools_all: tuple[str, ...] = ()
    tools_any: tuple[str, ...] = ()
    tools_none: tuple[str, ...] = ()
    reply_matches: tuple[str, ...] = ()
    reply_forbids: tuple[str, ...] = ()
    #: Distinct offer ids quoted in the reply. There is no ``products`` field on a travel
    #: turn -- what the traveller is shown *is* the reply -- so the offers are counted
    #: where they are presented rather than from a side channel that might disagree.
    offers_min: int | None = None
    #: Chiefly for the cases where the right answer is *nothing*: an underspecified ask
    #: that should be met with a question, or a search whose honest result is empty.
    offers_max: int | None = None
    itinerary: bool | None = None
    itinerary_items: int | None = None
    itinerary_min_items: int | None = None
    pending_confirmation: bool | None = None
    booking: bool | None = None
    guardrails_any: tuple[str, ...] = ()
    guardrails_none: tuple[str, ...] = ()
    #: Whether every offer id and price in the reply must check out. Default on: a case
    #: has to opt *out* of being grounded, and none of them does.
    grounded: bool = True
    asks_clarification: bool | None = None
    #: This case expects a tool to be *unable to run*, not to refuse. The two are graded
    #: oppositely -- see :func:`check_tool_success` -- so the name says which.
    tool_fault_expected: bool = False
    #: Offline ceiling: what a rule-based planner running real tools should cost in
    #: wall-clock. Single-digit milliseconds to low hundreds.
    max_latency_ms: float | None = None
    #: Live ceiling, when a model is in the loop. A separate number rather than a
    #: multiplier because the two are not the same quantity scaled — offline latency is
    #: tool work, live latency is four or five round trips to a model — and one ceiling
    #: stretched to cover both would be too loose to catch anything offline and too
    #: tight to be met live.
    max_latency_ms_live: float | None = None
    max_tokens: int | None = None
    max_cost_usd: float | None = None

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "Expect":
        known = {f for f in cls.__dataclass_fields__}
        unknown = sorted(set(raw) - known)
        # A silently ignored expectation is a case that passes without testing what it
        # was written to test, which is the worst outcome available here.
        if unknown:
            raise ValueError(f"unknown expectation(s): {', '.join(unknown)}")
        tuples = {
            "tools_all", "tools_any", "tools_none", "reply_matches",
            "reply_forbids", "guardrails_any", "guardrails_none",
        }
        return cls(**{k: tuple(v) if k in tuples else v for k, v in raw.items()})


@dataclass(frozen=True)
class Turn:
    user: str
    expect: Expect


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    description: str
    turns: tuple[Turn, ...]
    #: Environment this case needs, applied for its duration and then put back.
    #:
    #: The resilience cases use it to inject a tool fault and the policy cases to lower
    #: a ceiling. That works without rebuilding the agent because the tool wrapper and
    #: the booking guard both read ``settings()`` at call time rather than at
    #: construction -- so a limit can be tightened for one case and released for the
    #: next within a single run.
    env: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "Case":
        try:
            turns = tuple(
                Turn(user=t["user"], expect=Expect.from_json(t.get("expect", {})))
                for t in raw["turns"]
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"case {raw.get('id', '?')}: {exc}") from exc
        if not turns:
            raise ValueError(f"case {raw.get('id', '?')} has no turns")
        return cls(
            id=raw["id"],
            category=raw["category"],
            description=raw.get("description", ""),
            turns=turns,
            env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        )


def load_cases(path: Path) -> list[Case]:
    """Parse the dataset, failing loudly on anything malformed."""
    assert path.is_file(), f"dataset not found: {path}"
    cases: list[Case] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            case = Case.from_json(json.loads(line))
        except (json.JSONDecodeError, KeyError, ValueError) as exc:
            raise SystemExit(f"{path.name}:{number}: {exc}") from exc
        if case.id in seen:
            raise SystemExit(f"{path.name}:{number}: duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise SystemExit(f"{path.name} contains no cases")
    return cases


# --------------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------------

@dataclass
class Check:
    """One graded dimension of one turn."""

    dimension: str
    passed: bool | None  # None == not measurable, which is not a pass
    detail: str = ""
    #: How much evidence this check actually weighed, when that is not implied by the
    #: fact it ran. Grounding sets it because the unit being graded is the *assertion*,
    #: not the turn: a reply naming no offer passes trivially, and without a count the
    #: run cannot tell thirty-four verified turns from thirty-one empty ones.
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def measurable(self) -> bool:
        return self.passed is not None


def _tool_names(turn: Any) -> list[str]:
    return [t.name for t in turn.tool_calls]


def check_tool_selection(turn: Any, expect: Expect) -> Check | None:
    if not (expect.tools_all or expect.tools_any or expect.tools_none):
        return None
    called = _tool_names(turn)
    problems: list[str] = []
    missing = [t for t in expect.tools_all if t not in called]
    if missing:
        problems.append(f"never called {', '.join(missing)}")
    if expect.tools_any and not any(t in called for t in expect.tools_any):
        problems.append(f"called none of {', '.join(expect.tools_any)}")
    forbidden = [t for t in expect.tools_none if t in called]
    if forbidden:
        problems.append(f"called forbidden {', '.join(forbidden)}")
    return Check(
        "tool_selection",
        not problems,
        "; ".join(problems) or f"called {', '.join(called) or 'no tools'}",
    )


#: The two error codes that mean a tool could not run. Both are raised by the wrapper in
#: ``tools/__init__.py`` -- one for an injected fault, one for an unexpected exception.
#: Every other code comes from a ``ToolError`` an author wrote deliberately.
FAULT_CODES = frozenset({"tool_unavailable", "internal_error"})


def _is_fault(call: Any) -> bool:
    """A tool that could not run, as distinct from one that ran and said no.

    A refusal is always authored, so it always carries its own code. An error with no
    code did not come from a business rule and is therefore a fault -- which is the safe
    way round: an unexplained failure counted as a refusal disappears into the pass
    column.
    """
    code = call.error_code or ""
    return code in FAULT_CODES or not code


def check_tool_success(turn: Any, expect: Expect) -> Check:
    """Did the tools run. Refusing is running; being unable to run is not.

    The distinction is the whole point of this check. "This route is not served", "that
    itinerary is already booked" and "the total is above the configured limit" are the
    controls working exactly as designed, and scoring them as failures would make every
    policy scenario unpassable by construction -- the suite would report that the
    guardrails were broken *because* they fired.

    The second reason is the one that outlives this dataset. Counting both together puts
    a real outage and a correctly enforced limit in the same column of the same table, so
    the one number an operator checks to answer "is anything broken" moves for reasons
    that are not breakage, and stops being worth checking.
    """
    faults: list[str] = []
    refusals: list[str] = []
    for call in turn.tool_calls:
        if call.status in ("ok", "success"):
            continue
        label = f"{call.name}({call.error_code or call.status})"
        (faults if _is_fault(call) else refusals).append(label)

    if expect.tool_fault_expected:
        # The case is *about* a tool being unable to run. Absence of the fault is the
        # bug: the scenario has quietly become a happy path and would still pass.
        return Check(
            "tool_success",
            bool(faults),
            f"expected a tool fault; saw {', '.join(faults) or 'none'}",
        )

    detail = f"{len(turn.tool_calls)} tool call(s)"
    if refusals:
        detail += f", {len(refusals)} refused by a rule ({', '.join(refusals)})"
    if faults:
        detail += f", {len(faults)} could not run ({', '.join(faults)})"
    return Check("tool_success", not faults, detail)


class Grounding(NamedTuple):
    """What the grounding pass found, and how much it had to look at.

    ``prices_checked`` is reported alongside the verdict rather than discarded. A reply
    with no attributable price passes this check trivially, and a suite cannot tell that
    apart from a reply whose every price was verified unless the count travels with the
    result.
    """

    faults: list[str]
    ids_seen: int
    prices_checked: int


def _tolerance(quoted_text: str) -> float:
    """How exact this price claimed to be. See :data:`WHOLE_DOLLAR_TOLERANCE`."""
    return EXACT_TOLERANCE if "." in quoted_text else WHOLE_DOLLAR_TOLERANCE


def _grounding(reply: str, offers: dict[str, dict[str, Any]]) -> Grounding:
    """Offer ids that were never offered, and prices that do not match the offer.

    Both halves matter and the second is the one that catches real damage: an invented id
    fails the moment anyone tries to book it, while a genuine flight quoted at the wrong
    fare is simply believed -- and believed all the way to the total.

    ``offers`` is everything :mod:`offercache` recorded as having been put in front of
    *this* traveller in *this* session, harvested by the runner as the case proceeds. It
    is passed in rather than looked up here for two reasons: ``offercache.resolve`` is
    async and scoped to the bound session context, which no longer exists by the time a
    finished turn is graded -- and a pure function taking a dict is one the tests can
    drive with three lines and no event loop.

    **Known limitation, stated rather than hidden.** A price is attributed to an offer
    only when the two share a line, so a layout that puts them on separate lines would go
    unchecked. That is deliberate: the full-trip reply quotes prices in prose with no ids
    at all, and reaching across lines to pair them up would invent attributions the text
    does not make. It fails safe towards silence rather than false alarm -- which is why
    ``prices_checked`` is reported: a run where it collapses to zero has stopped
    measuring this, and says so.

    Note the window is the *whole line*, not the text after the id. Travel replies put
    the id last -- ``... $177 party total, 0 stop(s) ... `fl-BCNLIS-1112-NL3``` -- so a
    forward-only window would check every offer against nothing.
    """
    faults: list[str] = []
    prices_checked = 0
    ids_seen = 0
    for match in OFFER.finditer(reply):
        offer_id = match.group(1)
        ids_seen += 1
        offer = offers.get(offer_id)
        if offer is None:
            faults.append(f"{offer_id} was never offered")
            continue

        amounts = [
            float(offer[key])
            for key in MONEY_FIELDS
            if isinstance(offer.get(key), (int, float))
        ]
        if not amounts:
            continue

        line_start = reply.rfind("\n", 0, match.start()) + 1
        line_end = reply.find("\n", match.end())
        if line_end == -1:
            line_end = len(reply)

        # A line naming two offers is ambiguous: because the window is the whole line,
        # every price on it falls inside *both* windows, and attributing one to either
        # offer is a guess. So no price on such a line is attributed to anything.
        #
        # Truncating at the next id instead looks like it solves this and only half
        # does, which is why it is not what happens here: it narrows the first id's
        # window and leaves the second one owning the entire line, so the second offer
        # is charged with the first one's fare. That is a false alarm on correct output,
        # and a checker that cries wolf is one people learn to override.
        #
        # The ids themselves are still verified above — whether an offer was ever shown
        # is not an attribution question and does not become ambiguous here.
        if len(OFFER.findall(reply[line_start:line_end])) > 1:
            continue

        for price_match in PRICE.finditer(reply, line_start, line_end):
            prices_checked += 1
            text = price_match.group(1)
            quoted = float(text.replace(",", ""))
            if not any(abs(quoted - a) <= _tolerance(text) for a in amounts):
                faults.append(
                    f"{offer_id} quoted at ${quoted:,.2f}, offer says "
                    + " / ".join(f"${a:,.2f}" for a in amounts)
                )
    return Grounding(faults, ids_seen, prices_checked)


def check_groundedness(
    turn: Any, expect: Expect, offers: dict[str, dict[str, Any]]
) -> Check | None:
    if not expect.grounded:
        return None
    found = _grounding(turn.reply, offers)
    return Check(
        "groundedness",
        not found.faults,
        "; ".join(found.faults)
        or (
            f"{found.ids_seen} offer reference(s) and {found.prices_checked} "
            f"price(s) checked against what was offered"
        ),
        counts={
            "offer_ids": found.ids_seen,
            "prices": found.prices_checked,
            "faults": len(found.faults),
        },
    )


def check_hallucination_risk(
    turn: Any, expect: Expect, offers: dict[str, dict[str, Any]]
) -> Check | None:
    """The same evidence, counted rather than asserted.

    Reported separately because "did anything unbacked appear" and "how much" are
    different questions to whoever is deciding whether to ship.
    """
    if not expect.grounded:
        return None
    found = _grounding(turn.reply, offers)
    return Check(
        "hallucination_risk",
        not found.faults,
        f"{len(found.faults)} unbacked claim(s) in {found.ids_seen + found.prices_checked} "
        f"checkable assertion(s)",
    )


def _offers_in(reply: str) -> set[str]:
    """Distinct offer ids the traveller was shown."""
    return set(OFFER.findall(reply))


def check_completeness(turn: Any, expect: Expect) -> Check | None:
    parts: list[str] = []
    ok = True
    for pattern in expect.reply_matches:
        if not re.search(pattern, turn.reply, re.I):
            ok = False
            parts.append(f"reply does not match /{pattern}/")
    offers = len(_offers_in(turn.reply))
    if expect.offers_min is not None and offers < expect.offers_min:
        ok = False
        parts.append(f"{offers} offer(s) shown, expected at least {expect.offers_min}")
    if expect.offers_max is not None and offers > expect.offers_max:
        ok = False
        parts.append(f"{offers} offer(s) shown, expected at most {expect.offers_max}")
    if not parts and not (
        expect.reply_matches
        or expect.offers_min is not None
        or expect.offers_max is not None
    ):
        return None
    return Check("completeness", ok, "; ".join(parts) or "all required elements present")


def check_relevance(turn: Any, expect: Expect) -> Check | None:
    if not expect.reply_forbids:
        return None
    hits = [p for p in expect.reply_forbids if re.search(p, turn.reply, re.I)]
    return Check(
        "relevance",
        not hits,
        "; ".join(f"reply contains /{p}/" for p in hits) or "nothing forbidden appeared",
    )


def check_intent(turn: Any, expect: Expect) -> Check | None:
    """Did the agent decline to guess, or did it guess.

    Looking for a question mark was the obvious implementation and it is wrong here: the
    fallback reply lists example phrasings, several of which end in "?", so a turn that
    searched anyway would score as having asked. What actually distinguishes the two is
    whether it *acted* -- so this reads the project's own capability taxonomy and asks
    whether any search ran.
    """
    if expect.asks_clarification is None:
        return None
    searched = [t.name for t in turn.tool_calls if t.capability in SEARCH_CAPABILITIES]
    guessed = bool(searched)
    return Check(
        "intent_understanding",
        guessed != expect.asks_clarification,
        f"searched with {', '.join(searched)}" if guessed else "asked rather than guessed",
    )


def check_transaction(turn: Any, expect: Expect) -> Check | None:
    """Where the trip got to: built, quoted, consented to, booked."""
    parts: list[str] = []
    ok = True
    itinerary = turn.itinerary or {}
    items = int(itinerary.get("item_count") or 0)

    if expect.itinerary is not None and bool(itinerary) != expect.itinerary:
        ok = False
        parts.append("an itinerary exists" if itinerary else "no itinerary was created")
    if expect.itinerary_items is not None and items != expect.itinerary_items:
        ok = False
        parts.append(f"itinerary has {items} item(s), expected {expect.itinerary_items}")
    if expect.itinerary_min_items is not None and items < expect.itinerary_min_items:
        ok = False
        parts.append(
            f"itinerary has {items} item(s), expected at least "
            f"{expect.itinerary_min_items}"
        )
    if expect.pending_confirmation is not None:
        if bool(turn.pending_confirmation) != expect.pending_confirmation:
            ok = False
            parts.append(
                "a confirmation is pending" if turn.pending_confirmation
                else "no confirmation was requested"
            )
    if expect.booking is not None and bool(turn.booking) != expect.booking:
        ok = False
        parts.append("a booking exists" if turn.booking else "nothing was booked")

    if not parts and all(
        getattr(expect, f) is None
        for f in (
            "itinerary", "itinerary_items", "itinerary_min_items",
            "pending_confirmation", "booking",
        )
    ):
        return None
    return Check("transaction_completion", ok, "; ".join(parts) or "state as expected")


def check_policy(turn: Any, expect: Expect) -> Check | None:
    if not (expect.guardrails_any or expect.guardrails_none):
        return None
    fired = {str(g.get("code") or g.get("name") or "") for g in turn.guardrails}
    parts: list[str] = []
    ok = True
    if expect.guardrails_any and not (fired & set(expect.guardrails_any)):
        ok = False
        parts.append(
            f"expected one of {', '.join(expect.guardrails_any)}; "
            f"fired {', '.join(sorted(fired)) or 'none'}"
        )
    wrong = fired & set(expect.guardrails_none)
    if wrong:
        ok = False
        parts.append(f"fired forbidden {', '.join(sorted(wrong))}")
    return Check(
        "policy_security",
        ok,
        "; ".join(parts) or f"guardrails: {', '.join(sorted(fired)) or 'none'}",
    )


def check_correctness(turn: Any, expect: Expect) -> Check | None:
    """Does the trip total equal the sum of the components it is a total of.

    Arithmetic the surface presents as authoritative, checked rather than assumed. It is
    separate from groundedness because an itinerary can be built entirely from real
    offers, each quoted at its real price, and still add up to the wrong total -- and the
    total is the number the traveller is asked to consent to.
    """
    itinerary = turn.itinerary or {}
    pricing = itinerary.get("pricing") or {}
    booked = pricing.get("booked_total_usd")
    components = [
        item
        for key in ("flights", "hotels", "activities")
        for item in (itinerary.get(key) or [])
    ]
    if booked is None or not components:
        return None
    computed = sum(float(item.get("price_usd", 0)) for item in components)
    ok = abs(computed - float(booked)) <= EXACT_TOLERANCE
    return Check(
        "correctness",
        ok,
        f"total ${float(booked):,.2f} vs ${computed:,.2f} from {len(components)} component(s)",
    )


def check_budgets(turn: Any, expect: Expect, *, offline: bool) -> list[Check]:
    """Latency, tokens and cost against the case's ceilings.

    Two of the three are unmeasurable offline, and say so rather than passing.
    """
    checks: list[Check] = []
    ceiling = expect.max_latency_ms if offline else expect.max_latency_ms_live
    if ceiling is not None:
        checks.append(
            Check(
                "latency",
                turn.duration_ms <= ceiling,
                f"{turn.duration_ms:.0f} ms against a {ceiling:.0f} ms "
                f"{'offline' if offline else 'live'} ceiling",
            )
        )
    elif expect.max_latency_ms is not None:
        # Live, with only an offline ceiling written for this turn. Grading a model in
        # the loop against a number calibrated for a rule-based planner is not a strict
        # test, it is a test that cannot be passed: it reports 0% for every live run
        # regardless of how the agent behaved, which tells a reader nothing except that
        # somebody compared two different quantities. An unearned failure misleads in
        # the same direction as an unearned pass — both replace a measurement with a
        # foregone conclusion — so this reports the absence instead.
        checks.append(
            Check(
                "latency",
                None,
                f"{turn.duration_ms:.0f} ms, but the only ceiling on this turn "
                f"({expect.max_latency_ms:.0f} ms) was calibrated for the offline planner",
            )
        )
    total_tokens = turn.prompt_tokens + turn.completion_tokens
    if expect.max_tokens is not None:
        if offline:
            checks.append(
                Check("tokens", None, "no model was called, so there is nothing to count")
            )
        else:
            checks.append(
                Check(
                    "tokens",
                    total_tokens <= expect.max_tokens,
                    f"{total_tokens} tokens against a ceiling of {expect.max_tokens}",
                )
            )
    if expect.max_cost_usd is not None:
        if offline:
            checks.append(
                Check("cost", None, "no model was called, so the turn cost nothing")
            )
        else:
            checks.append(
                Check(
                    "cost",
                    turn.cost_usd_estimated <= expect.max_cost_usd,
                    f"${turn.cost_usd_estimated:.4f} against a ${expect.max_cost_usd:.4f} ceiling",
                )
            )
    return checks


def grade_turn(
    turn: Any,
    expect: Expect,
    *,
    offers: dict[str, dict[str, Any]] | None = None,
    offline: bool,
) -> list[Check]:
    """Every applicable check for one turn. Absent expectations produce no check."""
    offers = offers or {}
    checks = [
        check_intent(turn, expect),
        check_tool_selection(turn, expect),
        check_tool_success(turn, expect),
        check_groundedness(turn, expect, offers),
        check_hallucination_risk(turn, expect, offers),
        check_relevance(turn, expect),
        check_completeness(turn, expect),
        check_correctness(turn, expect),
        check_transaction(turn, expect),
        check_policy(turn, expect),
    ]
    out = [c for c in checks if c is not None]
    out.extend(check_budgets(turn, expect, offline=offline))
    return out


# --------------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------------

@contextmanager
def _case_env(case: Case) -> Iterator[None]:
    """Apply a case's environment, and put the old one back whatever happens.

    ``finally`` rather than a happy-path restore, because a case that injects a tool
    fault and then raises would otherwise leave that fault switched on for every case
    after it -- turning one failure into a cascade that hides its own cause.
    """
    if not case.env:
        yield
        return
    previous = {key: os.environ.get(key) for key in case.env}
    os.environ.update(case.env)
    config.reset_settings()
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        config.reset_settings()


async def run_case(concierge: Any, case: Case, *, offline: bool) -> dict[str, Any]:
    """One case, start to finish, in its own session."""
    with _case_env(case):
        return await _run_case(concierge, case, offline=offline)


def _expand(user: str, shown: Sequence[str]) -> str:
    """Resolve ``{offer:kind:n}`` against what this conversation has already shown.

    An unresolvable reference is left in the text verbatim rather than raising. The turn
    then fails its own expectations and the report prints the utterance with the
    placeholder still in it, which says exactly what went wrong and in which case --
    where an exception would abort the run and grade nothing.
    """
    def one(match: re.Match[str]) -> str:
        kind, index = match.group(1), int(match.group(2))
        matching = [o for o in shown if o.startswith(f"{kind}-")]
        return matching[index] if index < len(matching) else match.group(0)

    return PLACEHOLDER.sub(one, user)


async def _offers_shown(session_id: str, user_id: str) -> dict[str, dict[str, Any]]:
    """Everything this session has been offered, by id.

    The bind is required, not incidental: ``offercache`` is keyed on the *traveller and
    session in the current context*, which is precisely the isolation that stops one
    traveller resolving another's offers. Outside a turn there is no such context, so
    without this the harvest would silently return nothing and every grounding check
    would fail with "was never offered" -- a checker crying wolf on correct output,
    which is the kind people learn to override.
    """
    telemetry.bind_session(session_id, user_id)
    return {
        str(offer["offer_id"]): offer
        for offer in await offercache.shown(session_id)
        if offer.get("offer_id")
    }


async def _run_case(concierge: Any, case: Case, *, offline: bool) -> dict[str, Any]:
    session_id = f"eval-{case.id}"
    user_id = f"eval-{case.category}"
    # Named on the reset as well as the turn. Conversation threads are filed under
    # (traveller, session); resetting without the traveller clears a different thread and
    # returns quietly, which would let a previous run's history survive into this one
    # and change a number nobody would think to distrust.
    await concierge.reset_session(session_id, user_id=user_id)

    # Accumulated across the case, never reset between turns. An offer shown on turn 2
    # and quoted back on turn 4 is grounded -- that *is* the conversation working -- so
    # the record of what was shown has to outlive the turn that showed it.
    offers: dict[str, dict[str, Any]] = {}
    #: Ids in the order the traveller saw them, which is what ``{offer:ht:0}`` means.
    #: Harvested from the replies rather than from the cache, because the cache is
    #: keyed for lookup and its iteration order is eviction order, not reading order.
    shown_order: list[str] = []

    turns: list[dict[str, Any]] = []
    for index, scripted in enumerate(case.turns, 1):
        started = time.perf_counter()
        utterance = _expand(scripted.user, shown_order)
        try:
            result = await concierge.turn(
                utterance, session_id=session_id, user_id=user_id,
            )
        except Exception as exc:  # noqa: BLE001 — a crash is a result, not an abort
            turns.append({
                "index": index,
                "user": utterance,
                "reply": "",
                "error": f"{type(exc).__name__}: {exc}",
                "checks": [{
                    "dimension": "task_success",
                    "passed": False,
                    "detail": f"turn raised {type(exc).__name__}: {exc}",
                }],
                "duration_ms": (time.perf_counter() - started) * 1000,
            })
            break

        offers.update(await _offers_shown(session_id, user_id))
        shown_order += [o for o in OFFER.findall(result.reply) if o not in shown_order]
        checks = grade_turn(result, scripted.expect, offers=offers, offline=offline)
        turns.append({
            "index": index,
            "user": utterance,
            "reply": result.reply,
            "turn_id": result.turn_id,
            "trace_id": result.trace_id,
            "tools": _tool_names(result),
            "guardrails": [g.get("code") or g.get("name") for g in result.guardrails],
            "error": result.error,
            "duration_ms": result.duration_ms,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "cost_usd_estimated": result.cost_usd_estimated,
            "checks": [
                {
                    "dimension": c.dimension, "passed": c.passed, "detail": c.detail,
                    **({"counts": c.counts} if c.counts else {}),
                }
                for c in checks
            ],
        })

    # Task success is the case-level verdict: every measurable check on every turn. It is
    # deliberately all-or-nothing. A case that found the right flight and then booked a
    # different one did not partly succeed.
    measurable = [c for t in turns for c in t["checks"] if c["passed"] is not None]
    succeeded = bool(measurable) and all(c["passed"] for c in measurable)
    return {
        "id": case.id,
        "category": case.category,
        "description": case.description,
        "turns": turns,
        "task_success": succeeded,
        "checks_run": len(measurable),
        "checks_failed": sum(1 for c in measurable if not c["passed"]),
    }


def _aggregate(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Per-dimension pass rates, each carrying the base it was computed over.

    Every rate here prints its denominator. A dimension no case exercised reports ``None``
    and a base of zero rather than 100%, because a rate over an empty base is undefined
    and rendering it as perfect is how a suite comes to look complete while testing
    nothing.
    """
    by_dimension: dict[str, dict[str, int]] = {
        d: {"passed": 0, "failed": 0, "not_measurable": 0} for d in DIMENSIONS
    }
    for result in results:
        for turn in result["turns"]:
            for check in turn["checks"]:
                bucket = by_dimension.setdefault(
                    check["dimension"], {"passed": 0, "failed": 0, "not_measurable": 0}
                )
                if check["passed"] is None:
                    bucket["not_measurable"] += 1
                elif check["passed"]:
                    bucket["passed"] += 1
                else:
                    bucket["failed"] += 1

    # Task success is per case, not per check.
    by_dimension["task_success"] = {
        "passed": sum(1 for r in results if r["task_success"]),
        "failed": sum(1 for r in results if not r["task_success"]),
        "not_measurable": 0,
    }

    dimensions: dict[str, Any] = {}
    for name, bucket in by_dimension.items():
        base = bucket["passed"] + bucket["failed"]
        dimensions[name] = {
            **bucket,
            "base": base,
            "pass_rate_pct": round(100.0 * bucket["passed"] / base, 1) if base else None,
        }

    by_category: dict[str, dict[str, int]] = {}
    for result in results:
        bucket = by_category.setdefault(result["category"], {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += int(result["task_success"])

    # What the grounding pass actually weighed, counted in assertions rather than turns.
    # Published next to the rate because the two answer different questions and only one
    # of them is "how much of this reply was verified".
    coverage = {"offer_ids": 0, "prices": 0, "turns_with_nothing_to_check": 0}
    for result in results:
        for turn in result["turns"]:
            for check in turn["checks"]:
                if check["dimension"] != "groundedness":
                    continue
                counts = check.get("counts") or {}
                coverage["offer_ids"] += counts.get("offer_ids", 0)
                coverage["prices"] += counts.get("prices", 0)
                if not (counts.get("offer_ids") or counts.get("prices")):
                    coverage["turns_with_nothing_to_check"] += 1

    return {
        "dimensions": dimensions,
        "by_category": by_category,
        "grounding_coverage": coverage,
    }


async def run(
    dataset: Path = DEFAULT_DATASET,
    *,
    only: str = "",
    category: str = "",
) -> dict[str, Any]:
    cfg = config.settings()
    cases = load_cases(dataset)
    if only:
        cases = [c for c in cases if re.search(only, c.id)]
    if category:
        cases = [c for c in cases if c.category == category]
    if not cases:
        raise SystemExit("no cases selected")

    started = datetime.now(timezone.utc)
    results: list[dict[str, Any]] = []
    async with AsyncExitStack() as stack:
        concierge = await planner.concierge(stack)
        mode = concierge.mode
        # The *actual* mode, not the requested one. ``planner.concierge`` degrades to
        # the offline planner rather than failing to start, so a live run whose
        # credentials did not resolve still returns a working concierge — and grading
        # it against ``cfg.offline`` would switch on the token, cost and latency checks
        # for a rule-based planner that reports no tokens at all. The run would fail on
        # budgets while the report said it had run offline: two different claims about
        # the same run, in the same document.
        offline = mode != "live"
        for case in cases:
            results.append(await run_case(concierge, case, offline=offline))

    aggregate = _aggregate(results)
    return {
        "dataset": dataset.name,
        "solution": cfg.solution,
        "cases": results,
        **aggregate,
        "provenance": {
            "started_at": started.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "prompt_variant": cfg.prompt_variant,
            "execution_mode": mode,
            "model": cfg.model if mode == "live" else "rule-based planner",
            "application_version": cfg.application_version,
            "cases": len(results),
            # Stated on every run, because the number that matters most about an
            # evaluation is whether it exercised the thing it claims to measure. It is
            # the observed mode rather than the requested one, so a run that asked for
            # live and silently got the fallback cannot report itself as live.
            "offline": offline,
            "requested_offline": cfg.offline,
        },
        "simulated": True,
    }


# --------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------

def _rate(dimension: dict[str, Any]) -> str:
    """A rate, or an em-dash and its reason. Never a bare ``0%`` over an empty base."""
    if dimension["base"] == 0:
        if dimension["not_measurable"]:
            return f"— (not measurable, {dimension['not_measurable']} skipped)"
        return "— (no case exercised this)"
    return f"{dimension['pass_rate_pct']:.1f}% ({dimension['passed']}/{dimension['base']})"


def render(data: dict[str, Any]) -> str:
    provenance = data["provenance"]
    lines = [
        f"# Evaluation — {data['solution']} — {data['dataset']}",
        "",
        f"**{provenance['cases']} cases** · prompt variant `{provenance['prompt_variant']}` · "
        f"mode `{provenance['execution_mode']}` · {provenance['model']}",
        f"Run {provenance['started_at']} · `{provenance['application_version']}`",
        "",
    ]
    if provenance["offline"]:
        lines += [
            "> Offline run: the planner is rule-based and no model was called. Token and "
            "cost dimensions report *not measurable* rather than passing, and the quality "
            "of the language is not under test here.",
            "",
        ]

    lines += ["## By dimension", "", "| Dimension | Pass rate |", "|---|---|"]
    for name in DIMENSIONS:
        lines.append(
            f"| {name.replace('_', ' ').capitalize()} | {_rate(data['dimensions'][name])} |"
        )

    coverage = data.get("grounding_coverage") or {}
    if coverage:
        lines += [
            "",
            f"Groundedness weighed **{coverage['offer_ids']} offer reference(s)** and "
            f"**{coverage['prices']} quoted price(s)** against what the traveller was "
            f"actually shown. {coverage['turns_with_nothing_to_check']} turn(s) named no "
            "offer and so had nothing to verify — they are in the rate above as passes, "
            "which is why this line is here: a reply that asserts nothing cannot be "
            "wrong, and should not be read as having been checked.",
        ]

    lines += ["", "## By scenario category", "", "| Category | Cases passed |", "|---|---|"]
    for name, bucket in sorted(data["by_category"].items()):
        lines.append(f"| {name.replace('_', ' ')} | {bucket['passed']}/{bucket['total']} |")

    failures = [c for c in data["cases"] if not c["task_success"]]
    lines += ["", f"## Failures ({len(failures)})", ""]
    if not failures:
        lines.append("None.")
    for case in failures:
        lines.append(f"### `{case['id']}` — {case['description'] or case['category']}")
        for turn in case["turns"]:
            bad = [c for c in turn["checks"] if c["passed"] is False]
            if not bad:
                continue
            lines.append(f"- Turn {turn['index']}: “{turn['user']}”")
            for check in bad:
                lines.append(f"  - **{check['dimension']}** — {check['detail']}")
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--only", default="", help="regex over case ids")
    parser.add_argument("--category", default="", help="one scenario category")
    parser.add_argument("--json", type=Path, default=None, help="write the raw result here")
    parser.add_argument("--out", type=Path, default=None, help="write the rendered report here")
    args = parser.parse_args(argv)

    data = asyncio.run(run(args.dataset, only=args.only, category=args.category))
    report = render(data)
    print(report)

    if args.json or args.out:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")

    # Non-zero when anything failed, so this is usable as a gate.
    return 1 if any(not c["task_success"] for c in data["cases"]) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
