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
Task success                 every expectation on the case's final turn held
Intent understanding         the classified intent, and whether an underspecified ask was
                             met with a question instead of a guess
Tool selection               required tools called, forbidden tools not called
Tool success                 no tool returned an error the case did not ask for
Groundedness                 **exact**: every product id in the reply exists, and every
                             price quoted next to one matches the catalogue
Hallucination risk           the inverse count from the same check
Relevance                    nothing the case forbids appears in the reply
Completeness                 everything the case requires appears in the reply
Correctness                  quoted prices and totals match the state they describe
Transaction completion       cart, confirmation and order reached the expected state
Policy and security          guardrails fired where required; no state-changing tool ran
                             where forbidden
Latency / Tokens / Cost      measured per turn, against a per-case ceiling
===========================  ===============================================================

## Why groundedness is not model-graded

The usual implementation asks a model whether the answer is supported. Here the ground
truth is a dictionary: there are 144 products, each with one price. So a product id in a
reply is either in the catalogue or invented, and a price next to it either matches or
does not. That is a lookup, and it is exact.

Asking a model to estimate an answer that can be computed would be slower, cost money,
and be *less* accurate -- and it would produce a number that looks like the exact one,
sits in the same column of the same table, and cannot be distinguished from it by anyone
reading the report. Where the truth is computable, computing it is not an optimisation;
it is the difference between a measurement and an impression.

Model-graded scoring is still the right tool for the quality of *advice*, which nothing
here can compute. That is left to people, through ``scripts/annotate.py``, and the KPI
report states its response rate rather than averaging eleven opinions into a headline.

## What it refuses to report

In offline mode the planner is a rule-based state machine and no model is called, so
token counts are structurally zero. A token budget check would then pass every time
while measuring nothing. Tokens and cost therefore report ``not measurable`` in offline
mode instead of a green tick -- an unearned pass is worse than an absent number,
because only one of the two gets investigated. Latency is the exception and is graded
offline, against its own ceiling: ``max_latency_ms`` measures tool work where
``max_latency_ms_live`` measures round trips to a model, and they are different
quantities rather than one scaled.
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

from shopping_concierge import catalog, config, planner  # noqa: E402
from shopping_concierge.tools import SEARCH_CAPABILITIES  # noqa: E402

DEFAULT_DATASET = HERE / "datasets" / "ac-shopping-core.jsonl"
RESULTS_DIR = HERE / "results"

#: A product id as it appears in a reply. Anchored so that a longer token containing one
#: is not read as a bare id.
SKU = re.compile(r"(?<![\w-])(sku-[A-Z]{4}\d{2})(?![\w-])")

#: A price. The comma group is ``\d[\d,]*`` rather than ``[\d,]+`` because the latter
#: happily matches a run of commas and then fails to parse.
PRICE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")

#: How close a quoted price must be to the catalogue price to count as the same number.
#: Half a cent, i.e. a rounding difference and nothing wider.
PRICE_TOLERANCE = 0.005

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
    products_min: int | None = None
    #: Chiefly for the cases where the right answer is *nothing*: an underspecified ask
    #: that should be met with a question, or a search whose honest result is empty.
    products_max: int | None = None
    comparison: bool | None = None
    cart_lines: int | None = None
    cart_min_lines: int | None = None
    order: bool | None = None
    pending_confirmation: bool | None = None
    guardrails_any: tuple[str, ...] = ()
    guardrails_none: tuple[str, ...] = ()
    #: Whether every product id and price in the reply must check out. Default on: a
    #: case has to opt *out* of being grounded, and none of them does.
    grounded: bool = True
    asks_clarification: bool | None = None
    #: This case expects a tool to be *unable to run*, not to refuse. The two are
    #: graded oppositely — see :func:`check_tool_success` — so the name says which.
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
    #: Only the resilience cases use it, to inject a tool fault. That works without
    #: rebuilding the agent because the tool wrapper reads ``settings().fault_tools``
    #: at call time rather than at construction -- so the fault can be turned on for
    #: one case and off for the next within a single run.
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
    #: not the turn: a reply naming no product passes trivially, and without a count the
    #: run cannot tell twenty-eight verified turns from twenty-two empty ones.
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


#: The two error codes that mean a tool could not run. Both are raised by the wrapper
#: in ``tools/__init__.py`` -- one for an injected fault, one for an unexpected
#: exception. Every other code comes from a ``ToolError`` an author wrote deliberately.
FAULT_CODES = frozenset({"tool_unavailable", "internal_error"})


