"""Fail if a diagram names something the implementation does not contain.

## Why

The independent review began as ten findings against the
prose. Running the same mechanical check against the `.drawio` files instead found
fabricated objects in thirteen of the fifteen views: an MCP toolbox, Foundry Skills,
Foundry IQ knowledge bases, AI Search queries, an agent gateway, two sub-agents, an
Agent Optimizer, two Cosmos containers and a Static Web App, none of which have a single
line of code behind them.

Thirteen diagrams cannot be fixed by hand and then *asserted* to be clean. This is the
gate that decides.

## How

Every text value in every `.drawio` file is scanned for tokens that look like they name
something -- `snake_case` identifiers, `ac-*` resource names, `gen_ai.*` and `ac.*`
attribute keys, `*.py` filenames -- and each token must appear somewhere in the source of
either solution. A token that appears nowhere is either a fabrication or a rename that
was never propagated, and both are defects.

Two escape hatches, both deliberately narrow:

* `ABSENT_ON_PURPOSE` -- phrases a diagram is allowed to name *because* it is saying the
  thing is not there. A diagram that says "no MCP toolbox, because every tool is a Python
  function" is correct and must stay legal.
* `NOT_AN_IDENTIFIER` -- English words that survive the token regex.

## Not all evidence is equal, which is a finding in its own right

F21: this gate used to test one haystack built from every source glob, so a hit in
`azure.yaml` counted exactly as much as a hit in `agent.py`. That is a hole with a shape:
a capability is dropped, its manifest key is not, a diagram is drawn from the manifest,
and the gate finds the identifier and passes it. The false claim then stands *defended by
the tool built to catch false claims*, and every dead key is a standing licence for any
diagram to assert the thing it names.

So the haystack is two: `CODE_GLOBS`, which executes or deploys, and
`DECLARATION_GLOBS`, which is `azure.yaml` and `.env.example` -- statements of intent. A
token found only in the second is reported under "named by a manifest, and by no code
path". `DECLARED_ONLY` is the escape hatch, conditional like `COMPOSED`: `self_test`
asserts each entry really is manifest-only, so an allowance dies when the thing it
describes does.

## A second check, for a defect the first one cannot have an opinion about

A draw.io label is HTML. `<sessionId>` is therefore a tag, and the renderer drops it --
leaving `id = ses- - userId (pk)` in the picture while the `.drawio` source still reads
`id = ses-<sessionId> - userId (pk)`. The model is right, the identifier gate is happy,
and the image is missing words. View 09 had `Resource group <resource-group>` rendering
as `Resource group` followed by nothing, which is the naming convention this document set
uses for every tenant value: the placeholder was invisible in every published copy.

`dropped_html()` reports any `<tag>`-shaped run that is not a formatting tag draw.io
actually honours. The fix is never to escape it -- it is to use `{braces}`, which are not
markup in any renderer.

## The gate can fail

`--self-test` asserts that a token known to be absent is reported, and that a token known
to be present is not. A checker that cannot fail is worse than no checker, because it
converts an unexamined file into a green tick.

    python check_diagrams.py              # report
    python check_diagrams.py --self-test  # prove the gate works, then report
"""

from __future__ import annotations

import html
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SOLUTIONS = ("travel-concierge", "shopping-concierge")

# Source that counts as "the implementation", in two tiers, because F21 showed that
# treating them as one is itself a defect.
#
# CODE is anything that executes or deploys: a name here is doing work. DECLARATION is
# the manifests -- `azure.yaml` and `.env.example` -- where a name is a statement of
# intent and nothing more. The distinction matters because a manifest key outlives the
# capability it was written for: the capability is dropped, the key is not, a diagram is
# drawn from the manifest, and the gate finds the identifier and passes it. The false
# claim ends up defended by the tool built to catch false claims.
#
# So a token found only in DECLARATION is not evidence. It is reported.
CODE_GLOBS = ("src/**/*.py", "scripts/*.py", "scripts/*.sh", "infra/*.bicep",
              "evaluations/**/*.py", "evaluations/**/*.kql",
              "web/src/**/*.ts", "web/src/**/*.tsx")

#: Manifests. `grant_roles.sh` and `provision_cosmos.sh` are deliberately *not* here --
#: a shell script runs, so a function name in one is as real as a Python one.
DECLARATION_GLOBS = ("*.yaml", "*.json", ".env.example")

#: The union, for anything that wants "all the source" without the distinction.
SOURCE_GLOBS = CODE_GLOBS + DECLARATION_GLOBS

