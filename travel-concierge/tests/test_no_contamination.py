"""The promise ``config.py`` makes in its first paragraph, kept.

Three separate things are called "contamination" in this project and they fail in
different ways, so they are tested separately here:

* **The root application's identifiers.** Another workload lives in the repository
  root. Its Cosmos database, its agent name, its Search indexes and its demo user are
  all real, all deployed, and all reachable with the same credentials we use. A name
  copied out of it is not a cosmetic problem — see :func:`test_the_host_refuses_to_start`
  for what one of them does on a deploy.
* **The sibling solution's identifiers.** Travel and Shopping share an Azure estate and
  are required to be isolated from each other as strictly as either is from the root.
  This half is the one that rots quietly, because the two trees are near-copies and a
  block of text moved between them looks right.
* **The tenant's resource names.** Account names, endpoints, resource groups and the
  subscription id identify a real environment and must not appear in anything that
  ships. These are never written down in this file. They are read from the repository
  root's ``.env`` at test time and every failure message names the *variable* that
  leaked, never its value — a test that prints the thing it is protecting is a worse
  leak than the one it caught.

## Why the matching is anchored

Substring matching gets both of the interesting cases wrong, in opposite directions:

* ``agentic-commerce`` is the root application's Cosmos database *and* a substring of
  this project's own directory name, ``azure-agentic-commerce``. Substring matching
  fails on every file in the repository.
* ``shopping-reviews-idx`` is the root's Search index *and* a suffix of the sibling
  solution's ``ac-shopping-reviews-idx``. Substring matching reports a legitimate name
  as a collision, and cannot tell a real one from it.

So every needle is wrapped in ``(?<![\\w-])`` / ``(?![\\w-])``. Hyphen is included in
the character class on purpose: in this namespace the hyphen is a name-part separator,
not a word boundary, and Python's ``\\b`` treats it as one.
:func:`test_the_matcher_can_tell_our_names_from_theirs` pins both directions, because a
contamination test that cannot detect contamination is worse than no test at all — it
is a green tick over an unexamined tree.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from travel_concierge import config

#: ``tests/`` -> solution root -> project root.
SOLUTION_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = SOLUTION_DIR.parent
SIBLING_DIR = PROJECT_DIR / "shopping-concierge"
#: The repository root *is* the project root. This was ``PROJECT_DIR.parent`` -- the
#: workspace that happened to contain the project while it was being written -- which
#: made the leak scan depend on a directory outside the repository. Publish the project
#: on its own and the needles below stopped being derived, leaving a scan that passed by
#: examining nothing. ``AC_CONTAMINATION_ENV`` in :func:`_tenant_needles` is how to point
#: it at an additional file without committing one.
REPO_ROOT = PROJECT_DIR

#: Directories holding machine-generated or vendored content. Nothing in them is
#: authored here, so a name found inside one is not something anybody can "fix".
#:
#: ``Python`` is a 170 MB CPython install that the Python manager dropped inside each
#: solution folder. Its launcher stubs — ``python.exe.__target__`` and the rest — hold
#: the absolute path of the interpreter they point at, and every absolute path in this
#: checkout runs through a directory whose name is also the root application's Cosmos
#: database. So each stub is a hit that no edit can remove: the only fix would be moving
#: the repository. It is excluded as vendored content, not as an inconvenience, and it
#: is excluded from the Docker build context for a separate and better reason — see
#: ``.dockerignore``.
SKIP_DIRS = frozenset({
    "node_modules", "__pycache__", ".pytest_cache", ".venv", "venv",
    "dist", "build", ".ac-telemetry", ".git", ".mypy_cache", ".ruff_cache",
    "Python",
})

#: Exported rasters and vectors. Excluded because draw.io embeds its icon and font
#: payloads as base64, and base64 of a few hundred kilobytes contains almost any short
#: lowercase string by chance — ``zava`` appears in eleven of the exported SVGs purely
#: as an artefact of the encoding. The authored source of every one of those files is
#: the ``.drawio`` XML sitting next to it, which *is* scanned, so the diagram labels
#: are still covered.
#:
#: ``.pptx`` is excluded for the same reason with a sharper edge: it is a zip, and the
#: first build of the deck reported a hit at byte offset 522749 — a banned identifier
#: appearing inside a *compressed byte run*, which is a false positive that cannot be
#: fixed by editing any slide. Excluding a whole deliverable would leave the deck as the
#: one artefact nothing scanned, so ``build_deck.py`` writes every slide's text to a
#: ``.txt`` sidecar beside the ``.pptx``, and that sidecar *is* scanned by this walk.
#: :func:`test_the_deck_is_scanned_through_its_text_sidecar` is the compensating control
#: that stops the sidecar from silently going missing or stale.
#:
#: ``.mp4`` is the third instance of the same thing and the clearest one. The Travel film
#: is 70 MB of H.264, and this scan reported a hit at byte offset 1259472 — four bytes of
#: a banned name occurring inside a compressed video frame. There is no edit to any scene
#: that removes it, because no scene put it there; at that size a four-character
#: lowercase string is close to certain to occur somewhere by chance. Decoding a video
#: stream as text and reading names out of it does not measure anything.
#:
#: Every word a film actually says is authored in ``scripts/demo_script.py``, every
#: piece of text drawn on a frame comes from ``scripts/build_demo_video.py``, and every
#: heading it shows is in ``blog/media/*-chapters.txt``. All three are scanned by this
#: walk, so the exclusion removes the noise and keeps the signal.
#: :func:`test_the_films_are_scanned_through_their_narration_source` is the compensating
#: control.
SKIP_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".svg", ".ico", ".pdf",
                           ".woff", ".woff2", ".tsbuildinfo", ".pptx", ".mp4"})

#: Two files that cannot be scanned for the names they exist to define.
#:
#: ``package-lock.json`` is resolved by npm from whatever registry the build machine is
#: configured against, so its contents describe that machine rather than this project.
#: :func:`test_the_lockfile_resolves_from_a_public_registry` checks the one property of
#: it that does belong to us.
#:
#: This module, and its twin in the sibling solution, spell out every banned identifier
#: by necessity — a blocklist that scanned itself would report itself. That leaves these
#: two files unpoliced, which is the right trade only because they are where the policy
#: is written rather than where it is applied.
#:
#: ``.env`` is the third, and it is the sharpest: it is where the tenant needles are
#: *read from*, so scanning it reports every one of them as a leak in the file whose
#: whole purpose is to hold them. It is local configuration, excluded by ``.gitignore``,
#: and never part of the deliverable. ``.env.example`` is a different name and stays
#: scanned -- it is committed, and a real value reaching it is precisely the leak this
#: module exists to catch.
SKIP_NAMES = frozenset({"package-lock.json", "test_no_contamination.py", ".env"})


@lru_cache(maxsize=None)
def _unpublished_dirs(base: str) -> frozenset[str]:
    """Directories ``.gitignore`` keeps out of the published repository, as root-relative paths.

    Read rather than listed, because this project already has one place that decides
    what ships — ``.gitignore``, which ``scripts/release_export.py`` obeys and nothing
    else may second-guess — and a copy of that decision here would be a second place to
    disagree with it. The rule this first found is ``/reviewer/``: the independent
    review is internal evidence, so it is not in the export, and a scan named for what
    ships must not be reading it. It failed on exactly that — against a file written by
    the review process, outside this project's control, and not published by it.

    ``.git/info/exclude`` is read as well, because the export reads it (F8): a rule
    that keeps a file out of the release must keep it out of the scan, or the scan
    reports files nobody publishes. It failed on exactly that again, against local
    coordination state and a locked file inside it. The committed ``.gitignore`` carries
    the same rules, so the result is the same in a clean export with no ``.git``.
    Multi-segment rules such as ``/docs/meeting/`` count: Git anchors any pattern with a
    slash before its end, and so does this. A bare ``name/`` matches at every depth and
    does not.

    Only *root-anchored directory* rules count. ``Python/`` and ``node_modules/`` match
    at every depth and are already excluded above for their own reason — being vendored
    rather than being unpublished — and a pattern like ``*.bak`` or ``.env`` says nothing
    about a directory at all. Narrowing to the anchored form is what stops a future
    ignore rule from quietly blanking the walk.

    Narrowing also means there are rules this cannot honour, and the one that matters is
    re-inclusion. ``release_export.py`` selects with ``git ls-files --others
    --exclude-standard`` — real Git, which reads a later ``!/reviewer/`` and puts the
    directory back. This parser would not see it, so the export would ship files this
    scan had decided not to open. Skipping the line is the one outcome with no symptom,
    so it is refused instead.

    Refused *selectively*, though, and the repository is the reason: ``.gitignore``
    already carries ``!.env.example``, re-including one committed file beside the
    ignored ``.env``. A blanket objection to ``!`` failed on the live tree, which is the
    useful kind of over-strictness — it answered a question this was guessing at. A
    negation can only change this result if it names something under a directory the
    result excludes, so that is the test applied. Everything else is a rule about files,
    and this function does not claim to know about files.

    "Names" is a *glob* match, not string equality, and that correction is the whole of
    the second fix here. The first version compared the negation's leading path segment
    to the excluded names directly, so it caught ``!/reviewer/`` and missed
    ``!review*/`` — which real Git honours identically. Measured against git 2.55, with
    ``/reviewer/`` excluded first: ``!/reviewer/``, ``!review*/``, ``!**/reviewer/``,
    ``![r]eviewer/``, ``!Reviewer/`` and ``!*`` each put ``reviewer/private.md`` back
    into ``git ls-files --others --exclude-standard``. A scan that refuses the first and
    accepts the rest is not failing closed; it is failing closed against the one spelling
    somebody already thought of.

    Case-insensitively, because ``core.ignorecase`` is true on the platform this is
    developed on and ``!Reviewer/`` re-includes there. Refusing a case variant that some
    filesystems would ignore is the harmless direction; accepting one they honour is not.

    Deliberately wider than Git in one place: ``!reviewer/private.md`` is refused even
    though Git ignores it, because a file cannot be re-included once its parent directory
    is excluded. That line does nothing, but it reads as though it does, and agreeing
    with Git by accident is not the same as agreeing with it.
    """
    lines: list[str] = []
    for rules in (Path(base) / ".gitignore", Path(base) / ".git" / "info" / "exclude"):
        if rules.is_file():           # neither exists in a synthetic tree or a subfolder
            lines += [line.strip() for line in rules.read_text(encoding="utf-8").splitlines()]
    dirs = frozenset(
        m.group(2)
        for line in lines
        if not line.startswith(("#", "!"))
        and (m := re.fullmatch(r"(/)?([^/*?\[\]]+(?:/[^/*?\[\]]+)*)/", line))
        and (m.group(1) or "/" in m.group(2))
    )

    def reincludes(negation: str, excluded: str) -> bool:
        body = negation[1:]
        segments = [s.lower() for s in body.strip("/").split("/")]
        targets = excluded.lower().split("/")
        if not body.startswith("/") and len(segments) == 1:
            # No slash before the end: Git tries it against every level of the path.
            return any(fnmatch.fnmatchcase(t, segments[0]) for t in targets)
        for pattern, target in zip(segments, targets):
            if pattern == "**":
                return True
            if not fnmatch.fnmatchcase(target, pattern):
                return False
        return True

    contested = sorted(
        line for line in lines
        if line.startswith("!") and any(reincludes(line, name) for name in dirs)
    )
    assert not contested, (
        "this reads anchored directory rules only and does not implement Git "
        "re-inclusion, while the export selects with Git, which does. Refusing to "
        f"derive a scan population that would disagree with what ships: {contested}"
    )
    return dirs


@lru_cache(maxsize=None)
def _text_files(base: str) -> tuple[Path, ...]:
    """Every authored text file under ``base`` that would be published."""
    root = Path(base)
    unpublished = [tuple(d.split("/")) for d in _unpublished_dirs(base)]
    return tuple(
        p for p in sorted(root.rglob("*"))
        if p.is_file()
        and not SKIP_DIRS.intersection(p.parts)
        and not any(p.relative_to(root).parts[:len(d)] == d for d in unpublished)
        and p.suffix.lower() not in SKIP_SUFFIXES
        and p.name not in SKIP_NAMES
    )


def _anchored(needle: str) -> re.Pattern[str]:
    """``needle`` as a whole name, where ``-`` and ``_`` are part of the name."""
    return re.compile(rf"(?<![\w-]){re.escape(needle)}(?![\w-])", re.IGNORECASE)


def _scan(base: Path, needles: dict[str, str],
          allow: dict[str, str] | None = None) -> list[str]:
    """``file:line`` for every occurrence of a needle, with the label that owns it.

    ``needles`` maps the string to look for to a short label used in the failure
    message. ``allow`` maps a project-relative path to the reason that file is
    permitted to contain one.
    """
    allow = allow or {}
    patterns = [(_anchored(n), label) for n, label in needles.items()]
    hits: list[str] = []
    for path in _text_files(str(base)):
        rel = path.relative_to(PROJECT_DIR).as_posix()
        if rel in allow:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            for pattern, label in patterns:
                if pattern.search(line):
                    hits.append(f"{rel}:{i} contains {label}")
    return hits


# --------------------------------------------------------------------------------
# The root application
# --------------------------------------------------------------------------------

#: Identifiers belonging to the application in the repository root. Values, not keys:
#: ``COSMOS_DATABASE`` is a variable both applications legitimately set, while
#: ``agentic-commerce`` is the answer only one of them may give.
#:
#: The hyphenated form of that first entry is therefore *reserved*, including in prose.
#: "Agentic commerce" is this project's whole subject and the phrase has to be usable,
#: so the convention is: the space is the English phrase, the hyphen is somebody else's
#: database. Keeping them distinct is what lets every occurrence of the hyphenated token
#: be treated as a finding instead of triaged by hand.
ROOT_IDENTIFIERS = {
    "agentic-commerce": "the root application's Cosmos database",
    "agentic-commerce-concierge": "the root application's agent and service name",
    "agentic-commerce-tools": "the root application's toolbox",
    "shopping-products-idx": "the root application's product index",
    "shopping-reviews-idx": "the root application's review index",
    "yusuf_rossi_9620": "the root application's retail test user",
    "zava": "the retail MCP server this project deliberately does not use",
    "shopping-bff": "a root application package",
    "mock-payments": "a root application package",
    "RETAIL_MCP_URL": "root retail-MCP configuration",
    "RETAIL_MCP_CONNECTION": "root retail-MCP configuration",
    "RETAIL_MODE": "root retail-MCP configuration",
    "RETAIL_USER_ID": "root retail-MCP configuration",
}


def test_no_root_application_identifier_appears_anywhere_in_the_project():
    """The whole project tree, not just this solution's half.

    Scoped to the project rather than the solution because a root name in the shared
    ``architectures/`` or ``blog/`` folder is the same defect wearing a different hat,
    and because a reviewer running either suite should learn about it.
    """
    hits = _scan(PROJECT_DIR, ROOT_IDENTIFIERS)
    assert not hits, "root application identifiers found:\n  " + "\n  ".join(hits)


def test_the_project_never_imports_the_root_application():
    """No runtime dependency on the application in the repository root.

    The spec's requirement is that these solutions deploy and run without it. An
    ``import`` is the one way that stops being true silently, because the root package
    happens to be importable on this machine.
    """
    root_packages = {"shopping_concierge_root", "shopping_bff", "mock_payments", "toolbox"}
    offenders: list[str] = []
    for path in _text_files(str(PROJECT_DIR)):
        if path.suffix != ".py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:  # pragma: no cover - would fail its own module's tests first
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in root_packages:
                    rel = path.relative_to(PROJECT_DIR).as_posix()
                    offenders.append(f"{rel}:{node.lineno} imports {name}")
    assert not offenders, "\n  ".join(offenders)


# --------------------------------------------------------------------------------
# The sibling solution
# --------------------------------------------------------------------------------

#: Names owned by Shopping. The *word* "shopping" is not contamination — these two
#: solutions are documented side by side and the prose has to be able to say so. Only
#: the identifiers are.
SIBLING_IDENTIFIERS = {
    "ac-shopping": "the Shopping Cosmos database",
    "ac-shopping-tools": "the Shopping toolbox",
    "ac-shopping-catalog-idx": "the Shopping catalogue index",
    "ac-shopping-reviews-idx": "the Shopping review index",
    "ac-shopping-core": "the Shopping evaluation dataset",
    "ac-shopping-quality": "the Shopping rubric",
    "ac-shopping-api": "the Shopping container app",
    "ac-shopping-web": "the Shopping static web app",
    "shopping-concierge-agent": "the Shopping agent and service name",
    "demo-shopper": "the Shopping demo user",
}

#: The single file allowed to name both solutions, and why. Its whole subject is how
#: to separate the two inside one shared Application Insights workspace, which cannot
#: be explained without naming the thing on the other side of the filter.
#: :func:`test_the_only_allowed_sibling_reference_is_still_needed` fails if it stops
#: needing the exemption, so this cannot quietly become a blanket permission.
SIBLING_ALLOWED = {
    "travel-concierge/evaluations/kql/00-telemetry-isolation.kql":
        "documents the telemetry filters that tell the two solutions apart",
}


def test_no_sibling_identifier_leaks_into_this_solution():
    """Shopping's names, inside Travel's tree.

    This is the failure mode the other tests would not catch: the two trees are
    near-copies, so a helper lifted from Shopping arrives looking exactly like it
    belongs — and pointed at Shopping's database.
    """
    hits = _scan(SOLUTION_DIR, SIBLING_IDENTIFIERS, allow=SIBLING_ALLOWED)
    assert not hits, "sibling solution identifiers found:\n  " + "\n  ".join(hits)


def test_the_only_allowed_sibling_reference_is_still_needed():
    """Every exemption must still be earning its place.

    An allowlist that outlives its reason is how a narrow, justified exception becomes
    a hole nobody remembers opening.
    """
    for rel in SIBLING_ALLOWED:
        path = PROJECT_DIR / rel
        assert path.is_file(), f"{rel} is exempted but no longer exists — drop the entry"
        text = path.read_text(encoding="utf-8", errors="replace")
        assert any(_anchored(n).search(text) for n in SIBLING_IDENTIFIERS), (
            f"{rel} no longer mentions the sibling solution, so its exemption in "
            "SIBLING_ALLOWED is dead weight — remove it"
        )


def test_this_solution_never_imports_the_sibling():
    """Isolation is a deployment property, and an import would make it a lie."""
    offenders: list[str] = []
    for path in _text_files(str(SOLUTION_DIR)):
        if path.suffix != ".py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            if any(n.split(".")[0] == "shopping_concierge" for n in names):
                rel = path.relative_to(PROJECT_DIR).as_posix()
                offenders.append(f"{rel}:{node.lineno}")
    assert not offenders, "imports the sibling package at:\n  " + "\n  ".join(offenders)


# --------------------------------------------------------------------------------
# The two solutions' claims on the shared estate
# --------------------------------------------------------------------------------

def _owned_defaults(solution_dir: Path, package: str) -> dict[str, str]:
    """``_OWNED_DEFAULTS`` read out of a config module as text.

    Parsed rather than imported, deliberately. Importing the sibling to compare against
    it would create exactly the dependency :func:`test_this_solution_never_imports_the_sibling`
    exists to forbid, and would do it from inside the test that is meant to be policing
    the boundary.
    """
    source = (solution_dir / "src" / package / "config.py").read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        # Annotated and plain assignment both, because ``_OWNED_DEFAULTS: dict[str, str]``
        # and ``_OWNED_DEFAULTS`` are the same declaration to everyone except ``ast``.
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Assign):
            targets = node.targets
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "_OWNED_DEFAULTS":
                return ast.literal_eval(node.value)
    raise AssertionError(f"{package}.config has no _OWNED_DEFAULTS")


def test_every_name_this_solution_claims_is_inside_its_own_namespace():
    """The defaults are the thing that makes the rest of this file true.

    Every other guard here is a search for names that should not be present. This one
    checks the names that *are* — because a typo in the table would be silently
    correct-looking and would point a container at whatever it named.
    """
    ours = _owned_defaults(SOLUTION_DIR, "travel_concierge")
    namespaces = (f"ac-{config.SOLUTION}", f"{config.SOLUTION}-concierge")
    wrong = {
        key: value for key, value in ours.items()
        if key != "DEMO_USER_ID" and not value.startswith(namespaces)
    }
    assert not wrong, f"outside {namespaces}: {wrong}"
    assert namespaces == config._NAMESPACES, (
        "this test and config disagree about what the namespace is"
    )


def test_the_two_solutions_claim_no_name_in_common():
    """The shared-resource rule, checked as a fact rather than an intention.

    ``DEMO_USER_ID`` is excluded for the reason ``config`` gives: it names a person,
    and a user id partitions data inside one database rather than selecting which
    database to write to. Everything else is an Azure object, and two workloads
    resolving one to the same value is not sharing — for the agent name it is one
    deployment silently replacing the other.
    """
    ours = _owned_defaults(SOLUTION_DIR, "travel_concierge")
    theirs = _owned_defaults(SIBLING_DIR, "shopping_concierge")
    shared = {
        key: ours[key]
        for key in set(ours) & set(theirs)
        if key != "DEMO_USER_ID" and ours[key] == theirs[key]
    }
    assert not shared, f"both solutions resolve these to the same object: {shared}"

    # And the demo users differ anyway, so a shared-Cosmos demo shows two sessions
    # rather than one interleaved one.
    assert ours["DEMO_USER_ID"] != theirs["DEMO_USER_ID"]


def test_the_matcher_can_tell_our_names_from_theirs():
    """Both directions of the substring trap, pinned.

    The first half is the test's own smoke alarm: if anchoring were ever tightened into
    something that matched nothing, every scan above would pass on any tree at all.
    """
    # Names that must be caught, exactly as they would appear in a real file.
    for planted in ("COSMOS_DATABASE=agentic-commerce",
                    "index: shopping-reviews-idx",
                    'agent_name = "agentic-commerce-concierge"'):
        needle = planted.split("=")[-1].split(":")[-1].strip().strip('"')
        assert _anchored(needle).search(planted), f"failed to catch {planted!r}"

    # Names that must not be, because they are ours — or the sibling's legitimate own —
    # and merely look alike.
    assert not _anchored("agentic-commerce").search(
        "/azure-agentic-commerce/travel-concierge"
    ), "the project's own directory name was read as the root database"
    assert not _anchored("shopping-reviews-idx").search(
        "SEARCH_REVIEWS_INDEX=ac-shopping-reviews-idx"
    ), "the sibling's own review index was read as the root's"
    assert not _anchored("ac-travel").search("ac-travelogue-idx")
    assert not _anchored("zava").search("EzAVAlIQAISkIAEJCCBzSHAH")


# --------------------------------------------------------------------------------
# The tenant's own resource names
# --------------------------------------------------------------------------------

#: Variables in the repository root's ``.env`` whose *values* identify a real Azure
#: environment. Model deployment names are excluded on purpose: ``gpt-4.1-mini`` says
#: nothing about whose subscription it runs in, and the documentation is expected to
#: name the models it measured.
TENANT_KEYS = (
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_RESOURCE_GROUP",
    "AZURE_CONTAINER_REGISTRY_NAME",
    "AZURE_CONTAINER_REGISTRY_LOGIN_SERVER",
    "COSMOS_ACCOUNT",
    "COSMOS_ENDPOINT",
    "SEARCH_ENDPOINT",
    "AZURE_AI_PROJECT_ENDPOINT",
    "FOUNDRY_PROJECT_ENDPOINT",
    "AZURE_OPENAI_ENDPOINT",
    "APP_INSIGHTS_RESOURCE_ID",
    "APPLICATIONINSIGHTS_CONNECTION_STRING",
)

#: Path and host segments that carry no tenant information. Without this the scan
#: derives ``https:`` from an endpoint and ``localhost`` from a dev URL, and then
#: reports every file in the project.
GENERIC_SEGMENTS = frozenset({
    "http", "https", "http:", "https:", "localhost", "api", "apis", "projects",
    "providers", "subscriptions", "resourcegroups", "microsoft", "insights",
    "components", "documents", "azure", "com", "net", "org", "io", "search",
    "windows", "openai", "services", "ai", "cognitiveservices", "blob", "core",
    "index", "indexes", "default", "v1", "v2",
})

#: Below this length a derived segment is more likely to be a coincidence than a name.
MIN_NEEDLE = 6


def _is_arm_provider_namespace(candidate: str) -> bool:
    """``Microsoft.Insights`` names a service type, not a tenant.

    A resource id decomposes to ``/subscriptions/<guid>/resourceGroups/<rg>/providers/
    Microsoft.Insights/components/<name>``. Splitting on ``/`` yields the provider
    namespace as a single segment, which ``GENERIC_SEGMENTS`` does not catch even
    though it lists ``microsoft`` and ``insights`` individually.

    Left unhandled, the scan bans the string ``Microsoft.Insights/components`` from the
    whole project — and that is exactly the string an infrastructure template must
    contain in order to assert that it does *not* create an Application Insights
    component. The check fired on the line proving the shared estate was safe.

    The name after the provider namespace belongs to the tenant and is still claimed.
    The namespace itself is identical in every Azure subscription in the world.

    Ask this only about the segment that sits in the provider slot. The first version
    was applied to every value, which turned a positional fact into a prefix rule and
    quietly excused any name at all that began with ``Microsoft.`` — a resource group
    may be called that, and one called that would have walked straight past the scan.
    :func:`_claim_path_segments` supplies the position; this function only recognises
    the shape.
    """
    return candidate.lower().startswith("microsoft.")


def _claim_path_segments(segments: list[str]) -> list[tuple[str, bool]]:
    """Pair each path segment with whether it occupies the ARM provider slot.

    ``/subscriptions/<guid>/resourceGroups/<rg>/providers/Microsoft.Insights/components/<name>``
    has exactly one provider namespace and its position is fixed: the segment directly
    after ``providers``. That is the whole rule, and keeping it here — rather than
    inside the closure that uses it — means it can be read and exercised on its own.
    """
    paired: list[tuple[str, bool]] = []
    previous = ""
    for segment in segments:
        paired.append((segment, previous.strip().lower() == "providers"))
        previous = segment
    return paired


class EvidenceSourceError(RuntimeError):
    """A source the scan was told to read could not be used.

    Raised rather than returned because every caller's correct response is the same one:
    stop, and report nothing. The failure this guards against is not a leak — it is a
    *clean scan produced from less evidence than was asked for*, and that reads exactly
    like a clean scan produced from all of it. Quietly dropping a source somebody named
    turns "no tenant names found" into "no tenant names looked for", and no report
    downstream can tell those two apart.
    """


#: How the scan learned about a source, which is what decides whether its absence is a
#: fault. The root file is a convention: a clean clone genuinely does not have one, and
#: that is a legitimate state to scan in. ``AC_CONTAMINATION_ENV`` is a request, and a
#: request that cannot be honoured is not a legitimate state to report a result from.
_ROOT_SOURCE = "the project-root .env"
_EXTRA_SOURCE = "the file AC_CONTAMINATION_ENV points at"


def _needle_sources() -> list[tuple[Path, str, bool]]:
    """``(path, how to refer to it in a message, whether it was explicitly requested)``.

    No message built from this may contain the path. One of these two files is named by
    whoever ran the scan and may sit anywhere on their machine; the other holds the only
    secret in the system. Naming the variable is enough to act on and gives away nothing.
    """
    sources = [(REPO_ROOT / ".env", _ROOT_SOURCE, False)]

    # One escape hatch, with one job. These needles are deliberately never written down
    # in this repository, so the scan can only protect names it can still read -- and a
    # name that used to live in a configuration file this project no longer has is
    # exactly the name most likely to survive in a document nobody re-checked. Point
    # this at that file and those names are claimed again, without any of them entering
    # the tree. The portability check uses it to scan the published copy against the
    # configuration its documents were originally written under.
    extra = os.environ.get("AC_CONTAMINATION_ENV", "").strip()
    if extra:
        sources.append((Path(extra), _EXTRA_SOURCE, True))
    return sources


def _env_pairs(text: str) -> list[tuple[str, str]]:
    """``KEY=value`` lines as pairs rather than a dict.

    Pairs, because two sources may legitimately disagree about a key and the scan wants
    to claim *both* values. Collapsing them would drop whichever arrived second -- and
    that is the older value, the one already printed in some document.
    """
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            pairs.append((key.strip(), value.strip().strip('"').strip("'")))
    return pairs


def _needles_from(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """``needle -> variable it came from``, for one source's worth of pairs.

    Endpoints and resource ids are decomposed as well as matched whole, because banning
    ``https://<account>.documents.azure.com`` does nothing about a document that names
    ``<account>`` on its own — and the account name is the part a reader recognises.

    One source at a time, so that "this file contributed nothing" is a question with an
    answer. Derived from the concatenation of every source, it is not.
    """
    needles: dict[str, str] = {}

    def claim(candidate: str, key: str, *, provider_slot: bool = False) -> None:
        candidate = candidate.strip()
        if len(candidate) < MIN_NEEDLE:
            return
        if candidate.lower() in GENERIC_SEGMENTS:
            return
        if provider_slot and _is_arm_provider_namespace(candidate):
            return
        needles.setdefault(candidate, key)

    def claim_path(segments: list[str], key: str) -> None:
        for segment, provider_slot in _claim_path_segments(segments):
            claim(segment, key, provider_slot=provider_slot)

    for key, value in pairs:
        if key not in TENANT_KEYS or not value:
            continue
        if value.startswith("http"):
            parsed = urlsplit(value)
            host = parsed.hostname or ""
            if host and not host.replace(".", "").isdigit():
                claim(host.split(".")[0], key)
            claim_path(parsed.path.split("/"), key)
        elif ";" in value and "=" in value:
            # A connection string. Only the parts that identify the *component* — the
            # instrumentation key and the application id. Its two endpoints are regional
            # Azure infrastructure shared by every customer in the region, so the host
            # label they yield is nothing but the region name, and claiming that would
            # ban the word ``eastus2`` from a project whose deployment documentation has
            # to say which region it ran in.
            for part in value.split(";"):
                if "=" not in part:
                    continue
                inner = part.split("=", 1)[1]
                if not inner.startswith("http"):
                    claim(inner, key)
        elif value.startswith("/subscriptions/"):
            claim_path(value.split("/"), key)
        else:
            claim(value, key)
    return needles


def _tenant_needles() -> dict[str, str]:
    """Every tenant name the scan knows about, or an error saying why it knows fewer.

    Two rules, and between them they are the whole difference between a clean clone and
    a run that was asked to read something and could not:

    * a source that was **explicitly requested** must exist and be readable;
    * a source that **exists** must yield at least one name.

    Only one state produces an empty result without raising, and it is the honest one:
    no root ``.env``, no ``AC_CONTAMINATION_ENV``. A clone like that has nothing on the
    machine to leak, so finding nothing is true. A run handed a path it could not open
    is a run that searched for a strictly smaller set of names than it was told to —
    and it would go on to report every file in the tree as clean, in the same words.
    """
    needles: dict[str, str] = {}
    for env_path, description, requested in _needle_sources():
        if not env_path.is_file():
            if requested:
                raise EvidenceSourceError(
                    f"{description} is not a readable file, so the names it was meant "
                    "to contribute are not being searched for. Every scan below would "
                    "still pass, on less evidence than was asked for. Fix the path, or "
                    "unset AC_CONTAMINATION_ENV to scan deliberately without it."
                )
            continue
        try:
            text = env_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise EvidenceSourceError(
                f"{description} exists but could not be read ({type(exc).__name__}), so "
                "the scan is looking for fewer names than it was told to look for."
            ) from exc
        found = _needles_from(_env_pairs(text))
        if not found:
            raise EvidenceSourceError(
                f"{description} yielded no tenant names: it is empty, or it holds none "
                f"of the {len(TENANT_KEYS)} keys names are derived from. Reading it "
                "bought nothing, which is not the same as having no source at all and "
                "must not pass as though it were."
            )
        # First source wins a repeated needle, which keeps the variable attributed to
        # whichever file is most likely to still be in use.
        for needle, key in found.items():
            needles.setdefault(needle, key)
    return needles


#: The one state in which an empty needle set is not a fault, and the only state the
#: skip below is reachable from. Written once and used by both guards so the two cannot
#: drift into describing different conditions.
_UNCONFIGURED_CLONE = (
    "no .env at the project root and AC_CONTAMINATION_ENV unset, so no tenant names "
    "could be derived. Correct for a clean clone -- there is nothing on this machine "
    "to leak -- but it means the scan is NOT evidence that the tree is clean. Set "
    "AC_CONTAMINATION_ENV to get that evidence."
)


def _publication_hits(root: Path, needles: dict[str, str],
                      *, skip: Path | None = None) -> list[str]:
    """``path:line contains the value of KEY`` for everything that ships under ``root``.

    Returned as already-redacted strings, so that no needle can reach a pytest assertion
    rewrite, a traceback, or ``--showlocals``.

    ``root`` is an argument rather than a constant because a scan nobody has ever seen
    fail is not a control. Pointed at a synthetic tree with a name planted in it, this
    is the same walk, the same exclusions and the same matcher, proving they still find
    something — which is the only way the real call's silence means anything.
    """
    resolved_skip = skip.resolve() if skip is not None else None
    hits: list[str] = []
    for path in _text_files(str(root)):
        if resolved_skip is not None and path.resolve() == resolved_skip:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lowered = text.lower()
        for needle, key in needles.items():
            if needle.lower() not in lowered:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if needle.lower() in line.lower():
                    rel = path.relative_to(root).as_posix()
                    hits.append(f"{rel}:{i} contains the value of {key}")
    return hits


def test_the_tenant_scan_has_something_to_look_for():
    """Guard the guard.

    Every derivation rule below is conditional on a variable being present and on a
    segment surviving the generic filter. If both dry up, the scan that follows passes
    by examining nothing — so the count is asserted before the search rather than
    inferred from its silence.

    The skip is reachable from exactly one state now. Every other route to an empty
    needle set — a requested file that is not there, one that cannot be read, one
    holding nothing the scan recognises — raises out of :func:`_tenant_needles` and
    fails here instead. The old message named the unconfigured state in all of those
    cases, and it is the sentence a reader would have used to decide the empty result
    was expected.
    """
    needles = _tenant_needles()
    if not needles:
        pytest.skip(_UNCONFIGURED_CLONE)
    assert len(needles) >= 8, (
        f"only derived {len(needles)} tenant names; the .env format or the key list "
        "has moved and the leak scan is no longer looking at anything"
    )


def test_only_the_provider_slot_escapes_the_tenant_scan(tmp_path, monkeypatch):
    """A name is exempt for where it sits, not for how it starts.

    ``Microsoft.Insights`` has to be ignored: an infrastructure template says it in
    order to assert that it does *not* create a component, and claiming it would fail
    the very line that proves the shared estate is safe. The first version of that
    exemption read the prefix and nothing else, so an ``AZURE_RESOURCE_GROUP`` that
    happened to start ``Microsoft.`` was dropped from the needle list and could then be
    written into any shipped file with nothing to notice.

    Both directions are asserted, because each one is a regression in its own
    direction: loosen it and real names leak, tighten it and the estate-safety
    assertion in the infrastructure template starts failing. The environment here is
    synthetic — the real one holds names that must not be committed as a fixture.
    """
    env = tmp_path / ".env"
    env.write_text(
        "\n".join((
            "AZURE_SUBSCRIPTION_ID=00000000-0000-0000-0000-000000000000",
            # A resource group whose name happens to open like a provider namespace.
            "AZURE_RESOURCE_GROUP=Microsoft.review-rg",
            # The same name inside a resource id, and a component name that also opens
            # with the prefix, with the one genuine namespace sitting between them.
            "APP_INSIGHTS_RESOURCE_ID=/subscriptions/"
            "00000000-0000-0000-0000-000000000000/resourceGroups/Microsoft.review-rg"
            "/providers/Microsoft.Insights/components/Microsoft.review-component",
            # An ordinary value, so a pass cannot mean the scan simply claims less.
            "COSMOS_ENDPOINT=https://reviewneutralaccount.documents.azure.com:443/",
        )),
        encoding="utf-8",
    )
    monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
    # Exactly one source, so a request left in the ambient environment cannot add a
    # needle this control then credits to the file above.
    monkeypatch.delenv("AC_CONTAMINATION_ENV", raising=False)

    needles = _tenant_needles()

    assert "Microsoft.Insights" not in needles, (
        "the provider namespace is identical in every subscription; claiming it bans "
        "the infrastructure line that asserts no component is created"
    )
    assert "Microsoft.review-rg" in needles, (
        "a resource group opening with the provider prefix escaped the scan — the "
        "exemption is reading the prefix instead of the position"
    )
    assert "Microsoft.review-component" in needles, (
        "the name after the namespace belongs to the tenant and must still be claimed"
    )
    assert "reviewneutralaccount" in needles, (
        "an ordinary account name stopped being claimed; the change took too much"
    )


#: A synthetic environment, sized one name above the floor the non-vacuity guard
#: asserts. Every value is invented: the real ones are the thing this module exists to
#: keep out of files like this one. ``AZURE_LOCATION`` is deliberately absent from
#: :data:`TENANT_KEYS` and so contributes nothing.
_CONTROL_ENV = "\n".join((
    "AZURE_SUBSCRIPTION_ID=00000000-0000-0000-0000-000000000000",
    "AZURE_RESOURCE_GROUP=rg-control-alpha",
    "AZURE_CONTAINER_REGISTRY_NAME=crcontrolregistry",
    "COSMOS_ENDPOINT=https://controlcosmosaccount.documents.azure.com:443/",
    "SEARCH_ENDPOINT=https://controlsearchservice.search.windows.net",
    "AZURE_OPENAI_ENDPOINT=https://controlfoundryaccount.openai.azure.com/",
    "FOUNDRY_PROJECT_ENDPOINT=https://controlfoundryaccount.services.ai.azure.com"
    "/api/projects/controlprojectname",
    "APPLICATIONINSIGHTS_CONNECTION_STRING="
    "InstrumentationKey=11111111-2222-3333-4444-555555555555;"
    "IngestionEndpoint=https://controlregion-0.in.applicationinsights.azure.com/;"
    "ApplicationId=66666666-7777-8888-9999-000000000000",
))

#: A name that exists only in a retired configuration file — the case the escape
#: hatch was added for, and the one that goes missing when the hatch fails open.
_RETIRED_NAME = "retiredcontrolaccount"
_RETIRED_ENV = f"COSMOS_ENDPOINT=https://{_RETIRED_NAME}.documents.azure.com:443/\n"


def _control_tree(tmp_path: Path) -> Path:
    """A repository root holding a valid primary source and one document to find."""
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / ".env").write_text(_CONTROL_ENV, encoding="utf-8")
    (root / "docs" / "history.md").write_text(
        f"This was first deployed against {_RETIRED_NAME} and has not been re-checked.\n",
        encoding="utf-8",
    )
    return root


def test_a_requested_source_that_is_missing_stops_the_scan(tmp_path, monkeypatch):
    """The counterexample, reproduced and then blocked.

    A valid primary supplies enough names to clear the floor, the walk finds none of
    them in the tree, and both guards report clean — while the one name the extra
    source was pointed at sits in a document nobody ever searched for it in. Nothing
    about that pass is false; it is simply not the pass that was asked for, and the two
    are written down identically.

    Both halves are asserted, because only the second one gives the first its meaning:
    the request now fails, and without the request this is exactly how clean it looked.
    """
    root = _control_tree(tmp_path)
    monkeypatch.setitem(globals(), "REPO_ROOT", root)
    monkeypatch.setenv("AC_CONTAMINATION_ENV", str(tmp_path / "never-written.env"))

    with pytest.raises(EvidenceSourceError) as raised:
        _tenant_needles()
    assert "AC_CONTAMINATION_ENV" in str(raised.value), (
        "the block has to name the variable: it is the only thing the operator can act on"
    )
    assert _RETIRED_NAME not in str(raised.value), "a message must not carry a name"

    # And the reason it matters. Without the request, the primary alone is enough to
    # pass every existing guard over the same tree.
    monkeypatch.delenv("AC_CONTAMINATION_ENV")
    needles = _tenant_needles()
    assert len(needles) >= 8, "the primary source alone clears the non-vacuity floor"
    assert not _publication_hits(root, needles), (
        "the document is clean against the primary source, which is the whole problem: "
        "the missing source was the only one that knew the name in it"
    )


def test_a_requested_source_that_yields_nothing_stops_the_scan(tmp_path, monkeypatch):
    """Present, readable, and useless. Both ways of being useless.

    An empty file and a file of unrecognised keys are the two shapes this arrives in --
    a path typed one directory too high, or a configuration format that moved on. Both
    leave the run searching for exactly the names the primary already knew, and neither
    is distinguishable from success by anything the scan prints.
    """
    root = _control_tree(tmp_path)
    monkeypatch.setitem(globals(), "REPO_ROOT", root)

    empty = tmp_path / "empty.env"
    empty.write_text("# retired environment\n\n", encoding="utf-8")
    monkeypatch.setenv("AC_CONTAMINATION_ENV", str(empty))
    with pytest.raises(EvidenceSourceError) as raised:
        _tenant_needles()
    assert "AC_CONTAMINATION_ENV" in str(raised.value)

    unrecognised = tmp_path / "unrecognised.env"
    unrecognised.write_text(
        # Real lines, none of them a key names are derived from.
        "AZURE_LOCATION=controlregion\nAC_OFFLINE=1\nLOG_LEVEL=debug\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AC_CONTAMINATION_ENV", str(unrecognised))
    with pytest.raises(EvidenceSourceError) as raised:
        _tenant_needles()
    assert "AC_CONTAMINATION_ENV" in str(raised.value)


def test_a_root_env_that_yields_nothing_stops_the_scan(tmp_path, monkeypatch):
    """A file that is there and says nothing is not the same as no file.

    This is the case that used to fail, then started skipping, and the skip said the
    root ``.env`` was absent. It was not absent; it was sitting in the directory being
    scanned, contributing nothing, and the run reported a clean tree on that basis.
    """
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".env").write_text("AZURE_LOCATION=controlregion\n", encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", root)
    monkeypatch.delenv("AC_CONTAMINATION_ENV", raising=False)

    with pytest.raises(EvidenceSourceError) as raised:
        _tenant_needles()
    assert "project-root .env" in str(raised.value)


def test_an_unconfigured_clone_is_the_only_state_that_skips(tmp_path, monkeypatch):
    """The other side of the same rule, and the reason it is not simply "always fail".

    A clone with no configuration has nothing on the machine to leak. That run has to
    stay usable, it has to say plainly that its silence is not evidence, and it must not
    borrow the same sentence any of the three failures above would have used.
    """
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setitem(globals(), "REPO_ROOT", root)
    monkeypatch.delenv("AC_CONTAMINATION_ENV", raising=False)

    assert _tenant_needles() == {}, "no source, no names, and no error"

    with pytest.raises(pytest.skip.Exception) as skipped:
        test_the_tenant_scan_has_something_to_look_for()
    message = str(skipped.value)
    assert "AC_CONTAMINATION_ENV unset" in message, (
        "the skip has to describe the state it is actually in"
    )
    assert "NOT evidence" in message, (
        "and has to say what the resulting green tick is worth"
    )


def test_both_sources_are_searched_for(tmp_path, monkeypatch):
    """The positive direction: a second source adds names, and they are looked for.

    Without this the three blocks above could be satisfied by a scan that refuses every
    extra source, which would be a worse outcome than the gap they close.
    """
    root = _control_tree(tmp_path)
    retired = tmp_path / "retired.env"
    retired.write_text(_RETIRED_ENV, encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", root)
    monkeypatch.setenv("AC_CONTAMINATION_ENV", str(retired))

    needles = _tenant_needles()
    assert "controlcosmosaccount" in needles, "the primary source stopped contributing"
    assert _RETIRED_NAME in needles, "the requested source contributed nothing"

    hits = _publication_hits(root, needles)
    assert [h.split(":")[0] for h in hits] == ["docs/history.md"], (
        f"expected the planted document and only that: {hits}"
    )
    assert all("value of COSMOS_ENDPOINT" in h for h in hits), (
        "a hit names the variable that leaked and never the value"
    )
    assert all(_RETIRED_NAME not in h for h in hits), "and the message carries no name"


def test_the_env_template_is_scanned_and_the_env_itself_is_not(tmp_path, monkeypatch):
    """The exclusion is exactly six characters wide, in the direction it would fail.

    ``.env`` is skipped because it is where the needles are read from; scanning it
    reports every one of them as a leak in the file whose job is to hold them. The
    template beside it is committed, is the file most likely to get filled in from a
    working environment, and differs from the excluded one by a suffix. So the same
    value is put in both and the walk must report it once, from the template.
    """
    root = _control_tree(tmp_path)
    leaked = "COSMOS_ENDPOINT=https://controlcosmosaccount.documents.azure.com:443/\n"
    (root / ".env.example").write_text(leaked, encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", root)
    monkeypatch.delenv("AC_CONTAMINATION_ENV", raising=False)

    hits = _publication_hits(root, _tenant_needles())
    assert [h.split(":")[0] for h in hits] == [".env.example"], (
        f"the template is the file that ships and the one beside it is not: {hits}"
    )


def test_no_tenant_resource_name_appears_in_anything_that_ships():
    """Amendment 2, enforced: documentation names roles, never the estate.

    The failure message carries the file, the line and the *variable* — never the
    matched text. One of these variables is the only secret in the system, and a
    test that echoed it into a CI log to prove it had been echoed somewhere else
    would be the larger leak of the two.
    """
    needles = _tenant_needles()
    if not needles:
        pytest.skip(_UNCONFIGURED_CLONE)

    hits = _publication_hits(PROJECT_DIR, needles, skip=Path(__file__))
    assert not hits, (
        "tenant resource names leaked into the deliverable:\n  " + "\n  ".join(hits)
    )


def test_the_unpublished_exclusion_is_the_publication_contract(tmp_path):
    """``reviewer/`` is skipped because ``.gitignore`` skips it, and for no other reason.

    An exclusion added to a leak scan is the most dangerous edit this module can take,
    because it makes the scan quieter and quieter is what it looks like when it is
    working. So this pins the exclusion from both ends. On the real tree: the rule is
    still there and it is still the only one of its kind — if the review is ever
    published, the first assertion fails and the scan goes back to covering it. On a
    synthetic tree: the derivation is anchored at the root, so a directory that merely
    shares the name stays scanned, and it reads directory rules only, so no future
    ``*.bak`` or ``.env`` line can widen it.

    The proof that something is actually being excluded lives on the synthetic tree, and
    that is the correction. It used to require the real ``reviewer/`` to exist with
    Markdown in it — true in this working copy, false in a clean export, where the
    directory is absent *because the exclusion worked*. So the assertion that the
    control was measuring something failed exactly when the thing it measured had done
    its job, and it failed in the one population R02 exists to check. A portability test
    has to hold in both populations; this one held only in the developer's.
    """
    # Widened from {"reviewer"} for F8, each for the reason given beside it in .gitignore:
    # docs/meeting/ and the external reviewer's working folder are Microsoft internal and
    # never published; .agents/, .claude/ and .codex/ are local multi-agent tooling state
    # (machine-specific, and .agents/ holds a lock file the walk cannot open). Each is in
    # the committed .gitignore, so a clean export derives the same set without a .git.
    assert _unpublished_dirs(str(PROJECT_DIR)) == {
        "reviewer", "docs/meeting", "docs/showcase/reviews/codex-review",
        ".agents", ".claude", ".codex",
    }, "the set of unpublished directories changed, and so did what this scan covers"
    scanned = {p.relative_to(PROJECT_DIR).as_posix() for p in _text_files(str(PROJECT_DIR))}
    assert not any(s.startswith("reviewer/") for s in scanned), (
        "the rule was read and then not applied"
    )
    review = PROJECT_DIR / "reviewer"
    if review.is_dir():
        # Development tree. The directory is present, so the walk has something to step
        # over and must be seen stepping over it. In an export it is simply gone, which
        # is the same contract observed from the far side — neither state is asserted to
        # be the expected one, because both are correct in their own population.
        assert any(review.rglob("*.md")), "the private review directory is here but empty"

    root = tmp_path / "repo"
    (root / "reviewer").mkdir(parents=True)
    (root / "docs" / "reviewer").mkdir(parents=True)
    (root / ".gitignore").write_text(
        "/reviewer/\n"            # anchored directory -- the only form that counts
        "node_modules/\n"         # matches at every depth; excluded above, as vendored
        "/presentations/*.pdf\n"  # anchored, but a glob rather than a directory
        "*.bak\n"
        ".env\n",
        encoding="utf-8",
    )
    for rel in ("keep.md", "reviewer/hidden.md", "docs/reviewer/kept.md"):
        (root / rel).write_text("nothing in particular\n", encoding="utf-8")

    assert _unpublished_dirs(str(root)) == {"reviewer"}, "a rule that names no directory leaked in"
    assert (root / "reviewer" / "hidden.md").is_file(), (
        "nothing is being excluded here, so this control is measuring nothing"
    )
    walked = {p.relative_to(root).as_posix() for p in _text_files(str(root))}
    assert walked == {".gitignore", "keep.md", "docs/reviewer/kept.md"}, (
        f"the exclusion holds at the root and nowhere else: {sorted(walked)}"
    )


def test_an_ignore_rule_this_parser_cannot_honour_fails_closed(tmp_path):
    """A re-inclusion makes this scan and the real export disagree, so it is refused.

    ``scripts/release_export.py`` selects with ``git ls-files --others
    --exclude-standard``. That is Git, and Git reads ``!/reviewer/`` as putting the
    directory back. The derivation above reads anchored directory rules and nothing
    else, so it would not see the line: Git ships ``reviewer/private.md`` and the scan
    still believes the directory is unpublished and never opens it. Every contract test
    in this module passes while a file leaves the building unread.

    Of the three ways to handle a rule this cannot implement, ignoring it is the only
    one with no symptom. Implementing Git's pattern semantics here would be a second
    copy of the publication contract, which is the thing this module exists not to keep.
    So it fails closed, loudly, on the rule — rather than quietly, on the population.

    The second half is why the refusal is scoped rather than blanket. This project's own
    ``.gitignore`` re-includes ``.env.example`` beside the ignored ``.env``, and that
    says nothing about any directory. Objecting to it would make the check fail on the
    tree it is meant to protect, which is the failure mode that gets a check deleted.

    The spellings below are not a list of things Git *might* do. Each was run against
    git 2.55 in a throwaway repository, with ``/reviewer/`` excluded and
    ``reviewer/private.md`` on disk, and each one put that file back into ``git ls-files
    --others --exclude-standard``. ``!/reviewer/`` was already refused; the other four
    were not, and that is the gap this closes. A refusal that only recognises the
    spelling somebody already thought of is not a fail-closed check.
    """
    # Every one of these re-includes under real Git, so every one must be refused.
    reincluding = [
        "!/reviewer/",      # the literal form, refused since the first version
        "!review*/",        # a glob on the directory name -- the residual case
        "!**/reviewer/",    # leading `**`, which matches any first segment
        "![r]eviewer/",     # a character class, which fnmatch also expands
        "!Reviewer/",       # honoured wherever core.ignorecase is true, as it is here
        "!*",               # re-includes everything, this directory included
    ]
    for i, rule in enumerate(reincluding):
        root = tmp_path / f"reinclude{i}"
        (root / "reviewer").mkdir(parents=True)
        (root / "reviewer" / "private.md").write_text("private\n", encoding="utf-8")
        (root / ".gitignore").write_text(f"/reviewer/\n{rule}\n", encoding="utf-8")
        with pytest.raises(AssertionError, match="re-inclusion"):
            _unpublished_dirs(str(root))

    # Naming a path inside the excluded directory is refused too. Git would not honour
    # it either — a file cannot be re-included once a parent directory is excluded — but
    # agreeing with Git by accident is not the same as agreeing with it.
    nested = tmp_path / "nested"
    (nested / "reviewer").mkdir(parents=True)
    (nested / ".gitignore").write_text("/reviewer/\n!reviewer/private.md\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="re-inclusion"):
        _unpublished_dirs(str(nested))

    # The other direction, and it is the one that keeps this usable. A negation that
    # touches no excluded directory is none of this function's business — including a
    # glob, so the widened matching above cannot creep into a blanket objection to `!`.
    # The first rule here is the real repository's, and a blanket refusal failed on it.
    for i, rule in enumerate(("!.env.example", "!*.example", "!docs/**")):
        plain = tmp_path / f"allowed{i}"
        (plain / "reviewer").mkdir(parents=True)
        (plain / ".gitignore").write_text(f"/reviewer/\n.env\n{rule}\n", encoding="utf-8")
        assert _unpublished_dirs(str(plain)) == {"reviewer"}, (
            f"{rule!r} says nothing about an excluded directory and must be left alone"
        )


def test_the_local_exclude_file_counts_as_the_export_reads_it(tmp_path):
    """F8: ``.git/info/exclude`` is part of what the export honours, so the scan reads it.

    Anchored there means a leading slash or a slash before the end, as Git reads it; a
    bare ``name/`` matches at every depth and stays scanned. A re-inclusion in either
    file still fails closed, including one aimed at a nested excluded directory.
    """
    root = tmp_path / "repo"
    (root / ".git" / "info").mkdir(parents=True)
    (root / ".gitignore").write_text("/reviewer/\n", encoding="utf-8")
    (root / ".git" / "info" / "exclude").write_text(
        "# comment/\n"
        "docs/meeting/\n"        # a slash before the end anchors it
        "state/\n",              # matches at every depth: not a root directory rule
        encoding="utf-8",
    )
    for rel in ("keep.md", "docs/meeting/notes.md", "docs/other.md", "state/kept.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("nothing in particular\n", encoding="utf-8")

    assert _unpublished_dirs(str(root)) == {"reviewer", "docs/meeting"}
    walked = {p.relative_to(root).as_posix() for p in _text_files(str(root))}
    assert "docs/meeting/notes.md" not in walked
    assert {"keep.md", "docs/other.md", "state/kept.md"} <= walked

    for i, rule in enumerate(("!docs/**", "!meeting/", "!/docs/meeting/")):
        tree = tmp_path / f"reinclude{i}"
        (tree / ".git" / "info").mkdir(parents=True)
        (tree / ".git" / "info" / "exclude").write_text(f"docs/meeting/\n{rule}\n",
                                                        encoding="utf-8")
        with pytest.raises(AssertionError, match="re-inclusion"):
            _unpublished_dirs(str(tree))


def test_the_scan_covers_the_files_that_matter():
    """Non-vacuity for the tree walk itself.

    The exclusion list is long and every entry is defensible, which is precisely how a
    walk ends up excluding the thing it was built to inspect. This pins the shape of
    what remains: the source, the diagrams' authored XML, the queries and the prose.
    """
    scanned = {p.relative_to(PROJECT_DIR).as_posix() for p in _text_files(str(PROJECT_DIR))}
    assert len(scanned) >= 100, f"only {len(scanned)} files scanned"
    assert "travel-concierge/src/travel_concierge/config.py" in scanned
    assert "shopping-concierge/src/shopping_concierge/config.py" in scanned

    suffixes = {Path(p).suffix for p in scanned}
    for required in (".py", ".tsx", ".md", ".drawio", ".kql"):
        assert required in suffixes, f"no {required} file reached the scan"

    # The exports are excluded; their source is not.
    assert not any(p.endswith(".svg") for p in scanned)
    assert any(p.endswith(".drawio") for p in scanned)


def test_the_deck_is_scanned_through_its_text_sidecar():
    """``.pptx`` is skipped, so prove the thing that replaced it is actually there.

    Adding a suffix to :data:`SKIP_SUFFIXES` is the cheapest way in this repository to
    make a failure disappear without fixing anything, and the deck is the one deliverable
    written for an audience outside the building — exactly the file a leak would matter
    most in. So the exclusion is only defensible while the sidecar exists, is not empty,
    and is no older than the deck it claims to describe.

    Content equivalence is checked by ``presentations/check_deck.py``, which opens the
    deck properly; this asserts the cheap properties that can be asserted without
    depending on ``python-pptx`` from inside the test suite.
    """
    decks = sorted((PROJECT_DIR / "presentations").glob("*.pptx"))
    assert decks, "no deck found: the sidecar rule has nothing to protect"

    for deck in decks:
        sidecar = deck.with_suffix(".txt")
        rel = sidecar.relative_to(PROJECT_DIR).as_posix()
        assert sidecar.exists(), (
            f"{deck.name} is excluded from the scan but {rel} does not exist — "
            f"nothing is checking the slides. Run presentations/build_deck.py."
        )
        text = sidecar.read_text(encoding="utf-8")
        assert len(text) > 2000, f"{rel} holds only {len(text)} chars: not a whole deck"
        assert text.count("--- slide ") >= 20, f"{rel} covers too few slides"
        assert sidecar.stat().st_mtime >= deck.stat().st_mtime - 1, (
            f"{rel} is older than {deck.name}: the deck was rebuilt or edited by hand "
            f"and the text the scan reads is stale"
        )

        scanned = {p.resolve() for p in _text_files(str(PROJECT_DIR))}
        assert sidecar.resolve() in scanned, f"{rel} exists but the walk skips it"


#: Where a film's words actually come from, in readable form. The films themselves are
#: excluded from the scan (see :data:`SKIP_SUFFIXES`), so these are the files that have
#: to stay inside it.
#:
#: Both, not either. The first pointed only at the renderer, which was wrong in the way
#: that matters: ``build_demo_video.py`` draws the on-screen text but *imports* every
#: spoken sentence from ``demo_script.py``, so a guard naming only the renderer would
#: have gone on passing with the narration itself removed from the walk.
NARRATION_SOURCES = (
    "scripts/demo_script.py",        # every sentence the films speak
    "scripts/build_demo_video.py",   # every piece of text drawn on a frame
)


def test_the_films_are_scanned_through_their_narration_source():
    """``.mp4`` is skipped, so prove the readable originals are still in the scan.

    The same argument as the deck, and for the same reason: an exclusion is only
    defensible while something real replaces it. A film is not a document — it is a
    rendering of things that *are* documents. Every sentence it speaks is a string
    literal in ``scripts/demo_script.py``, every caption and heading it draws comes from
    ``scripts/build_demo_video.py``, and its chapter list is
    ``blog/media/<stem>-chapters.txt``. If a banned name ever reaches a film, it reaches
    it through one of those, and all of them are ordinary text files the walk reads.

    So this asserts the properties that make the exclusion honest: each narration source
    is present *and scanned*, each film has a chapter sidecar, and that sidecar is not
    stale. The staleness check is the one that matters — a film re-rendered from edited
    narration with the old sidecar left behind is precisely the state in which the scan
    would be reading text that no longer matches what plays.

    What this does *not* assert is that the film decodes, plays, or tells the story its
    chapters claim. That is the media review's business, not the contamination scan's.
    """
    scanned = {p.resolve() for p in _text_files(str(PROJECT_DIR))}

    for rel_source in NARRATION_SOURCES:
        source = PROJECT_DIR / rel_source
        assert source.exists(), (
            f"{rel_source} is missing — .mp4 is excluded from the scan on the grounds "
            f"that this file carries part of what a film says in readable form, and it "
            f"does not exist."
        )
        assert source.resolve() in scanned, (
            f"{rel_source} exists but the walk skips it: nothing is reading words that "
            f"reach a film through it."
        )

    films = sorted((PROJECT_DIR / "blog" / "media").glob("*.mp4"))
    assert films, "no film found: the sidecar rule has nothing to protect"

    for film in films:
        sidecar = film.with_name(film.stem + "-chapters.txt")
        rel = sidecar.relative_to(PROJECT_DIR).as_posix()
        assert sidecar.exists(), (
            f"{film.name} is excluded from the scan but {rel} does not exist — "
            f"nothing is checking what it shows. Run scripts/build_demo_video.py."
        )
        text = sidecar.read_text(encoding="utf-8").strip()
        assert text, f"{rel} is empty: the chapter list says nothing about the film"
        assert sidecar.resolve() in scanned, f"{rel} exists but the walk skips it"
        assert sidecar.stat().st_mtime >= film.stat().st_mtime - 1, (
            f"{rel} is older than {film.name}: the film was re-rendered and the text "
            f"the scan reads no longer describes what plays"
        )


#: Every exemption from :func:`_text_files`, restated here so that adding one is a
#: deliberate act with a reason beside it rather than the cheapest way to turn a red test
#: green. Each entry above carries that reason in a comment; this list is what makes the
#: comment mandatory.
#:
#: F23 is why it exists. The checker written to enforce the no-tenant-names rule was
#: itself written with those names hardcoded, so the only file under ``presentations/``
#: that carried them was the file asserting nothing did. The gate caught it — but the
#: reasoning that would have *buried* it was one line long and sounds reasonable out
#: loud: "it is only a checker, exempt it." Nothing structural stood in the way of that.
#: This does.
EXPECTED_EXEMPTIONS: dict[str, frozenset[str]] = {
    "SKIP_DIRS": frozenset({
        "node_modules", "__pycache__", ".pytest_cache", ".venv", "venv",
        "dist", "build", ".ac-telemetry", ".git", ".mypy_cache", ".ruff_cache",
        "Python",
    }),
    "SKIP_SUFFIXES": frozenset({
        ".png", ".jpg", ".jpeg", ".svg", ".ico", ".pdf",
        ".woff", ".woff2", ".tsbuildinfo", ".pptx", ".mp4",
    }),
    # .env is the third. It is local configuration, excluded by .gitignore, never part
    # of the deliverable, and -- decisively -- it is the file the tenant needles are read
    # *from*, so scanning it reports every one of them as a leak. The compensating control
    # is the same shape as .pptx's text sidecar: .env.example is a different name, is
    # committed, and stays scanned, so a real value reaching the published template still
    # fails. See _tenant_needles.
    "SKIP_NAMES": frozenset({"package-lock.json", "test_no_contamination.py", ".env"}),
}

#: Files that enforce this repository's rules, as distinct from the deliverables the
#: rules are enforced on. A leak in one of these is worse than a leak in a slide: the
#: slide is wrong, the tool is wrong *and* says everything is right.
TOOLS_THAT_MUST_BE_SCANNED = (
    "presentations/build_deck.py",
    "presentations/check_deck.py",
    "architectures/check_diagrams.py",
    "travel-concierge/scripts/check_name_collisions.py",
    "shopping-concierge/scripts/check_name_collisions.py",
)


def test_no_exemption_is_added_to_the_scan_without_a_reason_written_down():
    """F23's structural half: the exclusion list is a ratchet, not a convenience.

    Compared by equality in both directions. An arrival fails, which is the point. A
    *departure* fails too — if a suffix stops needing exemption, the comment explaining
    why it was exempt is now describing something that is not true, and that comment is
    the only record of a real decision about base64 and DEFLATE false positives.
    """
    live = {
        "SKIP_DIRS": SKIP_DIRS,
        "SKIP_SUFFIXES": SKIP_SUFFIXES,
        "SKIP_NAMES": SKIP_NAMES,
    }
    for name, expected in EXPECTED_EXEMPTIONS.items():
        added = sorted(live[name] - expected)
        assert not added, (
            f"{added} were added to {name}, which removes files from the contamination "
            f"scan. That is the cheapest way in this repository to make a failure "
            f"disappear without fixing anything. If the exemption is right, say why "
            f"beside {name} and add it to EXPECTED_EXEMPTIONS; if a whole deliverable "
            f"is being excluded, it needs a compensating control the way .pptx has the "
            f"text sidecar."
        )
        removed = sorted(expected - live[name])
        assert not removed, (
            f"{removed} no longer need exempting from {name} — strike them here too, "
            f"and delete the comment above that explains an exemption that is gone."
        )


def test_the_tools_that_enforce_the_rules_are_themselves_scanned():
    """The other half of F23: a checker is a file like any other.

    ``test_no_contamination.py`` is the one module the walk cannot read, because a
    blocklist that scanned itself would report itself. That exemption is narrow and
    deliberate, and the failure mode is that it looks like a precedent. It is not one.
    Every other tool in the repository — the deck generator, both checkers, the
    collision scripts — is an ordinary file inside the scan, and this fails if any of
    them stops being one.
    """
    scanned = {p.relative_to(PROJECT_DIR).as_posix() for p in _text_files(str(PROJECT_DIR))}

    for tool in TOOLS_THAT_MUST_BE_SCANNED:
        assert (PROJECT_DIR / tool).exists(), (
            f"{tool} has moved or been renamed; update TOOLS_THAT_MUST_BE_SCANNED "
            f"rather than dropping it, or the coverage claim above goes quietly hollow"
        )
        assert tool in scanned, (
            f"{tool} enforces a rule and is not covered by the scan that enforces the "
            f"same rule on everything else. F23 was exactly this file class."
        )

    # The narrow exemption, stated positively so it cannot widen by accident.
    assert SKIP_NAMES == {"package-lock.json", "test_no_contamination.py", ".env"}, (
        "SKIP_NAMES has grown. Only three files may be unscannable: the lockfile, whose "
        "contents describe the build machine; this module, which spells out the banned "
        "identifiers by necessity; and the project root's .env, which is where those "
        "identifiers are read from and which never ships. Each of the three is a file "
        "about the build or the scan. A *deliverable* does not belong here -- if one "
        "needs excluding it needs a compensating control, the way .pptx has its text "
        "sidecar and .env has .env.example."
    )


# --------------------------------------------------------------------------------
# Contamination that arrives through the build
# --------------------------------------------------------------------------------

#: The only tarball host a committed lockfile may name.
#:
#: Stated as the one permitted value rather than as a list of forbidden ones, for the
#: same reason ``config.foreign_names`` is a namespace check rather than a blocklist: a
#: list of other people's feed hostnames goes stale, and says nothing about the feed
#: nobody thought to add.
PUBLIC_REGISTRY_HOST = "registry.npmjs.org"


def test_the_lockfile_resolves_from_a_public_registry():
    """A lockfile that only installs on the machine that wrote it is not a deliverable.

    ``npm`` records the *host it fetched from*, not the canonical one. Generated behind
    a corporate proxy, every ``resolved`` URL points at an internal feed, and ``npm ci``
    then fails with a 401 for anyone without access to it — on a repository whose whole
    purpose is to be handed to somebody else.

    The public host is also the portable one rather than merely the open one: npm's
    ``replace-registry-host`` defaults to ``npmjs``, meaning a ``registry.npmjs.org``
    URL is rewritten to whatever registry the installing machine has configured. So this
    form works behind the same proxy *and* outside it, while the proxy's own URL works
    only behind it.
    """
    locks = sorted(PROJECT_DIR.glob("*-concierge/web/package-lock.json"))
    assert locks, "no lockfile found — this test has stopped checking anything"

    problems: list[str] = []
    for lock in locks:
        data = json.loads(lock.read_text(encoding="utf-8"))
        rel = lock.relative_to(PROJECT_DIR).as_posix()
        resolved = 0
        for name, package in data.get("packages", {}).items():
            url = package.get("resolved", "")
            if not url:
                # The root project itself has no tarball. Anything else without one
                # would be resolved from a path or a git ref.
                if name:
                    problems.append(f"{rel}: {name} has no resolved URL")
                continue
            resolved += 1
            host = url.split("/")[2] if url.startswith("http") else url
            if host != PUBLIC_REGISTRY_HOST:
                problems.append(f"{rel}: {name} resolves from {host}")
            if not package.get("integrity"):
                # Without this npm has nothing to verify the download against, and the
                # host swap above would become a way to substitute contents.
                problems.append(f"{rel}: {name} has no integrity hash")
        assert resolved > 50, f"{rel} only pins {resolved} packages"

    assert not problems, "lockfiles are not portable:\n  " + "\n  ".join(problems[:20])


# --------------------------------------------------------------------------------
# Contamination arriving at runtime rather than in a file
# --------------------------------------------------------------------------------

def test_a_clean_environment_resolves_every_name_into_our_namespace(monkeypatch):
    """The defaults do their job when nothing is in the way.

    Asserts the values that were actually resolved, not just that the complaint list is
    empty: an empty list is also what you get from a process where none of these
    variables is set at all, which would make the check vacuous exactly when it matters.
    """
    for key in config._NAMESPACED_KEYS:
        monkeypatch.delenv(key, raising=False)
    # ``load_env`` runs once at import, so clearing the variables it populated needs it
    # run again — which is the point: this exercises the ``setdefault`` sweep itself,
    # from the same empty starting state a fresh container has.
    config.load_env()
    config.reset_settings()
    cfg = config.settings()

    assert cfg.foreign_names() == []
    assert os.environ["COSMOS_DATABASE"] == "ac-travel"
    assert os.environ["FOUNDRY_AGENT_NAME"] == "travel-concierge-agent"


def test_a_root_value_in_the_shell_is_reported_as_foreign(monkeypatch):
    """The route ``_OWNED_DEFAULTS`` cannot close.

    The defaults are applied with ``setdefault``, so they lose to anything already in
    the process environment — correctly, because that is how a hosting runtime passes
    configuration in. The cost is that the root application's own documented setup step,
    ``set -a; . ./.env``, exports its database and agent name into the shell and every
    subsequent process inherits them.
    """
    monkeypatch.setenv("COSMOS_DATABASE", "agentic-commerce")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "agentic-commerce-concierge")
    config.reset_settings()

    foreign = config.settings().foreign_names()
    assert "COSMOS_DATABASE=agentic-commerce" in foreign
    assert "FOUNDRY_AGENT_NAME=agentic-commerce-concierge" in foreign


def test_a_root_toolbox_name_is_reported_as_foreign(monkeypatch):
    """The toolbox is the collision with the widest blast radius after the agent.

    Two workloads resolving ``TOOLBOX_NAME`` to the same value do not get an error.
    They get one registration overwriting the other, and an agent calling tools whose
    schemas belong to a different domain.
    """
    monkeypatch.setenv("TOOLBOX_NAME", "agentic-commerce-tools")
    config.reset_settings()
    assert "TOOLBOX_NAME=agentic-commerce-tools" in config.settings().foreign_names()


def test_a_sibling_value_in_the_shell_is_reported_as_foreign(monkeypatch):
    """Shopping's database is as wrong here as the root's.

    Worth its own case because it is the one a namespace check could plausibly get
    wrong: ``ac-shopping`` and ``ac-travel`` share a prefix, and a check written against
    ``ac-`` rather than against the full namespace would wave this through.
    """
    monkeypatch.setenv("COSMOS_DATABASE", "ac-shopping")
    config.reset_settings()
    assert "COSMOS_DATABASE=ac-shopping" in config.settings().foreign_names()


def test_the_demo_user_is_not_treated_as_a_resource_name(monkeypatch):
    """``DEMO_USER_ID`` is excluded from the namespace check, on purpose.

    It names a person rather than an Azure object. A user id selects a partition inside
    a database that has already been chosen; it cannot reach across one. Failing a
    start-up because two demos share a traveller id would be a false alarm, and false
    alarms are how a real one gets switched off.
    """
    monkeypatch.setenv("DEMO_USER_ID", "someone-elses-demo-user")
    config.reset_settings()
    assert config.settings().foreign_names() == []


@pytest.mark.asyncio
async def test_the_host_refuses_to_start(monkeypatch):
    """The one place this has to be fatal rather than reported.

    ``host.serve`` is the process that calls ``create_version``, and that call upserts
    on the agent name across the whole Foundry data plane. Starting under a foreign name
    does not fail: it replaces somebody else's deployed agent, returns success, and the
    first sign of trouble is their agent answering travel questions.
    """
    from travel_concierge import host

    monkeypatch.delenv("AC_OFFLINE", raising=False)
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "agentic-commerce-concierge")
    monkeypatch.setenv("AZURE_AI_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p")
    monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT_NAME", "test-model")
    config.reset_settings()

    with pytest.raises(SystemExit) as caught:
        await host.serve()

    message = str(caught.value)
    assert "another workload" in message
    assert "FOUNDRY_AGENT_NAME=agentic-commerce-concierge" in message
    # The message has to say how the name got here, because the file the reader will
    # go and check is not the file it came from.
    assert ".env" in message and "shell environment" in message


@pytest.mark.asyncio
async def test_the_health_endpoint_reports_rather_than_refuses(monkeypatch):
    """The API's blast radius is smaller, so its response is different.

    This process writes itineraries. Locking a reviewer out of the endpoint that would
    have told them their database was wrong helps nobody; naming it in the payload does.
    """
    monkeypatch.setenv("COSMOS_DATABASE", "agentic-commerce")
    config.reset_settings()

    from fastapi.testclient import TestClient

    from travel_concierge import api

    with TestClient(api.app) as client:
        body = client.get("/api/health").json()

    assert "COSMOS_DATABASE=agentic-commerce" in body["foreign_names"]