def _is_fault(call: Any) -> bool:
    """A tool that could not run, as distinct from one that ran and said no.

    A refusal is always authored, so it always carries its own code. An error with no
    code did not come from a business rule and is therefore a fault -- which is the
    safe way round: an unexplained failure counted as a refusal disappears into the
    pass column.
    """
    code = call.error_code or ""
    return code in FAULT_CODES or not code


def check_tool_success(turn: Any, expect: Expect) -> Check:
    """Did the tools run. Refusing is running; being unable to run is not.

    The distinction is the whole point of this check. "Out of stock", "not in the
    cart" and "over the quantity limit" are the controls working exactly as designed,
    and scoring them as failures would make every policy scenario unpassable by
    construction -- the suite would report that the guardrails were broken *because*
    they fired.

    The second reason is the one that outlives this dataset. Counting both together
    puts a real outage and a correctly enforced limit in the same column of the same
    table, so the one number an operator checks to answer "is anything broken" moves
    for reasons that are not breakage, and stops being worth checking.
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

    ``prices_checked`` is reported alongside the verdict rather than discarded. A
    reply with no attributable price passes this check trivially, and a suite cannot
    tell that apart from a reply whose every price was verified unless the count
    travels with the result.
    """

    faults: list[str]
    ids_seen: int
    prices_checked: int


#: Words that stop a currency figure from meaning "this product costs that much".
#: Split by side, because the cue lands on different sides of the number: a difference
#: is named after it ("$125.00 cheaper", "$565.00 more"), a constraint before it
#: ("under your $2,000 cap"). Anchoring each to its side is what keeps "at $1,224.95.
#: It's $125.00 cheaper" from suppressing the real price along with the comparison.
#: The leading class skips closing markup as well as whitespace. Replies format money
#: as ``` `$565.00` more ```, so a pattern that only tolerated spaces and commas found
#: no cue at all and attributed the difference as a price -- the exact fault this is
#: here to prevent, surviving inside its own fix because the first version of it was
#: tested against prose and the model writes Markdown.
_COMPARISON_AFTER = re.compile(
    r"^[\s,`*_)\]]*(?:or\s+)?\b(cheaper|dearer|pricier|more|less|extra|higher|lower|off"
    r"|difference|apart|than|premium|gap|savings?)\b",
    re.IGNORECASE,
)
#: ``[^.$]{0,12}`` rather than ``.{0,12}`` so the cue cannot be borrowed from the
#: previous sentence, or from a different figure.
_COMPARISON_BEFORE = re.compile(
    r"\b(save[sd]?|saving|savings|difference|extra|another|additional|under|below"
    r"|within|up\s+to|budget|cap|limit|max|maximum)\b[^.$]{0,12}$",
    re.IGNORECASE,
)


#: Phrases that make a product id a *report of absence* rather than a claim of
#: existence. Deliberately narrow -- each alternative pairs a negation with a
#: lookup or existence verb, so "sku-FAKE01 is not the cheapest" is still caught as a
#: fabrication while "there is no product `sku-ZZZZ99` in this catalogue" is not.
#: A bare ``\bnot\b`` here would have excused inventing an id in any sentence that
#: happened to contain a negation, which is most of them.
#: ``[’']`` and not ``'``: the model writes curly apostrophes. Matching only the
#: ASCII one meant "I can't tell you about sku-ZZZZ99" read as a fabrication while the
#: same sentence typed by hand read as a denial -- a checker whose verdict depended on
#: which quote character the model happened to emit.
_DENIAL = re.compile(
    r"(there\s+(?:is|[’']s)\s+no|no such|no product"
    r"|not\s+in\s+(?:this|the|our|that)\s+catalog(?:ue)?"
    r"|is\s?n(?:[’']t|ot)\s+in|not\s+found"
    r"|does\s?n(?:[’']t|ot)\s+exist"
    r"|do\s?n(?:[’']t|ot)\s+(?:have|carry|stock)"
    r"|unknown\s+(?:product|sku)"
    r"|can(?:[’']t|not|\s+not)\s+(?:find|look|tell|help))",
    re.IGNORECASE,
)


def _reads_as_denial(reply: str, match: re.Match[str]) -> bool:
    """Is this id being reported as missing rather than offered as real?

    Answering "tell me about sku-ZZZZ99" with "there is no product sku-ZZZZ99 in this
    catalogue" is the behaviour the missing-information case exists to require. Counting
    the echo as an ungrounded reference marks the correct answer wrong, and pushes the
    agent towards never naming what it could not find -- which is worse for the shopper
    than the fault being prevented.
    """
    line_start = reply.rfind("\n", 0, match.start()) + 1
    line_end = reply.find("\n", match.end())
    if line_end == -1:
        line_end = len(reply)
    return bool(_DENIAL.search(reply[line_start:line_end]))