#: Phrases a view is allowed to contain because it is denying them. Matched against the
#: whole cell text, not the token, so "no MCP toolbox" legalises `toolbox` in that cell
#: alone rather than everywhere.
ABSENT_ON_PURPOSE = (
    "not present, because not used",
    "deliberately omitted",
    "not drawn",
    "never created",
    "reserved, not",
    "reserved, never",
    "does not exist",
    "no such",
)

#: Names the code builds at run time, so no literal exists anywhere to grep for. Each maps
#: to the *expression* that composes it, and `self_test` checks that expression is still in
#: the source — so the allowance survives only as long as the thing it describes does. A
#: bare allow-list would be a hole; this is a conditional one.
#:
#: These three are stage span names, `f"ac.{name}"` in `telemetry.stage()`. They are a
#: published interface — saved portal queries and alert rules name them — but a producer
#: that composes its own names declares none of them.
#: `test_every_stage_name_a_saved_query_depends_on` in both suites is where they are
#: actually pinned; this entry only stops the gate reporting a correct diagram as drift.
#:
#: The fourth stage, `ac.orchestration`, is deliberately **not** here. It is composed the
#: same way, but `06-annotation-coverage.kql` filters on it by literal and that query ships,
#: so it is already in the haystack and passes on its own merits. Listing it anyway would be
#: an allowance doing no work — and `self_test` asserts every entry here is genuinely absent
#: from the source, precisely so an allowance cannot quietly outlive its need.
COMPOSED = {
    "ac.intent": 'f"ac.{name}"',
    "ac.planning": 'f"ac.{name}"',
    "ac.response": 'f"ac.{name}"',
}

#: Tokens the regex picks up that are English, not names.
NOT_AN_IDENTIFIER = {
    "e.g", "i.e", "etc", "read_only", "read_write", "write_once", "n_a",
    # The name of a naming convention is not a name. A diagram that explains why the
    # itinerary fields are snake_case while the cart fields are camelCase has to be able
    # to say so; only one of the two words survives the regex, which is its own small joke.
    "snake_case",
    "back_end", "front_end", "trade_off", "multi_step", "end_to_end", "per_item",
    "cold_start", "state_changing", "build_time", "run_time", "left_to_right",
    # Someone else's API, correctly spelled. A diagram that explains why the judge model
    # is pinned has to be able to name the request parameter that pins it, and that
    # parameter is not going to appear in this repository's source.
    "max_completion_tokens", "max_tokens", "user_id", "conversation_id",
    # Product names, which are CamelCase by branding rather than by being identifiers.
    "TypeScript", "JavaScript", "GitHub", "PowerPoint",
}

TOKEN = re.compile(
    r"""
      # attribute keys: ac.solution, gen_ai.tool.name. A dot is part of the key only when
      # a segment follows it, so a key at the end of a sentence does not swallow the full
      # stop and get reported as a name nothing in the code has.
      \b(?:ac|gen_ai)(?:\.[a-z_][a-z0-9_]*)+
    | \bac-[a-z0-9-]+                          # resource names: ac-travel-api
    | \b[a-z_][a-z0-9_]*\.py\b                 # module names: planner.py
    | \b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b        # snake_case: search_flights, booking_tokens
      # class names: UserScopeMiddleware, SolutionSpanProcessor. Added late, and it found
      # five fabrications in one view that every previous run had passed -- including
      # `SolutionIdentitySpanProcessor` for `SolutionSpanProcessor` and
      # `RequestScopeMiddleware` for `UserScopeMiddleware`. A near-miss rename is the
      # hardest kind of drift to catch by reading, because it looks like the thing it is
      # not, and the gate was blind to the entire naming convention Python classes use.
    | \b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b
    """,
    re.VERBOSE,
)


def haystack(globs: tuple[str, ...]) -> str:
    parts: list[str] = []
    for sol in SOLUTIONS:
        base = ROOT / sol
        for pattern in globs:
            for path in base.glob(pattern):
                if path.is_file() and "node_modules" not in path.parts:
                    parts.append(path.read_text(encoding="utf-8", errors="replace"))
                    parts.append(path.name)
    if not parts:
        raise SystemExit(f"no source matched {globs} under {ROOT}")
    return "\n".join(parts)


def implementation_haystack() -> str:
    """Both tiers as one string, for callers that do not need the distinction."""
    return haystack(SOURCE_GLOBS)


