"""Does this solution's film still say what the blog post prints?

``scripts/demo_script.py`` opens by saying its numbers come from the blog, "and if they
move there, they move here, and ``check_narration.py`` is what notices". For a long time
that sentence was false in the most embarrassing available way: the file it named did not
exist. It exists now, and this is what makes running it non-optional — a checker nobody
runs is the same defect one step further along.

## Why the film is split across two suites

``check_narration.py`` can check both films in one pass, and does when a person runs it.
A test suite should not: this suite belongs to one solution, is run by that solution's
pipeline, and must not go red because the *other* solution's narration drifted. So the
module-level :data:`FILM` names one film, this file checks only that one, and the sibling
suite owns the other. :func:`check_narration.check` takes a film name for exactly this
reason.

## Why most of the tests deliberately break something

A green checker that has never been made to fail is not evidence. Each rule the checker
enforces gets one test that violates it and asserts the violation is caught *and named*:
a figure moved in the blog, a figure moved in the narration, a presenter credit put back
into a spoken line, and the consent sentence removed from the opening beat. The
mutations are generic — they are derived from whatever the film currently claims rather
than hard-coding a phrase — so re-cutting the film does not quietly turn a control into a
no-op that passes because it no longer mutates anything.

## Why matching the number is not the rule being tested

Four thousand words of article print enough numbers that almost any value is *somewhere*
in it. A checker that only asks "does the blog print this number" therefore passes on
drift it should catch: a percentage confirmed by a token count, a Travel figure confirmed
by a Shopping row, one metric's result confirmed by another metric's, and a count of
skills confirmed by an unrelated denominator that happens to be the same digit. So a
spoken figure has to agree on value, kind, workload and — where the sentence names one —
metric, and there is a control for each binding.

Those four carry a passing twin in the same test: a near-identical sentence that must
still be accepted. A binding that rejects everything would satisfy a failure-only control
while making the checker useless, and that is the more likely way for this to rot.

Nothing here writes to the tree. The blog mutation is written to pytest's ``tmp_path``
and the module's ``BLOG`` pointer is redirected at it; the narration mutations are
``monkeypatch.setattr`` on an in-memory beat and are undone when the test ends.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

#: ``tests/`` -> solution root -> project root. The checker, the narration and the blog
#: are all project-level: one film cites one blog, and neither belongs to a solution.
SOLUTION_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = SOLUTION_DIR.parent

#: The film this suite is answerable for. The sibling suite names the other one.
FILM = "shopping"

_SCRIPTS = PROJECT_DIR / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

try:
    import check_narration  # noqa: E402
except ImportError as exc:  # pragma: no cover - only reachable if scripts/ is gone
    check_narration = None
    _IMPORT_ERROR: ImportError | None = exc
else:
    _IMPORT_ERROR = None


@pytest.fixture()
def cn():
    """The checker, or a failure that says which promise broke.

    An import error at collection time would name a module and a traceback. What a
    reader needs to be told is that a file the shipped narration advertises by name has
    gone missing, which is a content defect, not a packaging one.
    """
    assert check_narration is not None, (
        f"scripts/check_narration.py could not be imported ({_IMPORT_ERROR}). "
        f"scripts/demo_script.py tells every reader that this file is what notices when "
        f"the blog's numbers and the film's numbers drift apart. Without it that "
        f"sentence is an unbacked claim shipping inside a file whose stated rule is "
        f"that every sentence in it is a claim that ships."
    )
    return check_narration


def _beats(cn):
    return getattr(cn.demo_script, cn.FILMS[FILM])


def _bump(value: float, blog: str) -> str:
    """The blog as it would read if that one figure had been re-measured and moved.

    Only figures the claim would have matched are touched, and each becomes ten larger,
    so the mutation cannot accidentally *create* the value it is removing.
    """
    def one(m: re.Match[str]) -> str:
        n = float(m.group(0).replace(",", ""))
        moved = abs(n - value) <= 0.5 or round(n) == value
        return f"{n + 10:g}" if moved else m.group(0)

    return re.sub(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", one, blog)


def _movable_claim(cn):
    """A spoken figure whose support in the blog is a numeral we can move.

    Skips figures the blog also spells out in words, and the ``cents`` claims, whose
    match runs through a different arm of :func:`check_narration.matches`. Returns the
    first one that a bump actually unseats, verified by asking the checker's own
    decision procedure, so the control cannot degrade into mutating something irrelevant.
    """
    blog = cn.BLOG.read_text(encoding="utf-8")
    for index, beat in enumerate(_beats(cn)):
        say = beat.say or ""
        for claim in cn.claims(say):
            moved = _bump(claim.value, blog)
            ok, _ = cn.supports(
                FILM, say, claim,
                printed=cn.figures_in(moved), rows=cn.metric_rows(moved),
            )
            if not ok:
                return index, claim.value, claim.unit, claim.spoken, moved
    return None


#: A one-beat film with consent at both ends, so the only rule that can fire is the one
#: under test. ``check`` reads ``say``/``sub``/``lines`` off each beat and nothing else.
_CONSENT = "Every price and every transaction in this film is simulated."


def _only_says(cn, monkeypatch, sentence: str) -> list[str]:
    """What the checker says about a film that says exactly this, and nothing else."""
    beats = [
        SimpleNamespace(say=say, sub=None, lines=None)
        for say in (_CONSENT, sentence, _CONSENT)
    ]
    monkeypatch.setattr(cn.demo_script, cn.FILMS[FILM], beats)
    return cn.check(FILM)


def _printed(cn):
    blog = cn.BLOG.read_text(encoding="utf-8")
    return cn.figures_in(blog), cn.metric_rows(blog)


def _claimable(cn, figures):
    """The figures this film may cite without naming the other solution out loud."""
    return {f for f in figures if f.workload in {FILM, cn.NEUTRAL}}


def _credit(cn, pool) -> str:
    """"In Travel, " — the sentence opener that licenses quoting the sibling's row.

    Both films cite the other's numbers where the comparison between them *is* the
    finding, and the checker permits it on one condition: the beat says whose figure it
    is. A control that quotes a row attributed to the other solution has to meet that
    condition too. Without this, a test that means to isolate the metric binding fails on
    the workload binding instead, and passes or fails for a reason it does not name.

    Every foreign workload in the pool is credited, not just the pool's majority: a
    metric can be tabulated twice — once in an attributed comparison and once in a
    neutral one — and "some figure here is claimable" says nothing about *the* figure the
    sentence is about to quote.
    """
    others = sorted({f.workload for f in pool} - {FILM, cn.NEUTRAL})
    return f"In {', '.join(w.title() for w in others)}, " if others else ""


def _a_value_printed_only_as(cn, kind: str, *, noun: str | None = None):
    """An integer the blog prints as ``kind`` and never as anything else.

    Derived rather than written down, so the controls below keep testing the binding
    after the article's numbers move — which they have, twice. Candidates are restricted
    to figures this film may cite unaided, so the sentence built from one fails on the
    binding under test rather than on the workload it was never about.
    """
    printed, _ = _printed(cn)
    wanted = {
        f.value for f in _claimable(cn, printed)
        if f.kind == kind and f.value == int(f.value) and 0 < f.value < 1000
        and (noun is None or noun in f.nouns)
    }
    other = {f.value for f in printed if f.kind != kind}
    return next((int(v) for v in sorted(wanted - other)), None)


def test_the_film_says_only_figures_the_blog_prints(cn):
    """Every measured and structural figure spoken in this film, against the blog.

    This is the whole point of the exercise, and it is one assertion because the
    checker's return value is already the list of disagreements: empty is a pass, and
    any entry is a sentence a viewer would hear that the written evidence does not
    support.

    It does not check the per-run figures — the tool count and the dollar total of the
    one recorded session — because those are not blog claims. They are what that run
    did, they are legible on the frame the sentence sits under, and asserting them
    against the blog would fail honest narration. The checker's own output lists them as
    unchecked so a green run is not mistaken for total coverage.
    """
    failures = cn.check(FILM)
    assert not failures, (
        f"{FILM} narration and blog/agentic-commerce-on-microsoft-foundry.md "
        f"disagree:\n  " + "\n  ".join(failures)
    )


def test_a_figure_moved_in_the_blog_is_caught(cn, tmp_path, monkeypatch):
    """Re-measure, update the table, forget the film. The realistic failure.

    This is the drift the checker was written for: an evaluation is re-run, the blog's
    numbers are updated from the new artefacts, and the narration keeps quoting the old
    ones. The mutation moves the blog and leaves the film alone, and the failure has to
    name the figure the film still speaks.
    """
    picked = _movable_claim(cn)
    assert picked is not None, (
        f"no figure in the {FILM} film is pinned to a numeral in the blog, so this "
        f"control has nothing to move — which would mean the check is passing without "
        f"consulting the blog's printed figures at all"
    )
    index, value, unit, spoken, moved = picked

    blog = tmp_path / "blog-with-one-figure-moved.md"
    blog.write_text(moved, encoding="utf-8")
    monkeypatch.setattr(cn, "BLOG", blog)

    failures = cn.check(FILM)
    assert any(f"beat {index}: says {value:g} {unit}" in f for f in failures), (
        f"the blog no longer prints a figure matching {value:g} {unit}, which beat "
        f"{index} still says ({spoken!r}), and the checker did not object: {failures}"
    )


def test_a_figure_moved_in_the_narration_is_caught(cn, monkeypatch):
    """The same drift from the other end: the film is re-cut, the blog is not.

    Nine hundred and ninety-nine is chosen because it is read from words rather than
    digits, which is the harder half of the parse and the half that had three real bugs
    in it. A spoken figure the blog does not print must fail whether it was written as a
    numeral or spelled out for the ear.
    """
    printed, rows = _printed(cn)

    target = next(
        (
            (i, beat, claim)
            for i, beat in enumerate(_beats(cn))
            for claim in cn.claims(beat.say or "")
            if not cn.matches(999.0, claim.unit, printed, allow=cn.FILMS)
        ),
        None,
    )
    assert target is not None, f"the {FILM} film speaks no checkable figure at all"
    index, beat, claim = target
    unit, spoken = claim.unit, claim.spoken

    monkeypatch.setattr(
        beat, "say", (beat.say or "").replace(spoken, "nine hundred and ninety-nine", 1)
    )

    failures = cn.check(FILM)
    assert any(f"beat {index}: says 999 {unit}" in f for f in failures), (
        f"beat {index} was changed to claim 999 {unit}, which the blog does not print, "
        f"and the checker did not object: {failures}"
    )


def test_a_presenter_credit_in_the_narration_is_caught(cn, monkeypatch):
    """A film opens with the customer's problem, not with whose film it is.

    The credit is gone from every artefact today. This is what keeps it gone: the rule
    survives a re-cut only if something fails when the sentence comes back, and a
    re-introduced credit is the kind of edit that looks like a courtesy rather than a
    regression.
    """
    beat = _beats(cn)[0]
    monkeypatch.setattr(
        beat, "say", "My name is A. N. Other, Principal Solutions Engineer. " + (beat.say or "")
    )

    failures = cn.check(FILM)
    assert any("presenter credit" in f for f in failures), (
        f"a presenter credit was put back into the opening beat and the checker did not "
        f"object: {failures}"
    )


def test_removing_the_consent_sentence_is_caught(cn, monkeypatch):
    """Nobody may watch a simulated transaction without being told it is simulated.

    This is the one rule here that is not about arithmetic. Every other failure in this
    file is a number a reviewer could look up; this one is a viewer being shown money
    moving and not being told it did not. The sentence is required in the opening beat
    and again near the end, and this control removes it from the opening.
    """
    beat = _beats(cn)[0]
    monkeypatch.setattr(beat, "say", cn.SIMULATED.sub("real", beat.say or ""))

    failures = cn.check(FILM)
    assert any("opening beat does not say" in f for f in failures), (
        f"the opening beat stopped saying the money is simulated and the checker did "
        f"not object: {failures}"
    )


def test_a_percentage_is_not_confirmed_by_a_count_of_the_same_size(cn, monkeypatch):
    """"A hundred and twenty-one percent" is not supported by a hundred and twenty-one
    tool calls.

    The article prints hundreds of numbers, and the kinds are not interchangeable: rates,
    percentage points, dollars and counts all appear within a paragraph of each other. A
    checker that only compares magnitudes will confirm a mis-stated rate against a ledger
    figure and report no drift, which is exactly the reassurance a viewer should not be
    given.
    """
    value = _a_value_printed_only_as(cn, "count")
    assert value is not None, "the blog prints no count that is not also another kind"

    failures = _only_says(cn, monkeypatch, f"The rate reached {value} percent.")
    assert any(f"beat 1: says {value} percent" in f for f in failures), (
        f"{value} is printed in the blog only as a count, and claiming it as a "
        f"percentage drew no objection: {failures}"
    )

    assert not _only_says(cn, monkeypatch, f"The ledger moved to {value} calls."), (
        f"the same figure, said as the count it actually is, must still be accepted — "
        f"otherwise this binding is rejecting everything rather than the wrong kind"
    )


def test_one_solutions_figure_does_not_silently_confirm_the_others(cn, monkeypatch):
    """Both solutions are described in one article. Only one of them is this film.

    The two agents carry different numbers of tools, and the blog prints both, a few
    paragraphs apart. Quoting the sibling's count is the single most likely narration
    error here — the films share a structure and were written together — and it is
    invisible to any check that treats the article as one bag of numbers.

    Quoting the other solution *on purpose* is allowed and both films do it, because the
    A/B comparison between them is the finding. The rule is that the beat has to say
    whose figure it is.
    """
    other = next(w for w in cn.FILMS if w != FILM)
    printed, _ = _printed(cn)
    theirs = next(
        (
            int(f.value) for f in sorted(printed)
            if "tools" in f.nouns and f.workload == other and f.value == int(f.value)
        ),
        None,
    )
    assert theirs is not None, f"the blog prints no tool count attributed to {other}"

    failures = _only_says(cn, monkeypatch, f"This agent carries {theirs} tools.")
    assert any(f"beat 1: says {theirs} tools" in f for f in failures), (
        f"the {FILM} film claimed {other}'s tool count as its own and the checker did "
        f"not object: {failures}"
    )

    named = _only_says(cn, monkeypatch, f"The {other} agent carries {theirs} tools.")
    assert not named, (
        f"the same figure, credited to {other} out loud, must still be accepted — both "
        f"films cite each other deliberately: {named}"
    )


def test_one_metrics_result_does_not_confirm_another_metrics(cn, monkeypatch):
    """Six dimensions, one table, and a row's numbers belong to its row.

    Transposing two rows of a results table is a real and quiet failure: every number is
    still printed, still a percentage, still this solution's. Only the pairing is wrong,
    and the pairing is the claim.
    """
    _, rows = _printed(cn)
    pick = next(
        (
            (a, b, value)
            for a in rows for b in rows if a != b
            for value in sorted({f.value for f in rows[b] if f.kind == "percent"})
            if not any(
                f.kind == "percent" and abs(f.value - value) <= 0.5 for f in rows[a]
            )
        ),
        None,
    )
    assert pick is not None, "no two tabulated metrics have distinguishable percentages"
    borrowed_from, lender, value = pick
    credit = _credit(cn, rows[borrowed_from])

    failures = _only_says(
        cn, monkeypatch, f"{credit}{borrowed_from} reached {value:g} percent."
    )
    assert any(f"beat 1: says {value:g} percent" in f for f in failures), (
        f"{value:g}% is printed for {lender!r}, not for {borrowed_from!r}, and "
        f"attributing it to the wrong metric drew no objection: {failures}"
    )

    own = sorted({f.value for f in rows[borrowed_from] if f.kind == "percent"})
    assert own, f"{borrowed_from!r} tabulates no percentage to check the twin against"
    kept = _only_says(
        cn, monkeypatch, f"{credit}{borrowed_from} reached {own[0]:g} percent."
    )
    assert not kept, (
        f"{borrowed_from!r}'s own printed percentage must still be accepted: {kept}"
    )


def test_a_count_of_skills_has_to_be_a_count_of_skills(cn, monkeypatch):
    """The finding that motivated the noun binding, kept from coming back.

    Each toolbox carries four skills. Under a bare numeric match that sentence was
    "confirmed" by ``(4/26)`` in a results table — a completeness denominator, in a
    different section, about something else entirely. The claim was true and the evidence
    for it was nonsense, which is the worst of the available outcomes because it looks
    like coverage.
    """
    printed, _ = _printed(cn)
    mine = _claimable(cn, printed)
    real = sorted(
        {int(f.value) for f in mine if "skills" in f.nouns and f.value == int(f.value)}
    )
    assert real, "the blog no longer prints any count of skills at all"

    wrong = next(
        (
            int(f.value) for f in sorted(mine)
            if f.kind == "count" and f.value == int(f.value)
            and 0 < f.value < 1000 and int(f.value) not in real
        ),
        None,
    )
    assert wrong is not None, "the blog prints no count that is not a count of skills"

    failures = _only_says(cn, monkeypatch, f"Each toolbox carries {wrong} skills.")
    assert any(f"beat 1: says {wrong} skills" in f for f in failures), (
        f"{wrong} is printed in the blog, but never as a number of skills, and claiming "
        f"it as one drew no objection: {failures}"
    )

    kept = _only_says(cn, monkeypatch, f"Each toolbox carries {real[0]} skills.")
    assert not kept, f"the count the blog does print for skills must pass: {kept}"


def test_a_figure_written_in_numerals_is_read(cn, monkeypatch):
    """The narration contract says words. The checker may not *depend* on that.

    Spoken numbers are spelled out because they are spoken, and every real claim in both
    films is in word form. That is a house style, enforced elsewhere, and one edit away
    from being broken — at which point a parser that only reads number words stops
    reading the sentence at all and reports a clean pass on a line it never checked. A
    checker whose coverage silently depends on someone else's formatting habit is not a
    gate.
    """
    _, rows = _printed(cn)
    pick = next(
        (
            (metric, value) for metric in sorted(rows)
            for value in sorted({f.value for f in rows[metric] if f.kind == "percent"})
        ),
        None,
    )
    assert pick is not None, "the blog tabulates no percentage to quote"
    metric, value = pick
    credit = _credit(cn, rows[metric])

    kept = _only_says(cn, monkeypatch, f"{credit}{metric} reached {value:g} percent.")
    assert not kept, f"a correct figure written in digits must be accepted: {kept}"

    failures = _only_says(cn, monkeypatch, f"{credit}{metric} reached 999 percent.")
    assert any("beat 1: says 999 percent" in f for f in failures), (
        f"a wrong figure written in digits went unread — the parser is seeing only "
        f"number words, so any narration line using numerals is unchecked: {failures}"
    )


def test_a_unit_written_as_a_symbol_is_read_like_the_word(cn, monkeypatch):
    """``999%`` was invisible, and invisible is the one result this file may not produce.

    The unit was read by scanning for words after the number. A figure written with a
    symbol has no letters after it, so the scan walked past the punctuation into whatever
    noun came next, found nothing in the measured vocabulary, and dropped the claim — no
    match attempted, no line of output, clean pass. A dropped claim and a correct claim
    are indistinguishable in a clean pass, which makes silence worse here than a wrong
    answer: a wrong answer gets argued with.

    Both films spell their units out, because they are spoken. That is a house style, and
    a checker whose coverage depends on someone else's house style is not a gate.
    """
    _, rows = _printed(cn)
    pick = next(
        (
            (metric, value) for metric in sorted(rows)
            for value in sorted({f.value for f in rows[metric] if f.kind == "percent"})
        ),
        None,
    )
    assert pick is not None, "the blog tabulates no percentage to quote"
    metric, value = pick
    credit = _credit(cn, rows[metric])

    failures = _only_says(cn, monkeypatch, f"{credit}{metric} reached 999%.")
    assert any("beat 1: says 999 percent" in f for f in failures), (
        f"a percentage written with a symbol went unread — the unit scan is looking for "
        f"words, so any narration line using '%' is unchecked: {failures}"
    )

    kept = _only_says(cn, monkeypatch, f"{credit}{metric} reached {value:g}%.")
    assert not kept, (
        f"the same figure, written the same way and correct, must still be accepted — "
        f"reading a form is not the same as rejecting it: {kept}"
    )


def test_the_far_end_of_a_comparison_is_read_in_digits_too(cn, monkeypatch):
    """"from forty-one percent to 86" is two claims, and one of them used to be free.

    A "from X to Y" sentence asserts both ends. The far end was read by matching a
    spelled-out number phrase after the unit, so written in digits it matched nothing and
    was dropped, while the near end was checked normally. The sentence then reported a
    clean pass earned entirely by the half that was checked.

    That is the worse half to lose. The number a viewer remembers from an improvement
    claim is where it ended up, not where it started.
    """
    _, rows = _printed(cn)
    pick = next(
        (
            (metric, vals) for metric in sorted(rows)
            if (vals := sorted({f.value for f in rows[metric] if f.kind == "percent"}))
        ),
        None,
    )
    assert pick is not None, "the blog tabulates no percentage to put at either end"
    metric, vals = pick
    near, far = vals[0], vals[-1]
    credit = _credit(cn, rows[metric])

    failures = _only_says(
        cn, monkeypatch, f"{credit}{metric} went from {near:g} percent to 999."
    )
    assert any("beat 1: says 999 percent" in f for f in failures), (
        f"the far end of the comparison was written in digits and went unread, so the "
        f"sentence was scored on its first half only: {failures}"
    )

    kept = _only_says(
        cn, monkeypatch, f"{credit}{metric} went from {near:g} percent to {far:g}."
    )
    assert not kept, (
        f"a comparison with both ends printed in the blog must still be accepted: {kept}"
    )


def test_naming_the_other_solution_licenses_that_sentence_and_not_the_beat(cn, monkeypatch):
    """Credit has to be per sentence, because a beat is several sentences long.

    Both films quote the sibling's numbers where the comparison between them is the
    finding, on one condition: the film says whose figure it is. That condition used to
    be satisfied by the beat — one mention anywhere in it put the other solution into the
    permitted pool for every figure in it. So a beat that introduces the comparison in
    one sentence and then makes its own claim in the next had the sibling's entire table
    available to confirm a number it never attributed to anyone.

    Which is the silent cross-citation the workload rule was written to stop, let back in
    by the granularity of the check rather than by any change to the rule.
    """
    other = next(w for w in cn.FILMS if w != FILM)
    printed, _ = _printed(cn)
    theirs = next(
        (
            int(f.value) for f in sorted(printed)
            if "tools" in f.nouns and f.workload == other and f.value == int(f.value)
        ),
        None,
    )
    assert theirs is not None, f"the blog prints no tool count attributed to {other}"

    failures = _only_says(
        cn, monkeypatch,
        f"The {other} agent is the comparison. This agent carries {theirs} tools.",
    )
    assert any(f"beat 1: says {theirs} tools" in f for f in failures), (
        f"{other} was named in the first sentence and the claim was made in the second, "
        f"and that was enough to confirm {other}'s tool count as this film's own: "
        f"{failures}"
    )

    named = _only_says(
        cn, monkeypatch,
        f"Here is the comparison. The {other} agent carries {theirs} tools.",
    )
    assert not named, (
        f"the same figure, credited in the sentence that quotes it, must still be "
        f"accepted — this rule is about attribution, not about silence: {named}"
    )


def test_a_sentence_naming_two_metrics_is_refused_rather_than_guessed(cn, monkeypatch):
    """One sentence, two rows, and the row was chosen by which label was longer.

    Naming two tabulated metrics in one breath is ordinary narration — "X reached this,
    measured alongside Y" — and the checker resolved it by taking the longest label that
    appeared and judging the figure against that row. That is a coin toss wearing a rule.
    The same sentence confirms a wrong number whenever the lucky row happens to print it,
    and rejects a right one whenever it does not, and both outcomes are reported in the
    language of the blog agreeing or disagreeing.

    There is no correct row to pick, because the sentence does not say which row it
    means. Refusing to score it, and saying so in those words, is the only answer that
    does not invent an attribution the narration never made.
    """
    _, rows = _printed(cn)
    pick = next(
        (
            (a, b, value)
            for a in sorted(rows) for b in sorted(rows)
            if a != b and len(b) > len(a) and a not in b and b not in a
            for value in sorted({f.value for f in rows[b] if f.kind == "percent"})
            if not any(
                f.kind == "percent" and abs(f.value - value) <= 0.5 for f in rows[a]
            )
        ),
        None,
    )
    assert pick is not None, "no two tabulated metrics make this sentence constructible"
    a, b, value = pick
    credit = _credit(cn, rows[a] | rows[b])

    failures = _only_says(
        cn, monkeypatch,
        f"{credit}{a} reached {value:g} percent, measured alongside {b}.",
    )
    assert any(
        "naming two tabulated metrics" in f and a in f and b in f for f in failures
    ), (
        f"{value:g}% is printed for {b!r} and not for {a!r}. The sentence names both, and "
        f"the claim was scored against the row it did not attribute the figure to: "
        f"{failures}"
    )

    own = sorted({f.value for f in rows[a] if f.kind == "percent"})
    assert own, f"{a!r} tabulates no percentage to check the twin against"
    kept = _only_says(cn, monkeypatch, f"{credit}{a} reached {own[0]:g} percent.")
    assert not kept, (
        f"a sentence naming one metric must still be scored against that metric's row — "
        f"refusing the ambiguous case may not turn into refusing the clear one: {kept}"
    )


def test_naming_the_other_solution_binds_the_claim_to_it_rather_than_widening(cn, monkeypatch):
    """Saying whose number it is has to *decide* the question, not open a second answer.

    Per-sentence credit fixed the granularity and left the operation wrong. The permitted
    workloads were the film's own *plus* any the sentence named, so a sentence that named
    the sibling was scored against both tables at once. A film could then say the
    sibling's name over the film's own figure and pass — on its own row, while crediting
    someone else. The number is right, the attribution is false, and a union cannot tell
    those apart because it never has to choose.

    Three cases, because a rule that only refuses is not the rule that was wanted:

    * the sibling is named and the figure is the film's own — refused, and the refusal
      says which workload it was judged against;
    * the sibling is named and the figure is the sibling's — accepted, since quoting the
      comparison is the reason films name each other at all;
    * nobody is named — accepted against the film's own row, which is every other
      sentence in both scripts.
    """
    other = next(w for w in cn.FILMS if w != FILM)
    printed, _ = _printed(cn)

    def tools(workload):
        return next(
            (
                int(f.value) for f in sorted(printed)
                if "tools" in f.nouns and f.workload == workload
                and f.value == int(f.value)
            ),
            None,
        )

    mine, theirs = tools(FILM), tools(other)
    assert mine is not None and theirs is not None, (
        f"the blog must attribute a tool count to each solution to tell them apart; "
        f"got {FILM}={mine}, {other}={theirs}"
    )
    assert mine != theirs, (
        f"both solutions print {mine} tools, so this control cannot distinguish an "
        f"attribution from a coincidence — pick a metric where they differ"
    )

    failures = _only_says(cn, monkeypatch, f"The {other} agent carries {mine} tools.")
    assert any(f"says {mine} tools" in f for f in failures), (
        f"a sentence naming {other} and quoting {FILM}'s own {mine} must be refused: "
        f"{other} prints {theirs}, and confirming {mine} against this film's row while "
        f"saying {other} out loud is the attribution error this binds against: {failures}"
    )
    assert any(f"for {other}" in f for f in failures), (
        f"the refusal must name the workload it judged the figure against, because under "
        f"binding that is a choice the checker made and the fix may be the attribution "
        f"rather than the number: {failures}"
    )

    credited = _only_says(cn, monkeypatch, f"The {other} agent carries {theirs} tools.")
    assert not credited, (
        f"the sibling's own figure, in a sentence that names the sibling, must still be "
        f"accepted — binding is about choosing the right table, not about silence: "
        f"{credited}"
    )

    unattributed = _only_says(cn, monkeypatch, f"This agent carries {mine} tools.")
    assert not unattributed, (
        f"a sentence naming nobody belongs to the film speaking it, which is how almost "
        f"every sentence in both scripts is written: {unattributed}"
    )


def test_demo_script_still_names_this_checker(cn):
    """The promise and the file that keeps it have to stay connected by name.

    ``demo_script.py`` names ``check_narration.py`` in prose. Prose does not get renamed
    when a file does, so a rename would put the project straight back into the state
    this whole thing was written to leave: a shipped sentence pointing at nothing.
    """
    source = PROJECT_DIR / "scripts" / "demo_script.py"
    doc = (cn.demo_script.__doc__ or "") + source.read_text(encoding="utf-8")
    name = Path(cn.__file__).name

    assert name in doc, (
        f"scripts/demo_script.py no longer mentions {name}. Either the checker was "
        f"renamed and the sentence promising it was left behind, or the promise was "
        f"deleted and this test should go with it — but not silently."
    )