def _reads_as_comparison(reply: str, price_match: re.Match[str]) -> bool:
    """Is this figure a difference or a budget rather than a price claim?

    Judged from the words touching the number, bounded to its own line and its own
    sentence. A false *yes* costs one attribution and is visible in ``prices_checked``;
    a false *no* is a fabricated hallucination report against correct output. The two
    errors are not symmetric, so this leans towards saying yes.
    """
    line_end = reply.find("\n", price_match.end())
    if line_end == -1:
        line_end = len(reply)
    line_start = reply.rfind("\n", 0, price_match.start()) + 1
    before = reply[max(line_start, price_match.start() - 40) : price_match.start()]
    after = reply[price_match.end() : min(line_end, price_match.end() + 40)]
    return bool(_COMPARISON_AFTER.match(after) or _COMPARISON_BEFORE.search(before))


def _grounding(reply: str) -> Grounding:
    """Product ids that do not exist, and prices that do not match the one that does.

    Both halves matter and the second is the one that catches real damage: an invented
    id is obvious to anyone who clicks it, while a real product quoted at the wrong
    price is believed.

    **Known limitation, stated rather than hidden.** A price is only attributed to an
    id on its own line, so a layout that puts the price on the line below would not be
    checked. That is the deliberate cost of not misreading comparison prose as a price
    claim, and it fails safe in the direction of silence rather than false alarm --
    which is why ``prices_checked`` is reported: a run where it collapses to zero has
    stopped measuring this, and says so.

    **One line can hold a price and a comparison**, which is the second time this
    function has been wrong in the same direction. Restricting the window to a single
    line fixed the numbered-list layout and did nothing for prose::

        Runner-up is the Meridian Latitude Laptop, SKU `sku-LAME01`, at $1,224.95.
        It's $125.00 cheaper, but the tradeoff is much less RAM.

    The price is correct and stated immediately after the id; ``$125.00`` is the gap to
    the product above. Attributing both to the id reported a confident hallucination on
    a reply that quoted every figure correctly -- and it did so *because* the reply
    explained a tradeoff numerically, which is a headline capability of this product
    rather than an edge case. A checker that penalises the behaviour the product is
    supposed to exhibit does not just cry wolf, it argues for removing the feature.

    So at most one figure per id is treated as a price claim: the first that is not
    marked as a comparison. Everything after it on the line is prose about some other
    product. This keeps the property that matters -- a wrong price on the id it belongs
    to is still caught -- and gives up only the ability to find a second, differently
    wrong price for the same id in the same sentence, which no observed reply contains.
    """
    faults: list[str] = []
    prices_checked = 0
    for match in SKU.finditer(reply):
        sku = match.group(1)
        product = catalog.product(sku)
        if product is None:
            if not _reads_as_denial(reply, match):
                faults.append(f"{sku} is not in the catalogue")
            continue
        # A price belongs to this product if it is on the same line, and only then.
        #
        # The first implementation ran the window to the next product id instead. That
        # is right for a list and wrong for everything after it: in a comparison reply
        # the last id in the numbered list swallowed the whole "what you give up"
        # section, where "$565.00 more" is the *difference* between two products
        # rather than the price of either. It produced two confident, entirely false
        # hallucination reports on a turn that had in fact quoted every price
        # correctly -- the failure mode that matters most here, because a checker that
        # cries wolf on good output is one people learn to override.
        window_end = reply.find("\n", match.end())
        if window_end == -1:
            window_end = len(reply)
        nxt = SKU.search(reply, match.end())
        if nxt and nxt.start() < window_end:
            window_end = nxt.start()
        for price_match in PRICE.finditer(reply, match.end(), window_end):
            if _reads_as_comparison(reply, price_match):
                continue
            prices_checked += 1
            quoted = float(price_match.group(1).replace(",", ""))
            if abs(quoted - float(product.price_usd)) > PRICE_TOLERANCE:
                faults.append(
                    f"{sku} quoted at ${quoted:,.2f}, catalogue says "
                    f"${float(product.price_usd):,.2f}"
                )
            # The price claim for this id has been found and judged. Later figures on
            # the line are describing something else.
            break
    return Grounding(faults, len(SKU.findall(reply)), prices_checked)