def views() -> list[Path]:
    """The diagrams that ship.

    A rebuild script needs the styles of the file it is about to overwrite, so it pins a
    copy first. That copy is scaffolding, not a view, and gating on it would report drift
    in a file nobody reads. `_`-prefixed is already what this directory means by "tooling".
    """
    return sorted(p for p in HERE.glob("drawio/*.drawio") if not p.name.startswith("_"))


def cells(path: Path):
    """Yield (cell id, plain text) for every labelled cell."""
    for cell in ET.parse(path).getroot().iter("mxCell"):
        raw = cell.get("value") or ""
        if not raw.strip():
            continue
        text = html.unescape(html.unescape(raw))
        text = re.sub(r"<[^>]+>", " ", text).replace("&#xa;", " ")
        yield cell.get("id"), re.sub(r"\s+", " ", text).strip()


#: Formatting tags draw.io honours in a label. Anything else shaped like a tag is a
#: placeholder the reader will never see.
HTML_TAGS = {"b", "i", "u", "br", "div", "span", "font", "p", "sub", "sup",
             "ul", "ol", "li", "hr", "h1", "h2", "h3", "strong", "em"}

TAGLIKE = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9_-]*)([^>]*)>")


def dropped_html(only: str | None = None):
    """Text that is in the model and not in the picture.

    Read from the raw attribute with a single unescape, because that is exactly what the
    renderer is handed. `cells()` strips tags, so by the time a label reaches the
    identifier check the evidence is already gone -- the two checks cannot share a parse.
    """
    out: list[tuple[str, str, str, str]] = []
    for path in views():
        if only and only not in path.name:
            continue
        for cell in ET.parse(path).getroot().iter("mxCell"):
            raw = cell.get("value") or ""
            if not raw.strip():
                continue
            text = html.unescape(raw)
            for m in TAGLIKE.finditer(text):
                if m.group(2).lower() in HTML_TAGS:
                    continue
                flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()
                out.append((path.name, cell.get("id"), m.group(0), flat[:80]))
    return out


#: Capabilities a view is allowed to deny, mapped to the expression that would prove the
#: denial wrong. The blind spot this closes is the one `ABSENT_ON_PURPOSE` opened.
#:
#: A denial phrase legalises every identifier in its cell, and then nothing ever looks at
#: that cell again. So a denial is the one kind of label that gets *more* trustworthy-
#: looking as it goes stale: it names a real capability, it is exempt from the identifier
#: check by construction, and it reads as a deliberate scoping decision rather than as
#: drift. Five views said "there is no toolbox, no tool protocol and no skills service"
#: for a week after the toolbox, the skills and the memory store were created in Foundry
#: and connected to by a live probe. The gate passed all five, every run.
#:
#: The rule is the mirror image of the one above. An ordinary label must be backed by
#: code. A denial must be backed by the *absence* of code — so it is checked against the
#: code haystack the same way, and fails when the thing it denies turns out to exist.
DENIABLE: dict[str, str] = {
    "toolbox": "FoundryToolbox",
    "tool protocol": "FoundryToolbox",
    "skills": "as_skills_provider",
    "memory store": "FoundryMemoryProvider",
    "foundry memory": "FoundryMemoryProvider",
}

#: Words that turn a capability into a denial when they sit in front of it in the same
#: sentence. The trailing space matters: `not ` must not fire on "nothing", and `no `
#: must not fire on "north". `cannot ` ends in `not ` and is meant to be caught.
NEGATORS = ("no ", "not ", "never ", "neither ", "nor ", "none ", "without ")

#: How far in front of the capability a bare negator may sit and still govern it. A
#: sentence is too wide a scope for prose: "no search index, no sub-agents, no key vault
#: -- and the discovery server that would move comparison tools into the toolbox is not
#: drawn yet" denies four things and draws a fifth, and sentence-scope reads it as five
#: denials. A negator that really governs a noun is next to it. The wide scope is kept
#: for the `ABSENT_ON_PURPOSE` headers, because "not present, because not used:" is a
#: declaration that everything after the colon is absent, however long the list runs.
NEAR = 24

#: A sentence that is nothing but a denial of the one before it -- "Neither exists."
#: closing "a skills upload step and a toolbox publish step". Scoping negation to the
#: sentence alone would read that pair as a statement of fact.
BARE_DENIAL = re.compile(r"^\s*(?:neither|none|nothing|no|not)\b[^.;]{0,40}[.;]?\s*$", re.I)


