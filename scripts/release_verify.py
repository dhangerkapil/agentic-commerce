"""Prove the exported project works with nothing around it.

Run from inside a copy produced by ``release_export.py``. Every check answers the same
question from a different angle: does this project need anything that is not in it?

    python scripts/release_verify.py              # the checks that need no install
    python scripts/release_verify.py --full       # plus install, tests and UI builds

Checks, in the order they run:

1. **manifest**   every file matches the checksum recorded at export, and no file has
                  appeared that the manifest does not list. A copy that drifted between
                  export and verification would make every later result unattributable.
2. **boundary**   nothing above the exported root except the sentinel, and the project
                  does not reach outside itself by absolute path.
3. **sentinel**   the negative control. The sentinel is first checked against the
                  manifest's key list and digest, then both solutions load their
                  configuration in a scrubbed subprocess with it sitting one level up; no
                  sentinel value may appear in the resolved settings, and the canary key
                  may not appear in the environment. **A missing, empty, incomplete or
                  edited sentinel is a failure**, not a pass: a control that is not there
                  cannot be passed, and one that has been emptied passes for free.
4. **links**      every local Markdown/HTML target resolves inside the exported root.
5. **declared**   every third-party module the shipped source imports comes from a
                  distribution the manifest names. Needs no network and no install, which
                  is why it runs by default: an install proves the declared packages can be
                  *fetched*, and is silent about packages the code needs and the manifest
                  never mentions -- on the machine doing the proving, those are already
                  there.
6. **install**    (``--full``) a fresh virtual environment built from the retained
                  manifests only, then the regression suites.
7. **ui**         (``--full``) ``npm ci && npm run build`` for both front ends, from the
                  retained lockfiles.

Results print as PASS / FAIL / BLOCKED. BLOCKED means a prerequisite is genuinely absent
here (no npm, no network) and is reported as itself rather than folded into either of the
other two -- an unrun check is not a passed one.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "release-manifest.json"

PASS, FAIL, BLOCKED = "PASS", "FAIL", "BLOCKED"

#: Absolute user-home paths. Matching is only the first half of the question — see
#: :data:`FIXTURE_EXEMPTIONS` for the half that decides whether a match is a leak.
#:
#: Four spellings, because a home directory has more than one on this platform and a
#: scanner that knows only the first is a scanner that reports clean for the wrong reason.
#: The drive-letter and POSIX forms were here from the start. The other two were not, and
#: the repository's own shell scripts are what showed it: this project is developed under
#: Git Bash, where an absolute Windows path is spelled with the drive as a leading path
#: segment rather than a prefix, and that spelling has no colon for the first alternative
#: to find. Cygwin's ``/cygdrive`` prefix is the same omission one layer further out. Both
#: are added here rather than left to the reviewer, because the form a leak happens to be
#: written in is not a property of whether it is a leak.
DEVELOPER_PATH = re.compile(
    r"(?:[A-Za-z]:[\\/]Users[\\/]|/home/|/cygdrive/[A-Za-z]/|/[A-Za-z]/Users/)"
    r"[^\s\"'<>|,;)\]}]*", re.I)


#: Every absolute-home literal allowed to ship, named exactly, as (file, literal) pairs.
#:
#: Not every string shaped like a home directory is a leak. Both ``test_api.py`` files
#: assert that an exception detail containing ``C:/Users/someone/secret/path.py`` is never
#: shown to a shopper — the fabricated path *is the input to the redaction test*, and
#: rewriting it to satisfy a scanner would weaken the test that enforces the very property
#: the scanner is looking for. The two in this file are the scanner matching its own
#: pattern source and the sentence above.
#:
#: The list is exact pairs rather than a rule, and an earlier rule is why. That version
#: exempted any path naming an account that does not exist on the machine running the
#: check, on the reasoning that such a path names nobody. It does not follow: absence here
#: says nothing about whether the path is a fixture or a real dependency on somebody else's
#: laptop, so a required config file under a second developer's home directory, named in a
#: runtime module, earned a PASS for a reason that had nothing to do with the file it was
#: in. An exemption has to be a decision about a known site, not an inference from a failed
#: ``stat``. Editing one of these lines breaks the pair and fails the check, which is the
#: intent: these are the only ones, and another should be argued for, not discovered.
#:
#: Several of the entries name this file, because writing the fixtures down puts them in
#: it. That is self-reference, not a hole: a path added to this file for any other reason
#: is still an unlisted pair and still fails.
FIXTURE_EXEMPTIONS = {
    ("travel-concierge/tests/test_api.py", "C:/Users/someone/secret/path.py:41"),
    ("shopping-concierge/tests/test_api.py", "C:/Users/someone/secret/path.py:41"),
    ("scripts/release_verify.py", "C:/Users/someone/secret/path.py:41"),
    ("scripts/release_verify.py", "C:/Users/someone/secret/path.py``"),
    ("scripts/release_verify.py", "/home/"),
    # ``--self-test`` needs a fabricated foreign-account path to feed the check that such
    # a path must fail. Listing it is the honest move; splitting the string to slip past
    # the scanner would be the dishonest one, and the account it names exists nowhere.
    ("scripts/release_verify.py", "C:/Users/nobody-by-this-name/required/config.json"),
    # Both provisioning scripts explain, in a comment, why they pass ``src`` relative: the
    # absolute form under Git Bash is a path this project's Windows interpreter cannot use
    # as a ``PYTHONPATH`` entry. The ellipsis is the whole point of the sentence — it names
    # no account and resolves nowhere — but it is exempted by being named here, like every
    # other entry, rather than by the scanner deciding an ellipsis is harmless. If someone
    # later replaces the ellipsis with a real profile, the pair breaks and the check fails.
    ("travel-concierge/scripts/provision_cosmos.sh", "/c/Users/...`"),
    ("shopping-concierge/scripts/provision_cosmos.sh", "/c/Users/...`"),
    # ...and the two lines above put that literal in this file as well, twice: once in each
    # pair. Same rule, applied to itself.
    ("scripts/release_verify.py", "/c/Users/...`"),
    # The self-test's MSYS-form counterexample, fabricated for the same reason as the
    # drive-letter one above and naming an account that exists nowhere.
    ("scripts/release_verify.py", "/c/Users/nobody-by-this-name/required/config.json"),
    # The bare prefix, which appears three times in this file: in the pattern's own
    # alternation, in the pair immediately below this comment, and in the self-test case
    # that builds a path under *this* account by concatenation. The concatenation is
    # deliberate — the case has to use the real account name to be the control it claims
    # to be, and writing that name into a published file to test for published names
    # would be the leak. The POSIX prefix two entries up is listed for the same reason.
    ("scripts/release_verify.py", "/c/Users/"),
}

#: Extensions whose bytes are not text and must not be decoded for the scans below.
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".svgz", ".mp4", ".mp3", ".wav",
          ".pptx", ".pdf", ".zip", ".woff", ".woff2", ".ttf", ".otf", ".xlsx", ".docx"}


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.rows.append((name, status, detail))
        print(f"  {status:<8} {name}" + (f" — {detail}" if detail else ""))

    def exit_code(self) -> int:
        """0 all clear, 1 something is wrong, 2 something could not be decided here.

        A blocked check is not a passing check, and returning 0 for one would let a
        pipeline record a gate as green on the strength of a question nobody answered.
        It is also not a failure, so it does not share an exit code with one.
        """
        if any(s == FAIL for _, s, _ in self.rows):
            return 1
        return 2 if any(s == BLOCKED for _, s, _ in self.rows) else 0


def minimal_env(**extra: str) -> dict[str, str]:
    """The smallest environment a child process can start in and still run.

    Nothing is inherited beyond what the operating system and the interpreter need to
    start. A subprocess that inherits the shell it was launched from can pass because of
    something set in that shell hours earlier, which is the class of invisible dependency
    this whole script exists to surface — so the environment is built rather than filtered.
    """
    env = {
        "SystemRoot": os.environ.get("SystemRoot", ""),
        "PATH": os.environ.get("PATH", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
        "COMSPEC": os.environ.get("COMSPEC", ""),
        "PATHEXT": os.environ.get("PATHEXT", ""),
        "PYTHONIOENCODING": "utf-8",
    }
    env.update(extra)
    return env


def tool_env(home: Path, **extra: str) -> dict[str, str]:
    """:func:`minimal_env` plus a throwaway home, for ``venv``, ``pip`` and ``npm``.

    These three read configuration from the account that runs them — ``pip.ini``,
    ``.npmrc``, a package cache — and any of those can supply a private index, a
    pre-seeded package or a credential. Only the two configuration probes used to be
    scrubbed, so the install and build steps, which are the ones that decide whether the
    export is self-sufficient, were the ones still running inside the developer's account.

    The home is a fresh empty directory rather than the real one, which is stricter than
    dropping the variables: a tool that finds no ``HOME`` at all often falls back to a
    platform default that lands back in the real profile. Nothing is written here that
    matters, and the caller deletes it.

    Proxy variables are deliberately not carried. If this machine needed one, ``npm ci``
    would fail to resolve the registry and the check would report BLOCKED, which is the
    honest answer -- a proxy is part of the environment, and an export that only builds
    behind one has not been shown to build from documented inputs alone.
    """
    return minimal_env(
        USERPROFILE=str(home), HOME=str(home), APPDATA=str(home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(home / "AppData" / "Local"),
        npm_config_cache=str(home / "npm-cache"), npm_config_userconfig=str(home / ".npmrc"),
        PIP_CONFIG_FILE=str(home / "pip.ini"),
        **extra,
    )


#: The hosts pip downloads from when no index is configured. Named here as a constant
#: rather than probed for, and safe to do so only because :func:`check_install` asserts
#: first that this project configures no index of its own: if it did, these would be the
#: wrong hosts and the assertion is what says so. Both are needed — the first serves the
#: index, the second serves the files, and a network can permit one and refuse the other.
#:
#: Written as ``(host, port)`` because that is what a socket needs, and because the port
#: has to come from whatever is being described rather than be assumed to be 443 — see
#: :func:`lockfile_hosts`, where assuming it was the bug.
PYPI_HOSTS = (("pypi.org", 443), ("files.pythonhosted.org", 443))

#: Settings that would point a build at somewhere other than the public index. A project
#: that names a private feed cannot be installed from documented inputs by someone who is
#: not on that feed, so finding one here is a portability failure and not a blocked check.
PRIVATE_INDEX = re.compile(
    r"^\s*(?:--)?(?:index[-_]url|extra[-_]index[-_]url|find[-_]links|trusted[-_]host)\s*[=:]",
    re.I | re.M)


def unreachable(targets: Iterable[tuple[str, int]]) -> list[str]:
    """``host: reason`` for each target that will not complete a TLS session from here.

    The point is to be able to tell two failures apart that look identical in a package
    manager's output: a project that asks for something nobody else can get, and a machine
    that cannot get anything. Only the first is a defect in what is being published.

    Takes the port rather than assuming 443, because the caller that reads targets out of a
    lockfile cannot promise 443 and used to be wrong about it in a way that mattered: a URL
    written with an explicit ``:443`` produced the string ``host:443``, which was then used
    as a hostname, which does not resolve. The result was a BLOCKED verdict — "this machine
    cannot reach the registry" — produced entirely by the parser, on a network that could
    reach it perfectly well. A check whose failure mode is inventing the excuse it reports
    is worse than one that is simply absent.

    Deliberately a direct socket rather than a request through whatever proxy the account
    is configured for, because :func:`tool_env` does not carry proxy variables into the
    install steps either. This probe should experience the network the way those
    subprocesses will, or it is answering a question about a different machine.
    """
    out: list[str] = []
    for host, port in sorted(set(targets)):
        shown = host if port == 443 else f"{host}:{port}"
        try:
            with socket.create_connection((host, port), timeout=10) as sock:
                ssl.create_default_context().wrap_socket(
                    sock, server_hostname=host).close()
        except Exception as exc:                       # noqa: BLE001 - any failure is one
            out.append(f"{shown}: {type(exc).__name__}")
    return out


def lockfile_hosts(lock: Path) -> set[tuple[str, int]]:
    """Every ``(host, port)`` an ``npm ci`` from this lockfile would fetch from.

    Read from the lockfile rather than assumed to be the public registry, so that the
    check states what *this* project needs. A lockfile quietly re-pointed at an internal
    feed is a portability problem, and one that would otherwise be invisible here —
    precisely because the machine running the check is the one that can reach it.

    Split with :func:`urllib.parse.urlsplit` rather than by hand. The hand-rolled version
    cut the authority off at the first ``/`` and handed the whole thing on as a hostname,
    so a ``resolved`` URL carrying an explicit ``:443`` — which npm writes for some
    registries, and which means exactly the same thing as omitting it — became an
    unresolvable name and then a BLOCKED verdict about the network. The port belongs to
    the URL; it is read from the URL, and defaulted from the scheme only when absent.
    """
    data = json.loads(lock.read_text(encoding="utf-8"))
    hosts: set[tuple[str, int]] = set()
    for pkg in data.get("packages", {}).values():
        resolved = pkg.get("resolved")
        if not isinstance(resolved, str) or "://" not in resolved:
            continue
        parts = urlsplit(resolved)
        if not parts.hostname:
            continue
        try:
            port = parts.port
        except ValueError:                 # a malformed port is not a hostname either
            continue
        hosts.add((parts.hostname, port or (80 if parts.scheme == "http" else 443)))
    return hosts


def load_manifest() -> dict:
    if not MANIFEST.is_file():
        raise SystemExit(
            f"no {MANIFEST.name} beside the project. Run release_export.py first; this "
            "script is meaningless against the working tree it was exported from."
        )
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_manifest(report: Report, record: dict) -> None:
    files = record["files"]
    changed, missing = [], []
    for name, meta in files.items():
        path = ROOT / name
        if not path.is_file():
            missing.append(name)
        elif sha256(path) != meta["sha256"]:
            changed.append(name)
    listed = set(files)
    # ``release-manifest.json`` records the export and is written after it, so it is
    # deliberately not in its own file list. Anything else unlisted is drift.
    seen = {
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in ROOT.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    } - {MANIFEST.name}
    extra = sorted(seen - listed)
    if missing or changed or extra:
        report.add("manifest", FAIL,
                   f"{len(missing)} missing, {len(changed)} changed, {len(extra)} unlisted"
                   + (f"; first unlisted {extra[0]}" if extra else ""))
    else:
        report.add("manifest", PASS,
                   f"{len(files)} files, tree {record['tree_sha256'][:16]}")


def check_boundary(report: Report, record: dict) -> None:
    parent = ROOT.parent
    siblings = sorted(p.name for p in parent.iterdir() if p.name != ROOT.name)
    if siblings != [".env"]:
        report.add("boundary", FAIL,
                   f"expected only the sentinel above the root, found {siblings}")
        return
    leaks: list[str] = []
    fabricated = 0
    # The manifest is scanned even though it is not in its own file list. It ships inside
    # the export and is written by the exporter, so it is the one file that could carry the
    # build machine's layout into the published tree while being invisible to a check that
    # only reads the list the manifest itself provides.
    for name in [*record["files"], MANIFEST.name]:
        path = ROOT / name
        if path.suffix.lower() in BINARY:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        found = DEVELOPER_PATH.findall(text)
        real = [m for m in found if (name, m) not in FIXTURE_EXEMPTIONS]
        fabricated += len(found) - len(real)
        if real:
            leaks.append(f"{name} ({real[0]})")
    if leaks:
        report.add("boundary", FAIL, f"{len(leaks)} files carry a developer path; "
                                     f"first {leaks[0]}")
    else:
        # The count of exempted literals is reported rather than dropped: an exemption
        # nobody can see is how a scanner turns into a rubber stamp. It says "named in
        # FIXTURE_EXEMPTIONS" rather than "in tests", because two of the four are in this
        # file and describing them as test fixtures would be the reader's problem, not
        # theirs.
        detail = "sentinel alone above the root; no developer paths"
        if fabricated:
            detail += (f" ({fabricated} redaction-test literals named in "
                       f"FIXTURE_EXEMPTIONS, exempted by site not by absence)")
        report.add("boundary", PASS, detail)


def check_sentinel(report: Report, record: dict) -> None:
    sentinel = ROOT.parent / ".env"
    if not sentinel.is_file():
        report.add("sentinel", FAIL,
                   "the negative control is missing; a loader that reads upward would "
                   "find nothing and pass for the wrong reason")
        return
    values = {}
    for line in sentinel.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()

    # The control has to be shown to be a control before its result means anything. The
    # probe below concludes "none of these values reached the settings" -- which is true,
    # and worthless, if the file holds no values: an empty sentinel, a commented-out one or
    # one carrying unrelated keys all used to PASS both solutions, reporting "0 synthetic
    # keys one level up, none consumed" as though it were evidence. That is the same
    # vacuity this script exists to catch in other people's tests.
    #
    # The manifest states what the exporter wrote, so the file is checked against it by
    # digest, not by shape. A digest also catches the case a key list cannot: the right
    # keys carrying values that were edited to something harmless.
    expected_keys = record.get("sentinel_keys")
    expected_digest = record.get("sentinel_sha256")
    if not expected_keys or not expected_digest:
        report.add("sentinel", FAIL,
                   "the manifest does not say what the negative control should contain, so "
                   "no result from it can be attributed; re-export with a current exporter")
        return
    missing = sorted(set(expected_keys) - set(values))
    blank = sorted(k for k in expected_keys if not values.get(k))
    if missing or blank:
        report.add("sentinel", FAIL,
                   f"the negative control is incomplete: {len(missing)} of "
                   f"{len(expected_keys)} keys absent, {len(blank)} empty; a value that is "
                   f"not there cannot be shown not to have been read")
        return
    if sha256(sentinel) != expected_digest:
        report.add("sentinel", FAIL,
                   "the negative control does not match the manifest digest; it has been "
                   "edited since export, so a clean probe would prove nothing")
        return

    probe = (
        "import json, os, sys\n"
        "import {pkg}.config as config\n"
        "config.load_env()\n"
        "s = config.settings()\n"
        "raw = {{k: str(v) for k, v in vars(s).items()}}\n"
        "print('<<<' + json.dumps({{'settings': raw, 'env': dict(os.environ)}}) + '>>>')\n"
    )
    for solution, pkg in (("travel", "travel_concierge"),
                          ("shopping", "shopping_concierge")):
        src = ROOT / f"{solution}-concierge" / "src"
        # Only the exported tree on the path. An inherited PYTHONPATH is exactly the kind
        # of invisible dependency this check exists to find.
        env = minimal_env(PYTHONPATH=str(src))
        proc = subprocess.run(
            [sys.executable, "-c", probe.format(pkg=pkg)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=str(ROOT), env=env,
        )
        if proc.returncode != 0:
            report.add(f"sentinel:{solution}", FAIL,
                       f"configuration did not load: {proc.stderr.strip().splitlines()[-1:]}"
                       )
            continue
        match = re.search(r"<<<(.*)>>>", proc.stdout, re.S)
        if not match:
            report.add(f"sentinel:{solution}", FAIL, "probe produced no result")
            continue
        payload = json.loads(match.group(1))
        blob = json.dumps(payload["settings"])
        consumed = sorted(k for k, v in values.items() if v and v in blob)
        canary = "AC_PARENT_SENTINEL" in payload["env"]
        if consumed or canary:
            report.add(f"sentinel:{solution}", FAIL,
                       f"read from above the root: {consumed}"
                       + (" and the canary key reached the environment" if canary else ""))
        else:
            report.add(f"sentinel:{solution}", PASS,
                       f"{len(values)} synthetic keys one level up, none consumed")


def check_links(report: Report, record: dict) -> None:
    """Resolve every local link. A link the published repository would 404 on is a defect.

    ``reviewer/`` is excluded from publication by ``.gitignore``, so a link into it is not
    a pending decision to be reported as blocked — it is a dead link in the published tree,
    and it fails here like any other.

    A leading ``/`` in an HTML file is a URL, not a filesystem path. ``<script
    src="/src/main.tsx">`` is how every Vite application names its entry point, and it is
    served relative to the directory holding ``index.html``. Resolving it against the
    repository root instead reports the standard idiom as an escape from the project.
    """
    pattern = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)|(?:src|href)=\"([^\"]+)\"")
    broken: list[str] = []
    checked = 0
    for name in record["files"]:
        if not name.endswith((".md", ".html")):
            continue
        path = ROOT / name
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for md, attr in pattern.findall(text):
            target = (md or attr).split("#")[0].strip()
            if not target or "://" in target or target.startswith(("#", "mailto:", "{")):
                continue
            checked += 1
            if target.startswith("/") and name.endswith(".html"):
                # Served from the directory holding this document, as Vite does.
                resolved = (path.parent / target.lstrip("/")).resolve()
            else:
                resolved = (path.parent / target).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                broken.append(f"{name} -> {target} (outside the root)")
                continue
            if not resolved.exists():
                broken.append(f"{name} -> {target}")
    if broken:
        report.add("links", FAIL, f"{len(broken)} of {checked} unresolved; "
                                  f"first {broken[0]}")
    else:
        report.add("links", PASS, f"{checked} local targets, all inside the root")


#: Which distribution has to be declared for a given import to resolve. Longest dotted
#: prefix wins, so ``agent_framework.foundry`` is answered by its own entry rather than by
#: the one for ``agent_framework``.
#:
#: A table rather than a lookup against the installed environment, and that is the point.
#: Asking the interpreter which package provides a module can only be done on a machine
#: where the package is already installed -- which is the machine whose answers cannot be
#: trusted, because everything resolves there whether it is declared or not. The table is
#: fixed, reviewable, and wrong in a way that shows up as a failure rather than a pass.
#:
#: The ``agent_framework.foundry`` row is the one worth reading. That module is a lazy
#: re-export table shipped by core: it maps each symbol to the distribution that defines it
#: and imports that distribution on first *attribute* access. So a tree declaring only core
#: imports the module without complaint and raises on ``FoundryChatClient`` later, during a
#: request. An import-level check that stopped at the top-level name would agree that
#: everything was fine.
IMPORT_PROVIDERS: dict[str, tuple[str, ...]] = {
    "agent_framework.foundry": ("agent-framework-core", "agent-framework-foundry",
                                "agent-framework-foundry-hosting"),
    "agent_framework": ("agent-framework-core",),
    # Imported directly by the conditional write in Shopping's store, for the match
    # condition and the exception base classes. It arrives anyway underneath every other
    # `azure-*` distribution here, which is exactly why it needs a row: without one the
    # scan fails closed on a module whose provider nobody has stated, and with one the
    # manifest has to say out loud that the code reaches for it by name.
    "azure.core": ("azure-core",),
    "azure.cosmos": ("azure-cosmos",),
    "azure.identity": ("azure-identity",),
    "azure.monitor.opentelemetry": ("azure-monitor-opentelemetry",),
    "azure.search": ("azure-search-documents",),
    # The payment rail's JOSE, certificate and request-signing code imports this by name.
    "cryptography": ("cryptography",),
    "fastapi": ("fastapi",),
    "httpx": ("httpx",),
    "jwt": ("pyjwt",),
    "openai": ("openai",),
    "opentelemetry.sdk": ("opentelemetry-sdk",),
    "opentelemetry": ("opentelemetry-api",),
    "pydantic": ("pydantic",),
    "starlette": ("starlette",),
    "uvicorn": ("uvicorn",),
}


def canonical(name: str) -> str:
    """A distribution name in the one spelling PEP 503 says to compare in."""
    return re.sub(r"[-_.]+", "-", name).lower()


def declared_dependencies(toml: Path) -> set[str]:
    """The distributions ``pip install .`` would be asked for, without the extras."""
    data = tomllib.loads(toml.read_text(encoding="utf-8"))
    out = set()
    for spec in data.get("project", {}).get("dependencies", []):
        out.add(canonical(re.split(r"[<>=!~\[ ;]", spec, maxsplit=1)[0]))
    return out


def source_imports(src: Path, own: set[str]) -> dict[str, str]:
    """``dotted module -> first file importing it`` for everything not stdlib or first-party.

    ``from a import b`` is recorded as ``a``, and additionally as ``a.b`` when *that* is
    itself a row in :data:`IMPORT_PROVIDERS`. The second half is not bookkeeping. These two
    lines reach the same lazy re-export table and need the same three distributions::

        from agent_framework.foundry import FoundryChatClient
        from agent_framework import foundry

    but only the first writes the submodule where a scan that reads ``node.module`` alone
    would see it. The second was filed under ``agent_framework``, answered by core, and
    passed with two providers undeclared -- the check reporting that the manifest was
    complete on exactly the import it was written to catch. ``from opentelemetry import
    sdk`` against ``import opentelemetry.sdk`` is the same hole in the other known prefix.

    Only members the table already names are promoted, and that restriction is what keeps
    ordinary attribute imports out of it. Nothing at parse time distinguishes a submodule
    from a class, so promoting every member would turn ``from agent_framework import
    ChatAgent`` into a module called ``agent_framework.ChatAgent``, which has no provider
    and would fail closed -- a correct manifest rejected by the fix. A member that appears
    in the table is a module by construction, because somebody wrote the row.

    A promoted submodule replaces the parent rather than adding to it, because the parent
    was only the route to it. ``from opentelemetry import sdk`` and ``import
    opentelemetry.sdk`` name one module, and the first version of this promotion recorded
    the parent for both members and plain attributes alike -- so against a manifest
    declaring only ``opentelemetry-sdk`` the two spellings disagreed, one passing and one
    asking for ``opentelemetry-api``. That is a verdict about how an import was phrased.
    The parent is still recorded whenever any name in the statement is *not* a promoted
    submodule, which is what keeps ``from opentelemetry import trace`` requiring the api
    distribution and makes a mixed import require both.
    """
    found: dict[str, str] = {}
    for py in sorted(src.rglob("*.py")):
        tree = ast.parse(py.read_bytes(), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                submodules = [f"{node.module}.{a.name}" for a in node.names
                              if f"{node.module}.{a.name}" in IMPORT_PROVIDERS]
                # The parent is charged for only when something here is actually taken
                # *from* it. A promoted submodule is not: ``from opentelemetry import
                # sdk`` reaches the same module as ``import opentelemetry.sdk``, and
                # naming it two ways must not cost two distributions. Recording the
                # parent unconditionally made the paired spellings disagree -- against a
                # manifest declaring only ``opentelemetry-sdk`` the dotted form passed
                # and the member form demanded ``opentelemetry-api`` -- which is a
                # verdict about phrasing, not about what the code needs.
                #
                # Mixed imports keep both, because they earn both: in ``from
                # opentelemetry import trace, sdk`` the name ``trace`` is an ordinary
                # attribute and the parent is genuinely required for it.
                names = list(submodules)
                if len(submodules) < len(node.names):
                    names.append(node.module)
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                if top in sys.stdlib_module_names or top in own:
                    continue
                found.setdefault(name, str(py.relative_to(ROOT)).replace("\\", "/"))
    return found


def check_declared(report: Report) -> None:
    """Does the manifest name every distribution the shipped code imports?

    The half of the install question that does not need a network, and the half that a
    network would not have answered anyway. Installing on a machine that can reach the
    index proves the named packages are *fetchable*; it says nothing about packages the
    code needs and the manifest never mentions, because on the machine doing the proving
    those are already present. That gap is not hypothetical here: it is how two Foundry
    provider distributions came to be imported by both solutions, pulled in by a developer
    environment, and named by neither manifest.
    """
    for solution in ("travel", "shopping"):
        proj = ROOT / f"{solution}-concierge"
        toml, src = proj / "pyproject.toml", proj / "src"
        if not toml.is_file() or not src.is_dir():
            report.add(f"declared:{solution}", FAIL, "no pyproject.toml or src/ in the export")
            continue
        declared = declared_dependencies(toml)
        own = {p.name for p in src.iterdir() if p.is_dir()}
        used = source_imports(src, own)

        unknown: list[str] = []
        missing: list[str] = []
        for module, where in sorted(used.items()):
            parts = module.split(".")
            for depth in range(len(parts), 0, -1):
                prefix = ".".join(parts[:depth])
                if prefix in IMPORT_PROVIDERS:
                    absent = [d for d in IMPORT_PROVIDERS[prefix]
                              if canonical(d) not in declared]
                    if absent:
                        missing.append(f"{module} needs {'+'.join(absent)} ({where})")
                    break
            else:
                # Fails closed. A third-party import with no row in the table is a module
                # whose provider nobody has stated, and guessing one from the module name
                # is how a wrong answer would get recorded as a right one.
                unknown.append(f"{module} ({where})")

        if unknown:
            report.add(f"declared:{solution}", FAIL,
                       f"{len(unknown)} import(s) have no provider in IMPORT_PROVIDERS, so "
                       f"the manifest cannot be checked against them; first {unknown[0]}")
        elif missing:
            report.add(f"declared:{solution}", FAIL,
                       f"{len(missing)} import(s) resolve only to undeclared distributions; "
                       f"first {missing[0]}")
        else:
            report.add(f"declared:{solution}", PASS,
                       f"{len(used)} third-party imports, every provider declared "
                       f"({len(declared)} dependencies)")


def check_install(report: Report) -> None:
    # Asked before anything is installed, because the answer changes what a failure means.
    # These steps used to inherit the account that ran them, and passing that way is how a
    # warm pip cache and an account-level registry setting came to stand in for "installs
    # from documented inputs". Scrubbing them was the fix; it also means a machine that
    # cannot reach the public indexes now fails these steps, and that has to be reported
    # as the machine's limit rather than as the project's defect. So both halves are
    # checked, and they are different verdicts: a private feed named by the project is a
    # FAIL that no network would excuse, and an unreachable public host is a BLOCKED that
    # no amount of correctness in the project would fix.
    named: list[str] = []
    for solution in ("travel", "shopping"):
        toml = ROOT / f"{solution}-concierge" / "pyproject.toml"
        if toml.is_file() and PRIVATE_INDEX.search(toml.read_text(encoding="utf-8")):
            named.append(f"{solution}-concierge/pyproject.toml")
    if named:
        report.add("install", FAIL,
                   f"an index or link source is configured in {', '.join(named)}; the "
                   "export cannot be installed from documented inputs alone")
        return
    down = unreachable(PYPI_HOSTS)
    if down:
        report.add("install", BLOCKED,
                   f"no index configured by the project, and the default ones are not "
                   f"reachable from here ({'; '.join(down)}). The retained manifests were "
                   f"not exercised: this is a property of this machine's network, not of "
                   f"the export, and the step is unproven rather than passed.")
        return

    # Built in the system temp area rather than beside the export. ``check_boundary``
    # requires the sentinel to be the only thing above the root, so a venv placed there
    # would make the verifier fail its own boundary check on the second run — and the
    # obvious repair, teaching that check to ignore this directory, would put a
    # verifier-shaped hole in the one check whose whole job is that nothing else is there.
    venv = Path(tempfile.mkdtemp(prefix="ac_verify_venv_"))
    home = Path(tempfile.mkdtemp(prefix="ac_verify_home_"))
    made = subprocess.run([sys.executable, "-m", "venv", str(venv)],
                          capture_output=True, text=True, env=tool_env(home))
    if made.returncode != 0:
        report.add("install", BLOCKED, "could not create a virtual environment")
        shutil.rmtree(venv, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
        return
    python = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
    try:
        for solution in ("travel", "shopping"):
            proj = ROOT / f"{solution}-concierge"
            proc = subprocess.run(
                [str(python), "-m", "pip", "install", "-e", f"{proj}[dev]"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=tool_env(home))
            if proc.returncode != 0:
                tail = (proc.stderr.strip().splitlines()[-1:]
                        or proc.stdout.strip().splitlines()[-1:])
                status = BLOCKED if "network" in " ".join(tail).lower() else FAIL
                report.add(f"install:{solution}", status, " ".join(tail))
                continue
            report.add(f"install:{solution}", PASS, "installed from the retained manifest")
            tests = subprocess.run(
                [str(python), "-m", "pytest", str(proj / "tests"), "-p", "no:cacheprovider",
                 "--tb=line", "--no-header", "-q"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=str(proj), env=minimal_env(),
            )
            # The counts line, not the last line. pytest prints a warnings block after its
            # summary, so the last line of a clean run is a link to the pytest docs — which
            # this report was faithfully recording as the evidence for a passing suite. A
            # PASS whose detail is a URL proves the process exited zero and nothing else,
            # and the point of running the suite inside the isolated copy is the counts.
            summary = next(
                (ln.strip() for ln in reversed(tests.stdout.strip().splitlines())
                 if re.search(r"\d+ (passed|failed|error|skipped|xfailed)", ln)),
                "no counts in pytest output",
            )
            report.add(f"tests:{solution}", PASS if tests.returncode == 0 else FAIL, summary)
    finally:
        shutil.rmtree(venv, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def check_ui(report: Report) -> None:
    npm = "npm.cmd" if os.name == "nt" else "npm"
    home = Path(tempfile.mkdtemp(prefix="ac_verify_home_"))
    try:
        _check_ui(report, npm, home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _check_ui(report: Report, npm: str, home: Path) -> None:
    for solution in ("travel", "shopping"):
        web = ROOT / f"{solution}-concierge" / "web"
        lock = web / "package-lock.json"
        if not lock.is_file():
            report.add(f"ui:{solution}", FAIL, "no lockfile in the export")
            continue
        # Same two questions as ``check_install``, asked of the hosts this lockfile names
        # rather than of a constant, so that the answer is about this project. ``npm ci``
        # with a scrubbed home no longer inherits the account's registry setting, which is
        # the fix; it also means the lockfile's own hosts are now the ones that have to be
        # reachable, and when they are not, this is a blocked check and not a passed one.
        hosts = lockfile_hosts(lock)
        down = unreachable(hosts)
        if down:
            report.add(f"ui:{solution}", BLOCKED,
                       f"the lockfile resolves every package from "
                       f"{', '.join(sorted(h for h, _ in hosts))}, not reachable from here "
                       f"({'; '.join(down)}); npm ci was not run and the build is unproven")
            continue
        for step in (["ci"], ["run", "build"]):
            proc = subprocess.run([npm, *step], cwd=str(web), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  env=tool_env(home))
            if proc.returncode != 0:
                tail = (proc.stderr.strip().splitlines() or ["failed"])[-1]
                status = BLOCKED if "ENOTFOUND" in proc.stderr or "ETIMEDOUT" in proc.stderr \
                    else FAIL
                report.add(f"ui:{solution}:{' '.join(step)}", status, tail)
                break
        else:
            # Measure what the build produced rather than trusting the exit code. A Vite
            # build that resolves nothing still exits zero; an empty dist/ is the failure
            # mode this line exists to make visible.
            built = [p for p in (web / "dist").rglob("*") if p.is_file()]
            size = sum(p.stat().st_size for p in built)
            status = PASS if built else FAIL
            report.add(f"ui:{solution}", status,
                       f"npm ci and build from the retained lockfile — "
                       f"dist/ holds {len(built)} files, {size / 1024:.0f} KiB")


def _self_test() -> int:
    """Check the checks. Every case here is a bug this file once had.

    Three of the four checks above passed for the wrong reason at some point, and none of
    those failures were visible in a green run -- a vacuous control and a real one print
    the same word. So each is reproduced against a synthetic export: the broken behaviour
    is asserted to fail, the corrected behaviour to pass, and the two are run against the
    same fixture so neither can drift away from the other.
    """
    global ROOT
    cases: list[tuple[str, bool, str]] = []

    def case(name: str, ok: bool, detail: str = "") -> None:
        cases.append((name, ok, detail))

    def statuses(fn, *args) -> list[tuple[str, str]]:
        report = Report()
        report.add = lambda n, s, d="": report.rows.append((n, s, d))  # type: ignore[method-assign]
        fn(report, *args)
        return [(n, s) for n, s, _ in report.rows]

    original_root = ROOT
    scratch = Path(tempfile.mkdtemp(prefix="ac_verify_selftest_"))
    try:
        # ---------------------------------------------------------------- boundary pairs
        #
        # The paired control the old rule failed: a fabricated path in a redaction-test
        # fixture is allowed, and the *same literal* in a runtime module is not. The old
        # rule could not tell them apart, because it asked the filesystem rather than the
        # manifest which file the match was in.
        fixture = "C:/Users/someone/secret/path.py:41"
        absent = "C:/Users/nobody-by-this-name/required/config.json"
        # The same two questions asked in the spelling Git Bash uses, because the pattern
        # used to know only the drive-letter form and this project is developed under Git
        # Bash. The FAIL case is the one that matters: before the pattern was widened it
        # returned PASS, and it returned PASS on a path that names an account and a
        # required file, which is exactly the shape of a real dependency on someone's
        # laptop. The PASS case is the ellipsis both provisioning scripts document.
        msys_fixture = "/c/Users/...`"
        msys_absent = "/c/Users/nobody-by-this-name/required/config.json"
        boundary_cases = [
            ("known fixture site", "travel-concierge/tests/test_api.py", fixture, PASS),
            ("same literal, runtime module",
             "travel-concierge/src/travel_concierge/config.py", fixture, FAIL),
            ("absent foreign account, runtime module",
             "travel-concierge/src/travel_concierge/config.py", absent, FAIL),
            ("absent foreign account, documentation", "docs/09-deployment.md", absent, FAIL),
            ("this account, runtime module",
             "travel-concierge/src/travel_concierge/config.py",
             str(Path.home() / "keys.json").replace("\\", "/"), FAIL),
            ("Git Bash spelling, documented site",
             "travel-concierge/scripts/provision_cosmos.sh", msys_fixture, PASS),
            ("Git Bash spelling, runtime module",
             "travel-concierge/src/travel_concierge/config.py", msys_absent, FAIL),
            ("Git Bash spelling, this account, runtime module",
             "travel-concierge/src/travel_concierge/config.py",
             "/c/Users/" + Path.home().name + "/keys.json", FAIL),
        ]
        for i, (label, name, literal, want) in enumerate(boundary_cases):
            # One parent per case, holding the root and nothing but the sentinel beside it:
            # the first thing this check asserts is that the root stands alone, so sharing
            # a parent between cases would fail them all for a reason none of them is about.
            root = scratch / f"boundary-{i}" / "project"
            root.mkdir(parents=True)
            (root.parent / ".env").write_text("X=1\n", encoding="utf-8")
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'PATH_UNDER_TEST = "{literal}"\n', encoding="utf-8")
            (root / MANIFEST.name).write_text("{}", encoding="utf-8")
            ROOT = root
            got = statuses(check_boundary, {"files": {name: {}}})
            case(f"boundary: {label} -> {want}", got == [("boundary", want)], str(got))

        # ------------------------------------------------------------- sentinel contract
        #
        # The vacuity: "none of these values was consumed" is trivially true of a file with
        # no values in it, and both workloads used to PASS on an empty one.
        good = {f"SENT_KEY_{i}": f"sentinel-value-{i}" for i in range(4)}
        body = "# synthetic\n" + "".join(f"{k}={v}\n" for k, v in good.items())
        digest = hashlib.sha256(body.encode()).hexdigest()
        base = {"sentinel_keys": sorted(good), "sentinel_sha256": digest}
        sentinel_cases = [
            ("absent", None, base, FAIL),
            ("empty", "", base, FAIL),
            ("comment only", "# nothing here\n", base, FAIL),
            ("unrelated keys", "SOMETHING_ELSE=1\n", base, FAIL),
            ("one key missing", body.replace("SENT_KEY_2=sentinel-value-2\n", ""),
             base, FAIL),
            ("one value blanked", body.replace("sentinel-value-2", ""), base, FAIL),
            ("value edited, keys intact", body.replace("sentinel-value-2", "harmless"),
             base, FAIL),
            ("manifest states no contract", body, {}, FAIL),
        ]
        for label, content, record, want in sentinel_cases:
            root = scratch / f"s-{len(cases)}" / "project"
            root.mkdir(parents=True, exist_ok=True)
            if content is not None:
                # Bytes, not text: write_text translates the line endings on Windows,
                # and the digest above is over the string. Production hashes the file it
                # just wrote, so it does not have this problem -- the fixture would.
                (root.parent / ".env").write_bytes(content.encode("utf-8"))
            ROOT = root
            got = statuses(check_sentinel, record)
            case(f"sentinel: {label} -> {want}",
                 got and got[0][1] == want and got[0][0] == "sentinel", str(got))

        # The positive half: a complete untouched control must get *past* the contract and
        # reach the probe. Here the probe fails for want of the packages, which is the
        # right failure -- what matters is that the contract did not short-circuit it.
        root = scratch / "s-good" / "project"
        root.mkdir(parents=True, exist_ok=True)
        (root.parent / ".env").write_bytes(body.encode("utf-8"))
        ROOT = root
        got = statuses(check_sentinel, base)
        case("sentinel: valid control reaches the probe",
             [n for n, _ in got] == ["sentinel:travel", "sentinel:shopping"], str(got))

        # ---------------------------------------------------------- environment isolation
        #
        # Not a subprocess-argument contract check: the child is actually run and asked
        # what it can see. A polluted parent is the whole point -- pip, npm and venv used
        # to inherit one.
        os.environ["AC_SELFTEST_POLLUTION"] = "leaked"
        os.environ["PYTHONPATH"] = str(scratch / "not-the-export")
        home = scratch / "fake-home"
        home.mkdir(exist_ok=True)
        seen = subprocess.run(
            [sys.executable, "-c",
             "import os,json;print(json.dumps(sorted(os.environ)))"],
            capture_output=True, text=True, env=tool_env(home),
        )
        child = set(json.loads(seen.stdout or "[]"))
        case("env: pollution does not reach a tool subprocess",
             "AC_SELFTEST_POLLUTION" not in child and "PYTHONPATH" not in child,
             f"{len(child)} variables")
        case("env: the throwaway home replaces the real one",
             tool_env(home)["USERPROFILE"] == str(home)
             and tool_env(home)["USERPROFILE"] != str(Path.home()))
        # Every subprocess in this file must pass one. A new call added without ``env=``
        # silently reopens the hole, and only source can see that.
        src = Path(__file__).read_text(encoding="utf-8")
        calls = []
        for start in (m.end() for m in re.finditer(r"subprocess\.run\(", src)):
            depth, i = 1, start
            while depth and i < len(src):
                depth += (src[i] == "(") - (src[i] == ")")
                i += 1
            calls.append(src[start:i])
        naked = [c for c in calls if "env=" not in c]
        case("env: every subprocess.run passes an explicit environment",
             not naked, f"{len(calls)} calls, {len(naked)} without env=")

        # ------------------------------------------------------- blocked vs failed
        #
        # Scrubbing the install environment is what made this distinction necessary. Once
        # pip and npm stop reading the account that runs them, a machine behind a registry
        # it cannot reach fails every install step, and reporting that as FAIL would say
        # the published project is broken when what is broken is the route to the index.
        # The pair below is the distinction itself: a feed the project names is its own
        # problem, and a default host it does not name is not.
        private = scratch / "private"
        (private / "travel-concierge").mkdir(parents=True)
        (private / "shopping-concierge").mkdir(parents=True)
        (private / "travel-concierge" / "pyproject.toml").write_text(
            '[project]\nname = "t"\n[[tool.pip.index]]\nextra-index-url = '
            '"https://feed.example.invalid/simple"\n', encoding="utf-8")
        (private / "shopping-concierge" / "pyproject.toml").write_text(
            '[project]\nname = "s"\n', encoding="utf-8")
        ROOT = private
        case("install: a project-named private feed -> FAIL",
             statuses(check_install) == [("install", FAIL)],
             str(statuses(check_install)))

        ROOT = scratch / "clean"
        (ROOT / "travel-concierge").mkdir(parents=True)
        (ROOT / "travel-concierge" / "pyproject.toml").write_text(
            '[project]\nname = "t"\ndependencies = ["fastapi"]\n', encoding="utf-8")
        case("install: an ordinary manifest is not mistaken for one",
             not PRIVATE_INDEX.search(
                 (ROOT / "travel-concierge" / "pyproject.toml").read_text(encoding="utf-8")))

        # ``unreachable`` is only meaningful if it can say no. A ``.invalid`` host is
        # guaranteed by RFC 2606 never to resolve, so this case needs no network to be
        # true and does not become a flake on a machine that has one.
        case("net: an unresolvable host is reported, not swallowed",
             unreachable([("registry.sentinel.invalid", 443)]) != [],
             str(unreachable([("registry.sentinel.invalid", 443)])))

        lock = scratch / "package-lock.json"
        lock.write_text(json.dumps({"packages": {
            "": {"name": "web"},
            "node_modules/a": {"resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz"},
            "node_modules/b": {"resolved": "https://feed.example.invalid/b/-/b-2.0.0.tgz"},
            "node_modules/c": {},
        }}), encoding="utf-8")
        case("net: lockfile hosts are read from the lockfile, not assumed",
             lockfile_hosts(lock) == {("registry.npmjs.org", 443),
                                      ("feed.example.invalid", 443)},
             str(lockfile_hosts(lock)))

        # The pair that pins the parser defect. ``https://host/x`` and ``https://host:443/x``
        # are the same URL; npm writes both, depending on the registry. The hand-rolled
        # split turned the second into the hostname ``host:443``, which resolves nowhere, so
        # the verifier reported the network as unreachable on the strength of its own
        # parsing. Writing it as two fixtures that must agree is the check: either spelling
        # alone could be made to pass by a parser that is wrong about the other.
        implicit = scratch / "implicit-lock.json"
        explicit = scratch / "explicit-lock.json"
        implicit.write_text(json.dumps({"packages": {"node_modules/a": {
            "resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz"}}}), encoding="utf-8")
        explicit.write_text(json.dumps({"packages": {"node_modules/a": {
            "resolved": "https://registry.npmjs.org:443/a/-/a-1.0.0.tgz"}}}), encoding="utf-8")
        case("net: an explicit :443 is the same target as an implicit one",
             lockfile_hosts(explicit) == lockfile_hosts(implicit)
             == {("registry.npmjs.org", 443)},
             f"implicit={lockfile_hosts(implicit)} explicit={lockfile_hosts(explicit)}")

        # ...and the port still has to survive when it is not the default, or the fix would
        # just be a different way of assuming 443.
        odd = scratch / "odd-port-lock.json"
        odd.write_text(json.dumps({"packages": {"node_modules/a": {
            "resolved": "https://feed.example.invalid:8443/a/-/a-1.0.0.tgz"}}}),
            encoding="utf-8")
        case("net: a non-default port is carried, not flattened",
             lockfile_hosts(odd) == {("feed.example.invalid", 8443)},
             str(lockfile_hosts(odd)))

        bad = scratch / "bad-port-lock.json"
        bad.write_text(json.dumps({"packages": {"node_modules/a": {
            "resolved": "https://feed.example.invalid:notaport/a.tgz"}}}), encoding="utf-8")
        case("net: a malformed port is dropped, not used as a hostname",
             lockfile_hosts(bad) == set(), str(lockfile_hosts(bad)))

        # ------------------------------------------------------- declared providers
        #
        # The first case is the defect this check was written for, reproduced. Both
        # solutions import ``agent_framework.foundry`` while the manifest named only the
        # meta-package, which resolves to core alone. Because that module is a lazy
        # re-export table, the import succeeds and the two missing distributions surface
        # as an attribute error on a request -- so an install that completed, and a scan
        # that stopped at top-level module names, both agreed there was nothing wrong.
        def declared_fixture(tag: str, deps: list[str], body: str) -> Path:
            root = scratch / f"declared-{tag}"
            for solution, pkg in (("travel", "travel_concierge"),
                                  ("shopping", "shopping_concierge")):
                src = root / f"{solution}-concierge" / "src" / pkg
                src.mkdir(parents=True)
                (src / "agent.py").write_text(body, encoding="utf-8")
                (root / f"{solution}-concierge" / "pyproject.toml").write_text(
                    f'[project]\nname = "x"\ndependencies = {json.dumps(deps)}\n',
                    encoding="utf-8")
            return root

        foundry_import = "from agent_framework.foundry import FoundryChatClient\n"
        ROOT = declared_fixture("core-only", ["agent-framework-core"], foundry_import)
        case("declared: a lazily re-exported provider nobody declared -> FAIL",
             {s for _, s in statuses(check_declared)} == {FAIL},
             str(statuses(check_declared)))

        ROOT = declared_fixture("complete", ["agent-framework-core",
                                             "agent-framework-foundry",
                                             "agent-framework-foundry-hosting"],
                                foundry_import)
        case("declared: the same import with all three declared -> PASS",
             {s for _, s in statuses(check_declared)} == {PASS},
             str(statuses(check_declared)))

        # The shallower question the first case would have been asked by a check that
        # matched only top-level names: importing ``agent_framework`` itself really does
        # need core and nothing more. Both cases have to hold, or the table is just
        # failing everything that mentions the name. Declared here in the underscored
        # spelling as well, because PEP 503 says the two compare equal and a check that
        # disagreed would reject a correct manifest.
        ROOT = declared_fixture("top-level", ["agent_framework_core"],
                                "import agent_framework\n")
        case("declared: the top-level import needs only core, names in PEP 503 form",
             {s for _, s in statuses(check_declared)} == {PASS},
             str(statuses(check_declared)))

        # The two spellings of that same import, paired. Both reach the lazy re-export
        # table and need all three distributions, but the scan read ``node.module`` and
        # nothing else, so with core alone declared the dotted line above failed and this
        # one passed. Run against the same fixture as the pair above: a fix that understood
        # only one spelling would show up here as one green case and one red.
        member_import = "from agent_framework import foundry\n"
        ROOT = declared_fixture("member-core-only", ["agent-framework-core"], member_import)
        case("declared: the member spelling of the same provider -> FAIL",
             {s for _, s in statuses(check_declared)} == {FAIL},
             str(statuses(check_declared)))

        ROOT = declared_fixture("member-complete", ["agent-framework-core",
                                                    "agent-framework-foundry",
                                                    "agent-framework-foundry-hosting"],
                                member_import)
        case("declared: the member spelling with all three declared -> PASS",
             {s for _, s in statuses(check_declared)} == {PASS},
             str(statuses(check_declared)))

        # The second prefix with a submodule row, because a fix hard-wired to one package
        # name would pass the pair above without closing anything. Both spellings must
        # reach ``opentelemetry-sdk``; the api distribution alone does not answer either.
        for tag, body in (("otel-member", "from opentelemetry import sdk\n"),
                          ("otel-dotted", "import opentelemetry.sdk\n")):
            ROOT = declared_fixture(tag, ["opentelemetry-api"], body)
            case(f"declared: {body.strip()!r} needs the sdk distribution",
                 {s for _, s in statuses(check_declared)} == {FAIL},
                 str(statuses(check_declared)))

        # The same pair against a manifest that declares the sdk and nothing else. This is
        # the case the first version of the fix got wrong: it recorded the parent for every
        # member import, so the dotted spelling passed here and the member spelling demanded
        # ``opentelemetry-api`` as well. Two ways of writing one import must not produce two
        # answers, so both of these have to be PASS, and the pair above has to stay FAIL --
        # the cheap way to make this one green is to stop requiring the sdk at all.
        for tag, body in (("otel-member-sdk", "from opentelemetry import sdk\n"),
                          ("otel-dotted-sdk", "import opentelemetry.sdk\n")):
            ROOT = declared_fixture(tag, ["opentelemetry-sdk"], body)
            case(f"declared: {body.strip()!r} is satisfied by the sdk alone",
                 {s for _, s in statuses(check_declared)} == {PASS},
                 str(statuses(check_declared)))

        # ...and the parent requirement survives where it is real. ``trace`` is an ordinary
        # attribute, so the api distribution is genuinely needed and the sdk does not stand
        # in for it. Without this case, "stop charging for the parent" would pass everything
        # above by simply never charging for it.
        ROOT = declared_fixture("otel-attr", ["opentelemetry-sdk"],
                                "from opentelemetry import trace\n")
        case("declared: an ordinary member still requires the parent distribution",
             {s for _, s in statuses(check_declared)} == {FAIL},
             str(statuses(check_declared)))

        # A mixed import earns both, and is the reason the rule counts names rather than
        # testing for any promoted submodule at all.
        ROOT = declared_fixture("otel-mixed", ["opentelemetry-sdk"],
                                "from opentelemetry import trace, sdk\n")
        case("declared: a mixed import needs the parent and the submodule",
             {s for _, s in statuses(check_declared)} == {FAIL},
             str(statuses(check_declared)))

        ROOT = declared_fixture("otel-mixed-ok", ["opentelemetry-sdk", "opentelemetry-api"],
                                "from opentelemetry import trace, sdk\n")
        case("declared: a mixed import passes when both are declared",
             {s for _, s in statuses(check_declared)} == {PASS},
             str(statuses(check_declared)))

        # The other half of "only members the table names". An attribute import must not be
        # promoted to a module: ``agent_framework.ChatAgent`` has no row, so a fix that
        # promoted every member would fail closed on a manifest that is correct. This is the
        # fix's own failure mode, and it is the reason the rule is exact-match.
        ROOT = declared_fixture("attribute", ["agent-framework-core"],
                                "from agent_framework import ChatAgent\n")
        case("declared: an attribute import is not mistaken for a submodule",
             {s for _, s in statuses(check_declared)} == {PASS},
             str(statuses(check_declared)))

        ROOT = declared_fixture("unknown", ["fastapi"],
                                "import somepackage_nobody_has_declared\n")
        case("declared: an import with no known provider fails closed",
             {s for _, s in statuses(check_declared)} == {FAIL},
             str(statuses(check_declared)))
    finally:
        ROOT = original_root
        os.environ.pop("AC_SELFTEST_POLLUTION", None)
        shutil.rmtree(scratch, ignore_errors=True)

    for name, ok, detail in cases:
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if not ok else ""))
    bad = sum(1 for _, ok, _ in cases if not ok)
    print(f"\n{len(cases) - bad} of {len(cases)} self-tests pass")
    return 1 if bad else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true",
                        help="also install into a fresh venv, run the suites and build "
                             "both front ends")
    parser.add_argument("--self-test", action="store_true",
                        help="check the checks against synthetic fixtures, without an "
                             "export; every case is a defect this file once had")
    args = parser.parse_args()

    if args.self_test:
        return _self_test()

    record = load_manifest()
    print(f"verifying {record['project']} exported {record['exported_utc']}")
    print(f"          {ROOT}")
    report = Report()
    check_manifest(report, record)
    check_boundary(report, record)
    check_sentinel(report, record)
    check_links(report, record)
    check_declared(report)
    if args.full:
        check_install(report)
        check_ui(report)

    counts = {s: sum(1 for _, st, _ in report.rows if st == s) for s in (PASS, FAIL, BLOCKED)}
    print(f"\n{counts[PASS]} pass, {counts[FAIL]} fail, {counts[BLOCKED]} blocked")
    if args.full:
        # ``npm ci`` and ``npm run build`` write node_modules/ and dist/ into the copy.
        # Both are ignored files and so were never in the manifest, which means a second
        # run would report thousands of unlisted paths and call the export drifted. The
        # copy is single-use by construction; saying so is cheaper than a checker
        # exception that would also hide real drift under those two directory names.
        print("note: --full built into this copy (node_modules/, dist/). Re-export before "
              "verifying again rather than re-running against this one.")
    return report.exit_code()


if __name__ == "__main__":
    sys.exit(main())
