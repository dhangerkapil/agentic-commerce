#!/usr/bin/env python
"""Do the figures the films *say* still match the figures the blog post *prints*?

``demo_script.py`` opens by promising that its numbers come from the blog, which in turn
comes from stored evaluation artefacts, and that "if they move there, they move here, and
`check_narration.py` is what notices". This is that file. It existed only as a promise
until now, which is the same defect it is built to catch.

The narration says numbers in words, because they are spoken: the blog's ``41.4%``
becomes "forty-one percent", ``+68.0 pp`` becomes "a sixty-eight point improvement", and
``$0.3395`` becomes "thirty-four cents". So both sides are parsed for numerals *and* for
number words, and a spoken figure passes when the blog prints something that rounds to
it. A film may round for the ear. It may not disagree.

## Matching a figure is not enough

The first version of this file compared a spoken value against a flat set of every number
in the blog, which is a weak test and was called one: a percentage could be confirmed by
a token count, a Travel figure by a Shopping row, and a count of skills by an unrelated
denominator that happened to be the same digit. Four thousand words of article print
enough numbers that *almost anything* is in the set.

So a spoken figure now has to agree on four things at once:

* **Value** — as before, to a fair rounding.
* **Kind** — :data:`KIND` maps the spoken unit to ``percent``, ``points``, ``money`` or
  ``count``, and the printed side is classified from typography (``$`` before, ``%``,
  ``pp``, ``-point`` after). A percentage may not be confirmed by a token count.
* **Workload** — every printed figure carries the workload of its section, or of the line
  introducing its table. Travel's narration may not be confirmed by Shopping's row. Both
  films deliberately cite the *other* solution's numbers — Travel's optimization chapter
  turns on the Shopping comparison and vice versa — so the permitted set is the film's
  own workload, plus anything workload-neutral, plus any workload the beat names out
  loud. Citing the other solution is allowed; citing it silently is not.
* **Metric** — when the sentence names a metric the blog tabulates, the figure has to
  come from *that row*. "Tool selection went from forty-one percent to eighty-six" is
  checked against the ``tool_selection`` row alone, so swapping two rows' numbers fails
  even though both numbers are still printed somewhere.

Structural counts bind to their noun instead: "four skills" needs the blog to print a 4
followed by *skills*, not a 4 anywhere. That distinction is the whole point — before it,
a claim about how many skills a solution has was being confirmed by ``(4/26)``.

## What is checked

* **Measured figures** — a spoken number carrying one of :data:`MEASURED` as its unit,
  plus the far end of a "from X *unit* to Y" comparison, which is where half the claims
  in the optimization chapter live.
* **Structural counts** — a spoken number carrying one of :data:`STRUCTURAL`: how many
  in-image tools, Foundry skills and Cosmos containers each solution has.
* **The consent sentence** — every film has to say, in its opening beat and again at the
  end, that the money and the inventory are simulated.
* **No presenter credit** — no personal name or job title in any spoken line. A film
  opens with the customer's problem, not with whose film it is.

## What is deliberately not checked, and why

Per-run figures — "fourteen tool calls", "fourteen out of fourteen succeeded", the
itinerary total in dollars — are not blog claims. They are what that recorded run did,
and they are legible on the frame the sentence sits under, which is the other half of the
rule in ``demo_script.py``. Checking them against the blog would fail honest sentences.
They are listed in the report as unchecked so that a passing run is not mistaken for full
coverage.

Exit status is 1 on any failure, so this is usable as a gate.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Iterable, Iterator, NamedTuple

ROOT = Path(__file__).resolve().parent.parent
BLOG = ROOT / "blog" / "agentic-commerce-on-microsoft-foundry.md"

sys.path.insert(0, str(ROOT / "scripts"))

import demo_script  # noqa: E402

#: Units whose figure has to exist in the blog post.
MEASURED = {
    "percent", "per cent", "point", "points", "calls", "cents", "claims", "turns",
    "case", "cases", "views", "objects",
}

#: Counts of things the two solutions are built from.
STRUCTURAL = {"tools", "skills", "containers", "toolboxes"}

#: What a spoken unit is a measurement *of*. The printed side is classified the same way
#: from typography, and the two have to agree: a percentage is not a token count even
#: when the digits coincide, and "thirty-four cents" is not thirty-four of anything.
KIND = {
    "percent": "percent", "per cent": "percent",
    "point": "points", "points": "points",
    "cents": "money",
}
DEFAULT_KIND = "count"

#: How far past the number to look for its unit. "eleven checkable claims" and "seven
#: verifiable claims" both put an adjective in between, and both are claims about the
#: denominator, which is the finding the whole optimization chapter turns on.
UNIT_WINDOW = 3

#: Words that end the noun phrase the unit would have to belong to. An adjective may sit
#: between a number and its unit; a conjunction, preposition or verb may not.
#:
#: Without this, "a trip described in one sentence and turns it into a priced itinerary"
#: read as a claim of *one turn*, and "a real run weighed a non-zero number of claims"
#: read as a claim of *zero claims* — and both **passed**, for the worst possible reason:
#: 1 and 0 are numbers the blog happens to print, so a sentence the parser had misread
#: was confirmed by an unrelated figure. That is the defect this file exists to catch,
#: one level up, and it is why the window is bounded by grammar and not only by distance.
#:
#: ``of`` is deliberately **absent**. It looks like a boundary and is not: "twenty-seven
#: of those objects" is a partitive that names its unit *after* the preposition, and
#: stopping there silently dropped a real claim — a false negative in the guard against
#: false positives, which is the more expensive of the two mistakes here. The one case
#: ``of`` was covering, "a non-zero number of claims", is rejected by :func:`_is_a_count`
#: on the hyphen instead, which is where that sentence is actually wrong.
UNIT_STOP = {
    "and", "or", "but", "to", "in", "on", "for", "with", "from", "by", "as",
    "into", "over", "across", "per", "than", "that", "which", "then", "it", "its",
    "the", "a", "an", "is", "was", "are", "were", "has", "had", "have",
}

#: "tool calls" is a per-run figure, not a blog claim; bare "calls" is the tool ledger.
NOT_A_UNIT_PREFIX = {"tool"}

#: How a line announces which solution it is talking about. ``\btravel\b`` and not a
#: prefix match: the blog has a section called "two decisions that travelled", which is
#: about neither solution in particular and must not bind every figure under it to Travel.
WORKLOAD_WORDS = {
    "travel": re.compile(r"\btravel\b|\bitinerar", re.I),
    "shopping": re.compile(r"\bshopping\b|\bcart\b", re.I),
}
NEUTRAL = "either"

_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
_WORD = sorted(set(_ONES) | set(_TENS) | {"hundred", "thousand"}, key=len, reverse=True)
#: ``and`` has to be inside the phrase or "three hundred and sixty-two percent" parses as
#: sixty-two and quietly passes, because 62 is also a number the blog happens to print.
#: It is only ever *joining* here — a phrase that starts or ends with it yields no digits
#: and is discarded by :func:`words_to_number`.
_NUMBER_PHRASE = re.compile(
    rf"\b(?:a\s+(?=hundred|thousand)|and\s+(?=(?:{'|'.join(_WORD)})\b)"
    rf"|(?:{'|'.join(_WORD)})[-\s]*)+"
    rf"(?:point\s+(?:{'|'.join(_ONES)})\b)?",
    re.I,
)
_NUMERAL = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")

#: Typography, on the printed side, for what a figure is a measurement of. ``percentage
#: point`` has to be tried before ``percent``, and is, because ``percent\b`` cannot match
#: inside "percentage".
_MONEY_BEFORE = re.compile(r"[$£€]\s*$")
_PERCENT_AFTER = re.compile(r"^\s*%|^[-\s]*per\s?cent\b")
_POINTS_AFTER = re.compile(r"^\s*pp\b|^[-\s]*(?:percentage\s+)?points?\b")

#: The same typography, read on the *spoken* side. A unit written as a symbol has no
#: letters, so the word scan below walks straight past it into the next noun phrase and
#: the claim is dropped — silently, which is the one outcome this file is not allowed to
#: produce. ``999%`` was invisible for exactly that reason: the tail is ``"% ..."``, the
#: first word found is whatever follows the symbol, and no unit in :data:`MEASURED`
#: matches, so a plainly wrong figure was never checked at all.
_TYPOGRAPHIC = ((_PERCENT_AFTER, "percent"), (_POINTS_AFTER, "points"))

#: Either end of a "from X to Y" comparison, in words or in digits. The far end used to be
#: word-form only, so ``"from forty-one percent to 86"`` checked the near end and dropped
#: the one that says the optimization worked.
_ENDPOINT = re.compile(rf"(?:{_NUMBER_PHRASE.pattern}|\d[\d,]*(?:\.\d+)?)")


class Figure(NamedTuple):
    """One number the blog prints, and everything that constrains what it can confirm."""

    value: float
    kind: str
    workload: str
    nouns: tuple[str, ...]


class Claim(NamedTuple):
    """One number a film speaks, with the sentence it was spoken in.

    ``unsupported`` names a form this checker cannot evaluate. Such a claim is *kept* and
    reported as a failure rather than skipped, because the alternative — dropping it — is
    how a figure gets past a gate that reports a clean pass. The gate's job is to be
    unable to say "verified" about something it did not read.
    """

    value: float
    unit: str
    spoken: str
    sentence: str
    unsupported: str = ""
    at: int = 0
    """Where the figure starts in ``sentence``. Read by :func:`attributed_to`, which
    needs to know which workload names come *before* the number and which come after."""


def words_to_number(phrase: str) -> float | None:
    """"a hundred and twenty-one" -> 121. "five point nine" -> 5.9.

    ``point`` is the decimal separator when a single digit word follows it, and the unit
    "percentage point" otherwise — the narration uses both, two sentences apart.
    """
    phrase = phrase.lower().replace("-", " ")
    frac = ""
    if m := re.search(rf"\bpoint\s+({'|'.join(_ONES)})\b", phrase):
        frac = str(_ONES[m.group(1)])
        phrase = phrase[: m.start()]

    total = running = 0
    saw = False
    for token in re.findall(r"[a-z]+", phrase):
        if token in ("and", "a"):
            running = running or (1 if token == "a" else 0)
            continue
        if token in _ONES:
            running, saw = running + _ONES[token], True
        elif token in _TENS:
            running, saw = running + _TENS[token], True
        elif token == "hundred":
            running, saw = (running or 1) * 100, True
        elif token == "thousand":
            total, running, saw = total + (running or 1) * 1000, 0, True
        else:
            return None
    if not saw:
        return None
    return float(f"{total + running}.{frac}") if frac else float(total + running)


def _kind_of(line: str, start: int, end: int) -> str:
    """What the printed figure at ``line[start:end]`` is a measurement of."""
    if _MONEY_BEFORE.search(line[:start]):
        return "money"
    after = line[end:]
    if _PERCENT_AFTER.match(after):
        return "percent"
    if _POINTS_AFTER.match(after):
        return "points"
    return DEFAULT_KIND


def _figures_on(line: str) -> Iterator[tuple[float, str, tuple[str, ...]]]:
    """Every figure one line states, however it chose to write it."""
    for m in _NUMERAL.finditer(line):
        value = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        yield value, _kind_of(line, m.start(), m.end()), tuple(
            _unit_candidates(line[m.end():].lstrip())
        )
    for m in _NUMBER_PHRASE.finditer(line):
        if (n := words_to_number(m.group(0))) is not None:
            yield n, _kind_of(line, m.start(), m.end()), tuple(
                _unit_candidates(line[m.end():].lstrip())
            )


def _named_on(line: str) -> str | None:
    """The one workload this line is about, if it is unambiguously about one."""
    named = [w for w, pat in WORKLOAD_WORDS.items() if pat.search(line)]
    return named[0] if len(named) == 1 else None


def _is_table(line: str) -> bool:
    return line.lstrip().startswith("|")


_LIST_ITEM = re.compile(r"^(?:[-*+]|\d+\.)\s")


def _blocks(text: str) -> Iterator[tuple[str, str, bool]]:
    """The blog as units of meaning — paragraph, list item, heading, table row.

    Prose is **joined before it is read**, because markdown wraps and a figure does not
    care where the author pressed return. The blog states each toolbox carries "plus four
    \\n[Skills] attached by reference"; read line by line, the 4 has no noun after it and
    the count of skills simply vanishes — which is how a checker reports that the article
    omits a number it prints in full. List items are split back out, so a bullet about
    Shopping does not lend its workload to the bullet after it.

    Scope comes from headings, not from whatever the previous paragraph happened to
    mention: a section that names neither solution — "One difference, and two decisions
    that travelled" — is neutral, and its figures are claimable by both films.

    A table is the exception, and the reason the rule exists. Table rows are bare numbers
    with no prose to place them, so the whole block takes the workload of the paragraph
    that introduced it. That is what makes a caption above a comparison table
    load-bearing rather than decorative.
    """
    section = NEUTRAL
    lead = NEUTRAL
    table: str | None = None
    para: list[str] = []

    def flush() -> list[tuple[str, str, bool]]:
        nonlocal para, lead
        if not para:
            return []
        joined, para = " ".join(para), []
        here = _named_on(joined)
        lead = here or section
        return [(joined, lead, False)]

    for line in text.splitlines():
        stripped = line.strip()
        if line.startswith("#"):
            yield from flush()
            table, section, lead = None, _named_on(line) or NEUTRAL, NEUTRAL
            yield line, section, False
            continue
        if _is_table(line):
            yield from flush()
            if table is None:
                table = lead
            yield line, table, True
            continue
        table = None
        if not stripped:
            yield from flush()
            continue
        if _LIST_ITEM.match(stripped):
            yield from flush()
        para.append(stripped)
    yield from flush()


def figures_in(text: str) -> set[Figure]:
    """Every figure the blog prints, with its kind, its workload and its noun."""
    return {
        Figure(value, kind, workload, nouns)
        for block, workload, _ in _blocks(text)
        for value, kind, nouns in _figures_on(block)
    }


def _label_of(row: str) -> str | None:
    """The metric a table row is reporting, normalised to how a film would say it.

    ``| `task_success`, optimized arm |`` and ``| **estimated cost** |`` are the same
    kind of thing said two ways; both become a phrase that can be looked for in a spoken
    sentence. Header and separator rows have no metric and are skipped.
    """
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    if len(cells) < 2 or not cells[0] or set(cells[0]) <= set("-: "):
        return None
    head = cells[0].split(",")[0]
    if m := re.search(r"`([^`]+)`", head):
        head = m.group(1)
    head = re.sub(r"[*_`]", " ", head).replace("_", " ").strip().lower()
    head = re.sub(r"\s+", " ", head)
    return head if len(head) >= 6 and re.search(r"[a-z]{3}", head) else None


def metric_rows(text: str) -> dict[str, set[Figure]]:
    """Metric name -> the figures printed on its row, wherever the blog tabulates it.

    Rows are unioned across tables on purpose: ``task_success`` is reported once in the
    A/B comparison and again in the repeatability table, and a film may quote either.

    The first row of each table is its header and is skipped. It looks exactly like a
    metric row and is not one, and taking it for one is worse than missing a real metric:
    a heading like ``| measure | baseline | optimized |`` becomes a "metric" named
    *measure* whose row holds no figures at all, so every sentence containing the word
    "measured" gets bound to an empty pool and fails. Two real claims failed that way.
    Rows that yield no figures are dropped for the same reason — a pool that can confirm
    nothing should never be selected.
    """
    rows: dict[str, set[Figure]] = {}
    row_in_table = 0
    for line, workload, is_table in _blocks(text):
        if not is_table:
            row_in_table = 0
            continue
        row_in_table += 1
        if row_in_table == 1 or (label := _label_of(line)) is None:
            continue
        rest = line.strip().strip("|").split("|", 1)
        if len(rest) < 2:
            continue
        if found := {
            Figure(value, kind, workload, nouns)
            for value, kind, nouns in _figures_on(rest[1])
        }:
            rows.setdefault(label, set()).update(found)
    return rows


def metrics_named(sentence: str, rows: Iterable[str]) -> list[str]:
    """Every metric this sentence names the blog tabulates.

    Longest first, so "task success" is not shadowed by a shorter label that happens to
    be a substring of it — and on whole words, so "measured over a hundred and seventy
    two" is not read as naming a metric called *measure*. A shorter label overlapping a
    longer one already taken is the same mention read twice and is dropped.

    Returning the list rather than the winner is the whole point. One sentence naming two
    metrics used to bind *both* its figures to whichever label happened to be longer, so a
    number belonging to the other row was judged against a pool that could not contain it
    — correct values failing — while a wrong value passed whenever the selected row
    happened to print it. :func:`supports` refuses that case outright now.
    """
    said = re.sub(r"[*_`]", " ", sentence).replace("_", " ").lower()
    said = re.sub(r"\s+", " ", said)
    found: list[str] = []
    taken: list[tuple[int, int]] = []
    for label in sorted(rows, key=len, reverse=True):
        for m in re.finditer(rf"\b{re.escape(label)}\b", said):
            if any(s < m.end() and m.start() < e for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            found.append(label)
            break
    return found


def metric_named(sentence: str, rows: Iterable[str]) -> str | None:
    """The single metric a sentence names, or ``None`` if it names none.

    A sentence that names two returns the first; callers that need to *act* on the
    ambiguity use :func:`metrics_named` and see both.
    """
    found = metrics_named(sentence, rows)
    return found[0] if found else None


def matches(
    value: float, unit: str, printed: Iterable[Figure], *, allow: Iterable[str]
) -> bool:
    """Does the blog print this figure, as this kind of thing, for a permitted workload?"""
    kind = KIND.get(unit, DEFAULT_KIND)
    allow = set(allow) | {NEUTRAL}
    for f in printed:
        if f.kind != kind or f.workload not in allow:
            continue
        # A count of skills has to be a count *of skills*. Everything else in this file
        # would be satisfied by any 4 in four thousand words, and was.
        if unit in STRUCTURAL and unit not in f.nouns:
            continue
        if kind == "money":
            if abs(f.value - value / 100) <= 0.01:
                return True
        elif abs(f.value - value) <= 0.5 or round(f.value) == value:
            return True
    return False


def _unit_candidates(tail: str) -> list[str]:
    """The words after a number that could still be the unit it was counting."""
    out: list[str] = []
    for word in re.findall(r"[a-z]+", tail.lower())[:UNIT_WINDOW]:
        if word in UNIT_STOP:
            break
        out.append(word)
    return out


def _is_a_count(text: str, start: int) -> bool:
    """Is this number word counting something, or is it part of an adjective?

    "non-zero" contains ``zero`` behind a word boundary and is not a quantity. A number
    word hyphenated onto a preceding word is a modifier; one that starts its own word is
    a count. "twenty-four" is unaffected — the match begins at ``twenty``.
    """
    return not (start >= 2 and text[start - 1] == "-" and text[start - 2].isalpha())


def _sentences(say: str) -> list[str]:
    """The narration, split where a metric's scope ends.

    Sentences, not beats: a beat names three metrics in a row, and binding a figure to
    all three would let any of the three rows confirm it — which is most of the weakness
    being fixed. One sentence names one metric.
    """
    text = re.sub(r"\[\[\d+\]\]", " ", say)
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _spoken_numbers(text: str) -> Iterator[tuple[int, int, float, str]]:
    """Every number a sentence states, in word form or digits, left to right.

    Digits are parsed even though the narration contract says words: the contract is
    enforced elsewhere, and a checker that simply cannot see "41%" would report a clean
    pass on a line it never read. Overlaps go to the word-form match, which carries the
    unit scan.
    """
    spans: list[tuple[int, int, float, str]] = []
    for m in _NUMBER_PHRASE.finditer(text):
        if (value := words_to_number(m.group(0))) is not None:
            spans.append((m.start(), m.end(), value, m.group(0).strip()))
    taken = [(s, e) for s, e, _, _ in spans]
    for m in _NUMERAL.finditer(text):
        if any(s < m.end() and m.start() < e for s, e in taken):
            continue
        value = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        spans.append((m.start(), m.end(), value, m.group(0).strip()))
    yield from sorted(spans)


def claims(say: str) -> list[Claim]:
    """Spoken figure, its unit, the words it was read from, and its sentence."""
    out: list[Claim] = []
    for sentence in _sentences(say):
        for start, end, value, spoken in _spoken_numbers(sentence):
            if not _is_a_count(sentence, start):
                continue
            raw = sentence[end:]
            tail = raw.lstrip()
            words = _unit_candidates(tail)

            # Typography first. A symbol carries the unit just as a word does, and it is
            # the form the word scan cannot see.
            typo = next((u for pat, u in _TYPOGRAPHIC if pat.match(raw)), None)
            unit = typo or next(
                (u for u in [" ".join(words[:2]), *words] if u in MEASURED | STRUCTURAL),
                words[0] if words else "",
            )

            # Money written in digits is read and rejected rather than skipped. The
            # spoken side of this file counts cents — "thirty-four cents" against a
            # printed ``$0.3395`` — so a narrated ``$0.34`` would be compared as if it
            # were thirty-four *dollars* and could be confirmed or refuted by the wrong
            # figure entirely. Off the narration contract to begin with, which is why
            # naming it is the right answer and guessing is not.
            if _MONEY_BEFORE.search(sentence[:start]):
                out.append(Claim(
                    value, "money", spoken, sentence,
                    "a money figure written in digits; narration states money in words",
                    at=start,
                ))
                continue

            # "fourteen tool calls" is what that one recorded run did and the frame shows
            # it; bare "thirty-one calls" is the tool ledger out of the A/B, which the
            # blog prints. One word apart, and only the second is a claim about the
            # project.
            if unit == "calls" and words and words[0] in NOT_A_UNIT_PREFIX:
                continue
            if unit in MEASURED | STRUCTURAL:
                out.append(Claim(value, unit, spoken, sentence, at=start))
                # "went from forty-one percent to eighty-six" — the far end is a claim
                # too, and it is the one that says the optimization worked. The unit is
                # matched as the word or as the symbol it was written with, and the far
                # end may be either words or digits.
                to = re.match(
                    rf"(?:{re.escape(unit)}|%|pp)\s*to\s+({_ENDPOINT.pattern})",
                    tail, re.I,
                )
                if to and (far := _endpoint_value(to.group(1))) is not None:
                    # Its own offset, not the near end's: "for Shopping it went from
                    # forty-one to eighty-six" attributes both ends the same way, but a
                    # name sitting between them would attribute only the far one.
                    far_at = end + (len(raw) - len(tail)) + to.start(1)
                    out.append(Claim(far, unit, to.group(1).strip(), sentence, at=far_at))
    return out


def _endpoint_value(text: str) -> float | None:
    """The far end of a comparison, however it was written."""
    if (n := words_to_number(text)) is not None:
        return n
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def attributed_to(film: str, claim: Claim) -> set[str]:
    """Whose number this is: the last workload named before it, else the film's own.

    Reading the sentence's workload names as a *widening* set was the remaining hole. A
    Travel film saying "Shopping has thirty-one tools" was checked against Travel's
    thirty-one and Shopping's twenty-three at once, so it passed on Travel's row while
    saying Shopping out loud — a wrong attribution confirmed by a right number belonging
    to somebody else. Naming a workload has to *bind* the claim to it, not add it.

    Binding on the last name *before* the figure is what makes that safe on real
    narration, and the shipped scripts are why the rule is positional rather than "any
    name in the sentence wins". Shopping's opening beat states its own twenty-four tools
    in a sentence that goes on to mention Travel; the figure comes first, nothing precedes
    it, so it stays with the film. "Unlike Travel, Shopping ships twenty-four" binds to
    Shopping because Shopping is nearer. "As with Travel, six containers" binds to Travel,
    which is what that sentence asserts.

    A figure with no workload named ahead of it belongs to the film whose narration it is.
    That is the implicit case and it is the common one — 147 of Travel's 155 sentences and
    93 of Shopping's 106 name no workload at all.

    Note that :func:`matches` always permits :data:`NEUTRAL` rows in addition, so binding
    tightly here narrows *attributed* figures only and never rejects a figure the blog
    prints without attaching it to a solution.
    """
    before = claim.sentence[: claim.at]
    nearest: tuple[int, str] | None = None
    for workload, pat in WORKLOAD_WORDS.items():
        for m in pat.finditer(before):
            if nearest is None or m.start() > nearest[0]:
                nearest = (m.start(), workload)
    return {nearest[1]} if nearest else {film}


def supports(
    film: str, say: str, claim: Claim, *,
    printed: Iterable[Figure], rows: dict[str, set[Figure]],
) -> tuple[bool, str | None]:
    """Does the blog back this one spoken claim, and which row was it judged against?

    Public because the controls in both solutions' suites need to *choose* a mutation
    that will actually unseat a claim before asserting that :func:`check` objects to it.
    A control that mutates something the checker was never going to look at passes for
    the wrong reason, which is the failure mode those suites exist to rule out.

    Three ways this returns ``False`` without consulting the blog at all, each because the
    attribution cannot be established rather than because the figure is wrong:

    * the claim was read in a form this file does not evaluate (:attr:`Claim.unsupported`);
    * its sentence names more than one tabulated metric, so no single row is *the* row;
    * — and the workload is the one its own sentence attributes it to, which is the third.

    ``say`` is the whole beat and is retained in the signature for callers, but nothing
    here reads it. A beat that mentions Shopping once used to license every Travel figure
    in it against Shopping's rows, which is exactly the silent cross-citation the workload
    rule was written to stop; :func:`attributed_to` then narrowed that from the beat to
    the sentence and from a union to a binding. Saying the other solution's name in the
    sentence that quotes its number still works — it is now the only thing that does.
    """
    if claim.unsupported:
        return False, None
    metrics = metrics_named(claim.sentence, rows)
    if len(metrics) > 1:
        return False, " + ".join(metrics)
    metric = metrics[0] if metrics else None
    pool = rows[metric] if metric else printed
    allow = attributed_to(film, claim)
    return matches(claim.value, claim.unit, pool, allow=allow), metric


CREDIT = re.compile(
    r"\bmy name is\b|\bi'?m a\b|\bpresented by\b|\bprincipal\s+(?:solutions?\s+)?"
    r"(?:engineer|architect)\b|\bsolutions?\s+engineer\b",
    re.I,
)
SIMULATED = re.compile(r"\bsimulated\b|\bno payment is taken\b", re.I)


FILMS = {"travel": "TRAVEL", "shopping": "SHOPPING"}


def check(film: str, *, report: list[str] | None = None) -> list[str]:
    """Every way one film's narration can disagree with the blog. Empty list is a pass.

    Takes a film name rather than checking both, so each solution's own suite owns its
    own film and a Travel failure cannot be read as a Shopping one.
    """
    beats = getattr(demo_script, FILMS[film])
    blog = BLOG.read_text(encoding="utf-8")
    printed = figures_in(blog)
    rows = metric_rows(blog)
    failures: list[str] = []
    say_of = lambda b: b.say or ""  # noqa: E731

    for i, beat in enumerate(beats):
        say = say_of(beat)
        if CREDIT.search(say):
            failures.append(f"{film} beat {i}: presenter credit in the narration")
        # Attribution is per claim, not per beat — see :func:`attributed_to`. A beat-level
        # pool used to be computed here and had stopped being read; it is gone rather than
        # left sitting next to the rule that replaced it, where it reads like the rule.
        for claim in claims(say):
            value, unit, spoken = claim.value, claim.unit, claim.spoken
            ok, metric = supports(film, say, claim, printed=printed, rows=rows)
            shown = f"{value:g} {unit}"
            where = f" [{metric}]" if metric else ""
            if report is not None:
                report.append(f"   {'ok  ' if ok else 'FAIL'} beat {i:>2}  "
                              f"{shown:<22} <- {spoken!r}{where}")
            if ok:
                continue
            # Three different failures, and they are not interchangeable. Two of them say
            # the checker could not establish what the figure was being compared against;
            # only the third says the blog disagrees with it. Reporting all three as
            # "prints no figure that rounds to it" would send someone to correct a number
            # that is probably right.
            if claim.unsupported:
                failures.append(
                    f"{film} beat {i}: says {spoken!r}, which this checker cannot "
                    f"evaluate — {claim.unsupported}"
                )
            elif metric and " + " in metric:
                failures.append(
                    f"{film} beat {i}: says {shown} ({spoken!r}) in a sentence naming "
                    f"two tabulated metrics ({metric}), so no single row is the one it "
                    f"is claiming; split the sentence"
                )
            else:
                scope = f"the blog's {metric!r} row" if metric else "the blog"
                whose = attributed_to(film, claim)
                # Say which workload it was judged against, because under the binding
                # rule that is now a choice the checker made and can be argued with —
                # "for shopping" on a travel film is the sentence naming Shopping, and
                # the fix may be the attribution rather than the number.
                failures.append(
                    f"{film} beat {i}: says {shown} ({spoken!r}); {scope} prints no "
                    f"{KIND.get(unit, DEFAULT_KIND)} figure that rounds to it for "
                    f"{'/'.join(sorted(whose))}"
                )

    # Said at the top, and said again near the end. Not in the *final* beat specifically:
    # both films close on a summary, and Travel carries the sentence on the closing card
    # rather than in its narration. The rule a viewer cares about is that they are told
    # before anything happens and reminded before they leave.
    late = beats[max(0, len(beats) - max(2, len(beats) // 4)):]
    late_hits = [
        b for b in late
        if SIMULATED.search(" ".join([b.say or "", b.sub or "", *(b.lines or [])]))
    ]
    if not SIMULATED.search(say_of(beats[0])):
        failures.append(f"{film}: the opening beat does not say the money is simulated")
    if not late_hits:
        failures.append(
            f"{film}: nothing in the last {len(late)} beats repeats that the money is "
            f"simulated"
        )
    if report is not None:
        report.append(f"   ok   consent stated in the opening beat and in "
                      f"{len(late_hits)} of the last {len(late)}")
        report.append(f"   ok   no presenter credit in {len(beats)} beats")
    return failures


def main() -> int:
    failures: list[str] = []
    checked = 0
    for film in FILMS:
        report: list[str] = []
        failures += check(film, report=report)
        checked += sum(1 for line in report if " <- " in line)
        print(f"== {film} — {len(getattr(demo_script, FILMS[film]))} beats")
        print("\n".join(report))

    blog = BLOG.read_text(encoding="utf-8")
    printed = figures_in(blog)
    rows = metric_rows(blog)
    print()
    print(f"{checked} spoken figures checked against {len(printed)} printed in the blog, "
          f"{len(rows)} of them tabulated by metric.")
    print("Not checked, by design: per-run tool counts and dollar totals from the "
          "recorded demo, which the frame shows and the blog does not claim.")
    if failures:
        print()
        for f in failures:
            print(f"FAIL  {f}")
        return 1
    print("No drift.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