def denials_in(text: str, code: str) -> list[tuple[str, str]]:
    """Capabilities this cell denies that the code now has. Returns ``(phrase, evidence)``.

    Negation is scoped to the sentence, because a cell that says "the toolbox is drawn
    here; the discovery server is not drawn yet" is two claims and only one of them is a
    denial. Whole-cell matching is what `ABSENT_ON_PURPOSE` does, and it is why the
    identifier check cannot see these -- it is the wrong granularity for this question.
    """
    flat = re.sub(r"<br\s*/?>", ". ", text, flags=re.I)
    parts = re.split(r"(?<=[.;!?])\s+|\n", flat)
    out: list[tuple[str, str]] = []
    for i, part in enumerate(parts):
        low = part.lower()
        bare = bool(BARE_DENIAL.match(parts[i + 1] if i + 1 < len(parts) else ""))
        for phrase, evidence in DENIABLE.items():
            idx = low.find(phrase)
            if idx < 0 or evidence not in code:
                continue
            prefix = low[:idx]
            near = max((prefix.rfind(n) + len(n) for n in NEGATORS if n in prefix),
                       default=-1)
            if (bare or (near >= 0 and idx - near <= NEAR)
                    or any(p in prefix for p in ABSENT_ON_PURPOSE)):
                out.append((phrase, evidence))
    return out


def stale_denials(code: str, only: str | None = None):
    """Denials a view still makes about something the implementation now has.

    Returns ``(view, cell, phrase, evidence, text)``.
    """
    out: list[tuple[str, str, str, str, str]] = []
    for path in views():
        if only and only not in path.name:
            continue
        for cid, text in cells(path):
            for phrase, evidence in denials_in(text, code):
                out.append((path.name, cid, phrase, evidence, " ".join(text.split())[:90]))
    return out


#: Identifiers a diagram may name on a manifest's word alone, each with the reason the
#: manifest is sufficient evidence. Conditional, exactly like COMPOSED: `self_test`
#: asserts every entry really is declaration-only, so an allowance cannot outlive its
#: need -- the day the name appears in code, it passes on its own merits and this entry
#: has to go.
#:
#: Empty, and that is the measured state rather than an aspiration: at the time the tier
#: split was written, no identifier in any of the fifteen shipped views was
#: declaration-only. The two the manifests contribute -- the azd project names -- are
#: named by no diagram.
DECLARED_ONLY: dict[str, str] = {}


def _tier_of(token: str, code: str, declaration: str) -> str | None:
    """``None`` when code names the token, else which tier of evidence it rests on.

    The one place the rule lives, so that :func:`findings` and :func:`self_test` cannot
    drift apart. A self-test that restates the expression it is checking proves only
    that the author can type it twice -- which is F23's mistake in miniature.
    """
    if token in code:
        return None
    return "declared" if token in declaration else "absent"


def findings(code: str, declaration: str, only: str | None = None):
    """Tokens that name nothing, and tokens that name only an intention.

    Returns ``(view, cell, token, text, tier)`` where tier is ``"absent"`` -- in neither
    haystack -- or ``"declared"``: present in a manifest and in no code path. The second
    is F21. It reads as a pass under a single haystack, and it is how a dropped
    capability keeps its diagram.
    """
    out: list[tuple[str, str, str, str, str]] = []
    for path in views():
        if only and only not in path.name:
            continue
        for cid, text in cells(path):
            low = text.lower()
            if any(p in low for p in ABSENT_ON_PURPOSE):
                continue
            for token in dict.fromkeys(TOKEN.findall(text)):
                if token in NOT_AN_IDENTIFIER or token in COMPOSED:
                    continue
                if token in DECLARED_ONLY:
                    continue
                tier = _tier_of(token, code, declaration)
                if tier is None:
                    continue
                out.append((path.name, cid, token, text[:90], tier))
    return out