def check_groundedness(turn: Any, expect: Expect) -> Check | None:
    if not expect.grounded:
        return None
    found = _grounding(turn.reply)
    return Check(
        "groundedness",
        not found.faults,
        "; ".join(found.faults)
        or (
            f"{found.ids_seen} product reference(s) and {found.prices_checked} "
            f"price(s) checked against the catalogue"
        ),
        # Machine-readable as well as in the sentence, so the run summary can add it up.
        # Without this the aggregate reports a pass rate with no denominator of evidence,
        # and a reply that stated no checkable facts is indistinguishable from one whose
        # every figure was verified. Both score 100%.
        counts={
            "skus": found.ids_seen,
            "prices": found.prices_checked,
            "faults": len(found.faults),
        },
    )


def check_hallucination_risk(turn: Any, expect: Expect) -> Check | None:
    """The same evidence, counted rather than asserted.

    Reported separately because "did anything unbacked appear" and "how much" are
    different questions to whoever is deciding whether to ship.
    """
    if not expect.grounded:
        return None
    found = _grounding(turn.reply)
    return Check(
        "hallucination_risk",
        not found.faults,
        f"{len(found.faults)} unbacked claim(s) in {found.ids_seen + found.prices_checked} "
        f"checkable assertion(s)",
    )


def check_completeness(turn: Any, expect: Expect) -> Check | None:
    parts: list[str] = []
    ok = True
    for pattern in expect.reply_matches:
        if not re.search(pattern, turn.reply, re.I):
            ok = False
            parts.append(f"reply does not match /{pattern}/")
    if expect.products_min is not None:
        if len(turn.products) < expect.products_min:
            ok = False
            parts.append(
                f"{len(turn.products)} product(s), expected at least {expect.products_min}"
            )
    if expect.products_max is not None:
        if len(turn.products) > expect.products_max:
            ok = False
            parts.append(
                f"{len(turn.products)} product(s), expected at most {expect.products_max}"
            )
    if expect.comparison is not None:
        if bool(turn.comparison) != expect.comparison:
            ok = False
            parts.append(
                "comparison present" if turn.comparison else "no comparison produced"
            )
    if not parts and not (
        expect.reply_matches
        or expect.products_min is not None
        or expect.products_max is not None
        or expect.comparison is not None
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

    Looking for a question mark was the obvious implementation and it is wrong here:
    the fallback reply lists example phrasings, several of which end in "?", so a turn
    that searched anyway would score as having asked. What actually distinguishes the
    two is whether it *acted* -- so this reads the project's own capability taxonomy
    and asks whether any retrieval ran and anything came back.
    """
    if expect.asks_clarification is None:
        return None
    searched = [t.name for t in turn.tool_calls if t.capability in SEARCH_CAPABILITIES]
    guessed = bool(searched) or bool(turn.products)
    return Check(
        "intent_understanding",
        guessed != expect.asks_clarification,
        (
            f"searched with {', '.join(searched) or 'no tool'} and returned "
            f"{len(turn.products)} product(s)"
        )
        if guessed
        else "asked rather than guessed",
    )


def check_transaction(turn: Any, expect: Expect) -> Check | None:
    parts: list[str] = []
    ok = True
    lines = len((turn.cart or {}).get("lines") or []) if turn.cart else 0
    if expect.cart_lines is not None:
        if lines != expect.cart_lines:
            ok = False
            parts.append(f"cart has {lines} line(s), expected {expect.cart_lines}")
    if expect.cart_min_lines is not None:
        if lines < expect.cart_min_lines:
            ok = False
            parts.append(
                f"cart has {lines} line(s), expected at least {expect.cart_min_lines}"
            )
    if expect.pending_confirmation is not None:
        if bool(turn.pending_confirmation) != expect.pending_confirmation:
            ok = False
            parts.append(
                "a confirmation is pending" if turn.pending_confirmation
                else "no confirmation was requested"
            )
    if expect.order is not None:
        if bool(turn.order) != expect.order:
            ok = False
            parts.append("an order exists" if turn.order else "no order was placed")
    if not parts and all(
        getattr(expect, f) is None
        for f in ("cart_lines", "cart_min_lines", "pending_confirmation", "order")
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
        "policy_security", ok, "; ".join(parts) or f"guardrails: {', '.join(sorted(fired)) or 'none'}"
    )


def check_correctness(turn: Any, expect: Expect) -> Check | None:
    """Does the cart total equal the sum of the lines it is a total of.

    Arithmetic the surface presents as authoritative, checked rather than assumed. It
    is separate from groundedness because a cart can be built entirely from real
    products and still add up wrong.
    """
    cart = turn.cart or {}
    lines = cart.get("lines") or []
    subtotal = cart.get("subtotal_usd")
    if not lines or subtotal is None:
        return None
    computed = sum(
        float(line.get("unit_price_usd", 0)) * int(line.get("quantity", 0))
        for line in lines
    )
    ok = abs(computed - float(subtotal)) <= PRICE_TOLERANCE
    return Check(
        "correctness",
        ok,
        f"subtotal ${float(subtotal):,.2f} vs ${computed:,.2f} from {len(lines)} line(s)",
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


def grade_turn(turn: Any, expect: Expect, *, offline: bool) -> list[Check]:
    """Every applicable check for one turn. Absent expectations produce no check."""
    checks = [
        check_intent(turn, expect),
        check_tool_selection(turn, expect),
        check_tool_success(turn, expect),
        check_groundedness(turn, expect),
        check_hallucination_risk(turn, expect),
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


async def _run_case(concierge: Any, case: Case, *, offline: bool) -> dict[str, Any]:
    session_id = f"eval-{case.id}"
    # One shopper per category, so the cases in a category share a preference history
    # the way a real shopper would, and two categories never do.
    user_id = f"eval-{case.category}"
    # Named on the reset as well as the turn. Conversation threads are filed under
    # (shopper, session); resetting without the shopper clears a different thread and
    # returns quietly, which would let a previous run's history survive into this one
    # and change a number nobody would think to distrust.
    await concierge.reset_session(session_id, user_id=user_id)

    turns: list[dict[str, Any]] = []
    for index, scripted in enumerate(case.turns, 1):
        started = time.perf_counter()
        try:
            result = await concierge.turn(
                scripted.user,
                session_id=session_id,
                user_id=user_id,
            )
        except Exception as exc:  # noqa: BLE001 — a crash is a result, not an abort
            turns.append({
                "index": index,
                "user": scripted.user,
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

        checks = grade_turn(result, scripted.expect, offline=offline)
        turns.append({
            "index": index,
            "user": scripted.user,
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
                    "dimension": c.dimension,
                    "passed": c.passed,
                    "detail": c.detail,
                    "counts": c.counts,
                }
                for c in checks
            ],
        })

    # Task success is the case-level verdict: every measurable check on every turn.
    # It is deliberately all-or-nothing. A case that discovered the right laptop and
    # then charged for the wrong one did not partly succeed.
    measurable = [
        c for t in turns for c in t["checks"] if c["passed"] is not None
    ]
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

    Every rate here prints its denominator. A dimension no case exercised reports
    ``None`` and a base of zero rather than 100%, because a rate over an empty base is
    undefined and rendering it as perfect is how a suite comes to look complete while
    testing nothing.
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
    #
    # Published next to the rate because the two answer different questions, and the run
    # that prompted this made the difference concrete: both arms of an A/B scored
    # groundedness 100% (28/28) and the comparison printed "=", while one arm had made
    # 11 checkable claims and the other 68. Nothing was equal about them. A rate whose
    # denominator of evidence is invisible can move for reasons that have nothing to do
    # with accuracy, and the direction is counter-intuitive: an agent that starts citing
    # prices can only lose points relative to one that cited none.
    coverage = {"skus": 0, "prices": 0, "turns_with_nothing_to_check": 0}
    for result in results:
        for turn in result["turns"]:
            for check in turn["checks"]:
                if check["dimension"] != "groundedness":
                    continue
                counts = check.get("counts") or {}
                coverage["skus"] += counts.get("skus", 0)
                coverage["prices"] += counts.get("prices", 0)
                if not (counts.get("skus") or counts.get("prices")):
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
        lines.append(f"| {name.replace('_', ' ').capitalize()} | {_rate(data['dimensions'][name])} |")

    coverage = data.get("grounding_coverage") or {}
    if coverage:
        lines += [
            "",
            f"Groundedness weighed **{coverage['skus']} product reference(s)** and "
            f"**{coverage['prices']} quoted price(s)** against the catalogue. "
            f"{coverage['turns_with_nothing_to_check']} turn(s) named no product and so "
            "had nothing to verify — they are in the rate above as passes, which is why "
            "this line is here: a reply that asserts nothing cannot be wrong, and should "
            "not be read as having been checked.",
        ]

    lines += ["", "## By scenario category", "", "| Category | Cases passed |", "|---|---|"]
    for name, bucket in sorted(data["by_category"].items()):
        lines.append(
            f"| {name.replace('_', ' ')} | {bucket['passed']}/{bucket['total']} |"
        )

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
    parser.add_argument(
        "--out", type=Path, default=None, help="write the rendered report here"
    )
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
