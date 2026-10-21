"""Where configuration comes from, and -- more importantly -- where it does not.

``load_env`` reads two files and claims a namespace between them. The order is the whole
design, so it is pinned here rather than left to be rediscovered:

    1. ``<solution>/.env``        -- this solution's own settings, wins on every key
    2. the owned-name sweep      -- claims the names that must never be inherited
    3. ``<project root>/.env``    -- shared infrastructure addresses, fills gaps only

and a variable already in the process environment beats all three, because a hosting
runtime and ``azd`` pass configuration that way.

The test that matters most is the negative one. This loader used to read
``PROJECT_ROOT.parent / ".env"`` -- one level *above* the repository, into the workspace
that happened to contain this project on the machine it was written on. It worked
perfectly there and nowhere else: clone the repository on its own and the addresses were
simply gone, with the failure surfacing much later as a 404 from an endpoint nobody had
set. A directory that is not part of the repository cannot be a prerequisite for running
it, so ``test_a_dot_env_above_the_project_root_is_never_read`` puts a live file up there
and proves the loader walks past it.

That test is written to fail loudly rather than vacuously: it asserts the sentinel file
exists and is non-empty before asserting that nothing from it arrived. A negative control
that silently tested an absent file would pass forever, including on the day the bug came
back.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from shopping_concierge import config

SOLUTION = "shopping"
SIBLING = "travel"

#: An assignment in a template, commented out or not. The root template deliberately
#: ships one commented line -- a fallback you set *instead of* the line above it, not as
#: well as -- and a parser that ignored it would report the template incomplete.
ASSIGN = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]{2,})=", re.M)

#: The contract `.env.example` at the project root exists to document. Ten keys, all of
#: them addresses of infrastructure the two solutions genuinely share. Anything else that
#: appears there is either ignored (because this solution claims it first) or a leak of
#: one workload's identity into the other's.
SHARED_KEYS = frozenset({
    "FOUNDRY_PROJECT_ENDPOINT",
    "AZURE_AI_PROJECT_ENDPOINT",
    "AZURE_OPENAI_ENDPOINT",
    "COSMOS_ENDPOINT",
    "SEARCH_ENDPOINT",
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_RESOURCE_GROUP",
    "AZURE_LOCATION",
    "APPLICATIONINSIGHTS_CONNECTION_STRING",
    "AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED",
})


@pytest.fixture
def restored_environ():
    """Snapshot and restore ``os.environ`` around a test that calls ``load_env``.

    ``load_env`` writes into the real process environment -- that is its job -- and
    ``monkeypatch`` cannot undo a key it did not set itself. Without this, the first test
    to run would leave its synthetic values behind for every test after it in the session.
    """
    before = dict(os.environ)
    try:
        yield os.environ
    finally:
        os.environ.clear()
        os.environ.update(before)


def _tree(tmp_path: Path, *, above: str = "", project: str = "", solution: str = ""):
    """A workspace containing a project containing a solution, with up to three ``.env``.

    Mirrors the real shape exactly, including the level above the project root -- which
    is the one this module exists to prove is never opened.
    """
    workspace = tmp_path / "some-developers-workspace"
    project_root = workspace / "azure-agentic-commerce"
    solution_root = project_root / f"{SOLUTION}-concierge"
    solution_root.mkdir(parents=True)
    for text, target in (
        (above, workspace / ".env"),
        (project, project_root / ".env"),
        (solution, solution_root / ".env"),
    ):
        if text:
            target.write_text(text, encoding="utf-8")
    return workspace, project_root, solution_root


def _load(monkeypatch, project_root: Path, solution_root: Path) -> None:
    monkeypatch.setattr(config, "PROJECT_ROOT", project_root)
    monkeypatch.setattr(config, "SOLUTION_ROOT", solution_root)
    config.load_env()


# ---------------------------------------------------------------------------------
# the negative control
# ---------------------------------------------------------------------------------

def test_a_dot_env_above_the_project_root_is_never_read(tmp_path, monkeypatch,
                                                        restored_environ):
    """The regression that made one laptop's directory layout a deployment prerequisite.

    A repository cannot require a file that is not in it. The sentinel here is a complete,
    plausible, *live* ``.env`` sitting exactly where the old loader looked -- if any of it
    reaches the process, the project is once again only runnable from inside the workspace
    it was developed in.
    """
    sentinel = (
        "AC_TEST_SENTINEL_ABOVE=leaked-from-the-workspace\n"
        "COSMOS_ENDPOINT=https://sentinel-must-not-be-read.documents.azure.com:443/\n"
        "AZURE_RESOURCE_GROUP=sentinel-must-not-be-read\n"
    )
    workspace, project_root, solution_root = _tree(
        tmp_path,
        above=sentinel,
        project="AC_TEST_SENTINEL_PROJECT=read-from-the-project-root\n",
    )

    # The control is only a control if the thing it controls for is actually there.
    above_env = workspace / ".env"
    assert above_env.is_file(), "the sentinel was never written -- this test proves nothing"
    assert above_env.read_text(encoding="utf-8").strip(), "the sentinel is empty"
    assert above_env.parent == project_root.parent, "the sentinel is not where the bug looked"

    for key in ("AC_TEST_SENTINEL_ABOVE", "AC_TEST_SENTINEL_PROJECT"):
        os.environ.pop(key, None)
    os.environ.pop("AZURE_RESOURCE_GROUP", None)

    _load(monkeypatch, project_root, solution_root)

    assert "AC_TEST_SENTINEL_ABOVE" not in os.environ
    assert os.environ.get("AZURE_RESOURCE_GROUP") != "sentinel-must-not-be-read"
    assert "sentinel-must-not-be-read" not in os.environ.get("COSMOS_ENDPOINT", "")
    # ...while the file one level *down* was read, so the loader is working, not inert.
    assert os.environ["AC_TEST_SENTINEL_PROJECT"] == "read-from-the-project-root"


def test_no_module_in_this_package_reaches_above_the_project_root(tmp_path):
    """The source-level half of the test above, because behaviour is not the only route.

    The loader is fixed, but ``PROJECT_ROOT.parent`` is one keystroke from being correct
    and would reintroduce the same dependency from any other module. There is nothing up
    there to want, so there is no legitimate use of that expression in this package.
    """
    package = Path(config.__file__).resolve().parent
    offenders = []
    for path in sorted(package.rglob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.lstrip().startswith("#"):
                continue  # the docstrings and comments explaining the fix name it
            if "PROJECT_ROOT.parent" in line or "SOLUTION_ROOT.parent.parent" in line:
                offenders.append(f"{path.name}:{n}")
    assert not offenders, f"these reach outside the repository: {offenders}"


# ---------------------------------------------------------------------------------
# the order
# ---------------------------------------------------------------------------------

def test_the_solutions_own_env_wins_over_the_project_roots(tmp_path, monkeypatch,
                                                           restored_environ):
    _, project_root, solution_root = _tree(
        tmp_path,
        project="AC_TEST_ORDER=from-the-project-root\n",
        solution="AC_TEST_ORDER=from-the-solution\n",
    )
    os.environ.pop("AC_TEST_ORDER", None)

    _load(monkeypatch, project_root, solution_root)

    assert os.environ["AC_TEST_ORDER"] == "from-the-solution"


def test_the_project_root_fills_a_gap_the_solution_left(tmp_path, monkeypatch,
                                                        restored_environ):
    """The point of the root file: shared addresses, written once, not per solution."""
    _, project_root, solution_root = _tree(
        tmp_path,
        project="AC_TEST_SHARED=from-the-project-root\n",
        solution="AC_TEST_OTHER=irrelevant\n",
    )
    for key in ("AC_TEST_SHARED", "AC_TEST_OTHER"):
        os.environ.pop(key, None)

    _load(monkeypatch, project_root, solution_root)

    assert os.environ["AC_TEST_SHARED"] == "from-the-project-root"


def test_the_process_environment_wins_over_both_files(tmp_path, monkeypatch,
                                                      restored_environ):
    """``setdefault``, not assignment -- this is how a hosted container is configured.

    In the container there is no ``.env`` at all and both reads are no-ops. Nothing
    branches on that, which is why the same code path serves a laptop and a deployment.
    """
    _, project_root, solution_root = _tree(
        tmp_path,
        project="AC_TEST_ORDER=from-the-project-root\n",
        solution="AC_TEST_ORDER=from-the-solution\n",
    )
    os.environ["AC_TEST_ORDER"] = "from-the-runtime"

    _load(monkeypatch, project_root, solution_root)

    assert os.environ["AC_TEST_ORDER"] == "from-the-runtime"


def test_an_owned_name_in_the_project_root_env_cannot_reach_this_process(
    tmp_path, monkeypatch, restored_environ
):
    """The isolation guarantee, tested with the name that would do the most damage.

    ``COSMOS_DATABASE`` is the dangerous one: inheriting it would not error, it would
    quietly write this solution's orders into another application's database. The sweep
    claims every owned name *before* the root file is read, which is what makes the root
    file's copy unreachable rather than merely lower-priority.
    """
    owned = config._OWNED_DEFAULTS
    assert "COSMOS_DATABASE" in owned, "the sweep no longer claims the name this pins"

    _, project_root, solution_root = _tree(
        tmp_path,
        project="".join(f"{key}=some-other-applications-value\n" for key in owned),
    )
    for key in owned:
        os.environ.pop(key, None)

    _load(monkeypatch, project_root, solution_root)

    for key, mine in owned.items():
        assert os.environ[key] == mine, f"{key} was inherited instead of claimed"
    assert os.environ["COSMOS_DATABASE"] == owned["COSMOS_DATABASE"]


def test_a_missing_env_file_is_not_an_error(tmp_path, monkeypatch, restored_environ):
    """A clean clone has neither file, and must still start into offline mode."""
    for key in config._OWNED_DEFAULTS:
        monkeypatch.delenv(key, raising=False)
    _, project_root, solution_root = _tree(tmp_path)
    assert not (project_root / ".env").exists()
    assert not (solution_root / ".env").exists()

    _load(monkeypatch, project_root, solution_root)  # must not raise

    assert os.environ["COSMOS_DATABASE"] == config._OWNED_DEFAULTS["COSMOS_DATABASE"]


# ---------------------------------------------------------------------------------
# the real tree
# ---------------------------------------------------------------------------------

def test_the_roots_point_where_the_loader_says_they_do():
    """Structure, not folder names -- a clone may sit in a directory called anything."""
    assert config.SOLUTION_ROOT == config.PROJECT_ROOT / f"{SOLUTION}-concierge"
    assert (config.PROJECT_ROOT / f"{SIBLING}-concierge").is_dir(), (
        "the sibling solution is missing: PROJECT_ROOT is not the project root"
    )
    assert (config.SOLUTION_ROOT / ".env.example").is_file()
    assert (config.PROJECT_ROOT / ".env.example").is_file()


def test_the_project_root_template_documents_exactly_the_shared_keys():
    """The root template is a promise about what the root file may contain.

    Held to both edges. Missing a key means a clean clone has no way to learn it is
    needed. Carrying an *extra* one means the template invites somebody to set a name
    this solution owns, in the one file that is read too late to have any effect -- a
    setting that appears to be configured and silently is not.
    """
    template = config.PROJECT_ROOT / ".env.example"
    documented = set(ASSIGN.findall(template.read_text(encoding="utf-8")))

    assert documented == set(SHARED_KEYS), (
        f"missing: {sorted(SHARED_KEYS - documented)}, "
        f"unexpected: {sorted(documented - SHARED_KEYS)}"
    )
    assert not documented & set(config._OWNED_DEFAULTS), (
        "the root template offers a name this solution claims before reading that file"
    )


def test_the_project_root_template_carries_no_real_values():
    """Copying the template must not leak a resource name, here or into a screenshot."""
    template = config.PROJECT_ROOT / ".env.example"
    placeholders = {}
    for line in template.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        placeholders[key.strip()] = value.strip()

    for key, value in placeholders.items():
        if not value:
            continue  # blank is the template's way of saying "leave this off"
        assert "<" in value or set(value) <= set("0-") or value in {"false", "true"}, (
            f"{key} in the root template looks like a real value"
        )

    # And the strongest form of the same check: if a filled-in `.env` exists beside it on
    # this machine, no value may appear in both files.
    live = config.PROJECT_ROOT / ".env"
    if live.is_file():
        real = {
            line.partition("=")[2].strip()
            for line in live.read_text(encoding="utf-8").splitlines()
            if "=" in line and not line.lstrip().startswith("#")
        }
        shared = {v for v in placeholders.values() if v and v in real}
        assert not shared, "a real configured value is present in the committed template"


# ---------------------------------------------------------------------------------
# application_Version has to change when the deployed code does
# ---------------------------------------------------------------------------------
#
# It did not. `AC_BUILD` is a container environment variable, rendered into the app at
# provision time; `azd deploy` pushes a new image and leaves it alone. Two deployments
# of different code therefore reported the same `application_Version`, and a query that
# grouped by it was silently mixing them. The platform injects a revision name that
# changes on every deployment, so that is what the second half of the stamp is built
# from.

def test_the_version_stamp_changes_when_the_revision_does(monkeypatch):
    monkeypatch.setenv("AC_ENV", "hosted")
    monkeypatch.setenv("AC_BUILD", "b1")

    monkeypatch.setenv("CONTAINER_APP_REVISION", f"ac-{SOLUTION}-api--azd-111")
    first = config.Settings().application_version
    monkeypatch.setenv("CONTAINER_APP_REVISION", f"ac-{SOLUTION}-api--azd-222")
    second = config.Settings().application_version

    assert first != second, (
        "two deployments report the same application_Version, so no query can tell "
        "which image answered"
    )
    assert first == f"ac-{SOLUTION}@hosted-b1.azd-111"
    assert "api--" not in first, (
        "the app name is repeated inside the version; cloud_RoleName already carries it"
    )


def test_the_version_stamp_is_unchanged_off_the_platform(monkeypatch):
    """A laptop has no revision, and the local series must not move under one."""
    monkeypatch.delenv("CONTAINER_APP_REVISION", raising=False)
    monkeypatch.setenv("AC_ENV", "local")
    monkeypatch.setenv("AC_BUILD", "dev")
    assert config.Settings().application_version == f"ac-{SOLUTION}@local-dev"


def test_a_revision_name_without_a_suffix_still_contributes(monkeypatch):
    """Not every revision name carries ``--``; dropping the whole thing would be worse."""
    monkeypatch.setenv("AC_ENV", "hosted")
    monkeypatch.setenv("AC_BUILD", "b1")
    monkeypatch.setenv("CONTAINER_APP_REVISION", "solo")
    assert config.Settings().application_version == f"ac-{SOLUTION}@hosted-b1.solo"