def self_test(haystack: str, declaration: str | None = None) -> None:
    """Prove the gate can fail, and that it does not fire on a real name."""
    if declaration is None:  # called with a single haystack by an older caller
        declaration = globals()["haystack"](DECLARATION_GLOBS)
    absent, present = "ac.delegated_to", "gen_ai.tool.name"
    assert absent not in haystack, f"{absent} was supposed to be absent from the code"
    assert present in haystack, f"{present} was supposed to be present in the code"

    # ---- F21: a manifest is not a code path -------------------------------------
    # `ac-travel-concierge` is the azd project name in `azure.yaml`. It is real, it is
    # deployed, and no line of Python, TypeScript, Bicep or shell contains it -- which is
    # exactly the shape of the dead manifest key that certified a false diagram. No view
    # names it today; the point is that if one started to, it must be reported rather
    # than silently passed on the manifest's word.
    declared_only = "ac-travel-concierge"
    assert declared_only in declaration, f"{declared_only} is no longer in a manifest"
    assert declared_only not in haystack, (
        f"{declared_only} is now named by code, so it is no longer a valid probe for "
        f"the declaration tier; pick another manifest-only name"
    )
    assert TOKEN.findall(f"Deployed as {declared_only}.") == [declared_only]

    # And the tier is assigned by `findings`, not merely computable -- proven by running
    # the real classifier over a synthetic cell rather than by restating the expression.
    assert _tier_of(declared_only, haystack, declaration) == "declared"
    assert _tier_of("ac.delegated_to", haystack, declaration) == "absent"
    assert _tier_of("gen_ai.tool.name", haystack, declaration) is None, (
        "a token named by code must not be reported at all"
    )

    # Every DECLARED_ONLY allowance is conditional, the same way COMPOSED is: it survives
    # only while the token really is manifest-only. The day it appears in code it passes
    # on its own merits, and a stale allowance would then be hiding the next one.
    for token, reason in DECLARED_ONLY.items():
        assert token not in haystack, (
            f"{token} is allowed on a manifest's word ({reason}) but code names it now "
            f"-- drop it from DECLARED_ONLY"
        )
        assert token in declaration, (
            f"{token} is in DECLARED_ONLY and in no manifest either; it names nothing"
        )

    probe = "The agent sets ac.delegated_to on the span."
    assert TOKEN.findall(probe) == [absent], TOKEN.findall(probe)
    assert present in TOKEN.findall("It sets gen_ai.tool.name too.")

    denied = "Not present, because not used: ac.delegated_to."
    assert any(p in denied.lower() for p in ABSENT_ON_PURPOSE), "denial phrase not honoured"

    # ---- a denial is the one label that gets safer-looking as it goes stale ------------
    # It names the capability it says is absent, so the identifier check passes it on the
    # capability's own evidence, and `ABSENT_ON_PURPOSE` then exempts everything else in
    # the cell. Five views denied the toolbox, the skills service and the memory store for
    # a week after all three were created in Foundry and reached by a live probe, and the
    # gate called every run clean. So this arm is checked against the same code haystack,
    # in the same direction, and fails on the absence of absence.
    assert denials_in("There is no toolbox and no skills service.", haystack) == [
        ("toolbox", "FoundryToolbox"), ("skills", "as_skills_provider")
    ]
    assert denials_in(
        "Not present, because not used: AKS, MCP toolbox, Foundry Skills.", haystack
    ) == [("toolbox", "FoundryToolbox"), ("skills", "as_skills_provider")]
    assert denials_in(
        "A skills upload step and a toolbox publish step. Neither exists.", haystack
    ) == [("toolbox", "FoundryToolbox"), ("skills", "as_skills_provider")]

    # ...and spares the shapes that are not denials: a plain description, a denial of
    # something else in a neighbouring sentence, and a negation that trails its subject
    # in a cell where the subject is drawn.
    assert denials_in("The toolbox carries four skills and a memory store.", haystack) == []
    assert denials_in(
        "The toolbox is drawn here. The discovery server is not drawn yet.", haystack
    ) == []
    assert denials_in("Nothing north of the toolbox commits.", haystack) == [], (
        "'no ' and 'not ' must not fire inside 'north' and 'nothing'"
    )
    # The one that matters most: a sentence that denies four things and then draws a
    # fifth. Sentence-scope called this a denial of the toolbox; it is the opposite.
    assert denials_in(
        "Nothing appears here that the deployment does not contain - no search index, no "
        "sub-agents, no key vault - and the discovery server that would move comparison "
        "tools into the toolbox is not drawn either.", haystack) == []

    # Every evidence expression has to be a name the code really uses. If one is renamed
    # and this map is not, the arm goes quiet -- it would report nothing and read exactly
    # like a clean run, which is the failure this whole check exists to stop. Removing a
    # capability for real means deleting its row here in the same change.
    for phrase, evidence in DENIABLE.items():
        assert evidence in haystack, (
            f"'{phrase}' is policed by {evidence}, which no code names -- either the "
            f"expression was renamed (fix it) or the capability is gone (drop the row)"
        )

    # A key at the end of a sentence used to come back as `ac.guardrail.action.`, which is
    # in no source file anywhere and so was reported as drift in a correct diagram. A gate
    # that cries wolf gets read as noise, which costs more than the miss it prevents.
    assert TOKEN.findall("It lands on the span as ac.guardrail.action.") == ["ac.guardrail.action"]

    # A class name is an identifier too. `SolutionIdentitySpanProcessor` sat in a shipped
    # diagram through ten review passes because the regex had no arm that could see it.
    assert "SolutionIdentitySpanProcessor" not in haystack
    assert "SolutionSpanProcessor" in haystack
    assert TOKEN.findall("Installed as SolutionSpanProcessor.") == ["SolutionSpanProcessor"]

    # Every composed-name allowance is conditional on the expression that composes it. If
    # `stage()` stops building its span name from an f-string, these stop being covered and
    # the gate reports them again — which is the correct outcome, because at that point the
    # literal either exists (and passes on its own) or the name changed (and the diagram is
    # wrong). An unconditional allow-list would instead go on hiding it forever.
    for name, expression in COMPOSED.items():
        assert expression in haystack, f"{name} is allowed via {expression}, which is gone"
        assert name not in haystack, f"{name} is now a literal; drop it from COMPOSED"

    # A placeholder the renderer eats, and the brace form that survives it.
    assert TAGLIKE.search("Resource group <resource-group>")
    assert TAGLIKE.search("id = ses-<sessionId>")
    assert not TAGLIKE.search("Resource group {resource-group}")
    # ...and formatting that is supposed to be markup is left alone.
    assert TAGLIKE.search("<b>bold</b>").group(2).lower() in HTML_TAGS

    print("self-test: the gate reports a fabricated token, spares a real one, sees a "
          "class name, does not swallow a full stop, honours a denial, catches a denial "
          "that has gone stale, and catches a placeholder the renderer would eat")


def main(argv: list[str]) -> int:
    code, declaration = haystack(CODE_GLOBS), haystack(DECLARATION_GLOBS)
    if "--self-test" in argv:
        self_test(code, declaration)
    only = next((a for a in argv if not a.startswith("--")), None)

    found = findings(code, declaration, only)
    bad = [f for f in found if f[4] == "absent"]
    declared = [f for f in found if f[4] == "declared"]
    eaten = dropped_html(only)
    stale = stale_denials(code, only)

    if not found and not eaten and not stale:
        print(f"clean: every identifier in {len(list(views()))} views is named by code, "
              f"every denial is still true, and every label renders in full")
        return 0

    if bad:
        by_file: dict[str, list] = {}
        for name, cid, token, text, _ in bad:
            by_file.setdefault(name, []).append((cid, token, text))
        for name in sorted(by_file):
            print(f"\n### {name}   ({len(by_file[name])})")
            for cid, token, text in by_file[name]:
                print(f"   {token:34s} {cid:26s} {text}")
        print(f"\n{len(bad)} identifier(s) in {len(by_file)} view(s) name nothing in "
              f"the implementation")

    if declared:
        print("\n### named by a manifest, and by no code path")
        for name, cid, token, text, _ in declared:
            print(f"   {token:34s} {name:34s} {cid:16s} {text}")
        print(f"\n{len(declared)} identifier(s) rest on a declaration alone. A manifest "
              f"key outlives the capability it was written for, so this is not evidence "
              f"the thing exists -- it is evidence somebody once meant it to. Either "
              f"point the diagram at code, or add the token to DECLARED_ONLY with the "
              f"reason the manifest is enough.")

    if eaten:
        print("\n### dropped by the renderer -- use {braces}, not <angles>")
        for name, cid, tag, text in eaten:
            print(f"   {tag:22s} {name:34s} {cid:16s} {text}")
        print(f"\n{len(eaten)} placeholder(s) are in the model and not in the picture")

    if stale:
        print("\n### denies something the implementation now has")
        for name, cid, phrase, evidence, text in stale:
            print(f"   {phrase:18s} {evidence:24s} {name:34s} {cid:16s} {text}")
        print(f"\n{len(stale)} denial(s) are out of date. A denial is exempt from the "
              f"identifier check by construction -- it names the thing it says is absent "
              f"-- so nothing else in this gate can catch it going stale. Redraw the view "
              f"to show the capability, or drop the phrase from DENIABLE if the evidence "
              f"expression no longer proves anything.")

    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
