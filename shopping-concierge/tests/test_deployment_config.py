"""The deployment configuration, pinned offline.

Nothing here touches Azure. Every assertion is about agreement between files that are
edited at different times by different people for different reasons — ``azure.yaml``,
the two Dockerfiles, ``pyproject.toml`` and ``host.py`` — and that fail, when they
disagree, in ways that look like success.

## Half of this file is deliberately about the checker itself

``scripts/check_name_collisions.py`` is a gate in front of every deploy. A gate that
cannot fail is worse than no gate: it produces a green line in a log, it gets trusted,
and it is never looked at again. So each check is exercised twice — once against the
real configuration, which must pass, and once against a configuration broken in exactly
the way that check exists to catch, which must fail *and must name the thing that is
wrong*. Asserting only that a broken config returns a non-empty list would pass if the
checker reported the wrong problem.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import re
from functools import lru_cache
from pathlib import Path

import pytest

from shopping_concierge import config as settings_module
from shopping_concierge import identity

SOLUTION_ROOT = Path(__file__).resolve().parent.parent
SOLUTION = "shopping"
SIBLING = "travel"
PACKAGE = "shopping_concierge"


def _load_checker():
    """Import the checker by path.

    It lives in ``scripts/``, which is not a package and is excluded from the image on
    purpose — it is a developer tool, not something that ships. Importing by path keeps
    it that way rather than making ``scripts`` importable to satisfy a test.
    """
    path = SOLUTION_ROOT / "scripts" / "check_name_collisions.py"
    spec = importlib.util.spec_from_file_location("_check_name_collisions", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


@pytest.fixture
def config() -> dict:
    """The real ``azure.yaml``, parsed. Mutated freely by the negative tests."""
    return copy.deepcopy(checker._load_azure_yaml())


def _problems_for(monkeypatch, cfg: dict) -> list[str]:
    monkeypatch.setattr(checker, "_load_azure_yaml", lambda: cfg)
    return checker.problems()


def _agent_service(cfg: dict) -> dict:
    for svc in cfg["services"].values():
        if isinstance(svc, dict) and svc.get("host") == "azure.ai.agent":
            return svc
    raise AssertionError("azure.yaml declares no azure.ai.agent service")


# ---------------------------------------------------------------------------------
# The real configuration
# ---------------------------------------------------------------------------------


def test_the_real_configuration_has_no_problems():
    assert checker.problems() == []


def test_the_agent_name_is_this_solutions_own():
    assert _agent_service(checker._load_azure_yaml())["name"] == f"{SOLUTION}-concierge-agent"


def test_the_declared_protocol_version_equals_the_one_the_code_serves():
    """A mismatch registers a healthy-looking version that fails every invocation."""
    cfg = checker._load_azure_yaml()
    declared = [
        str(p["version"])
        for p in _agent_service(cfg)["protocols"]
        if p["protocol"] == "responses"
    ]
    assert declared == [checker._protocol_version_in_code()]


def test_no_env_block_anywhere_declares_a_reserved_variable():
    """The platform injects these. Declaring one fails the deploy.

    Asserted over the whole file rather than the agent service alone, because the
    Container App service is the one where setting the Application Insights connection
    string is *correct* — it is set there through Bicep, as a secret reference, and the
    distinction between the two is the entire point.
    """
    for svc_name, key, _ in checker._iter_env_items(checker._load_azure_yaml()):
        assert key not in checker.RESERVED_EXACT, f"services.{svc_name}.env.{key}"
        for prefix in checker.RESERVED_PREFIXES:
            assert not key.startswith(prefix), f"services.{svc_name}.env.{key}"


def test_the_agent_env_sets_the_agent_name_through_the_unreserved_variable():
    """``FOUNDRY_AGENT_NAME`` still resolves in code, but could never be set here."""
    env = _agent_service(checker._load_azure_yaml())["env"]
    assert env["AC_AGENT_NAME"] == f"{SOLUTION}-concierge-agent"
    assert "FOUNDRY_AGENT_NAME" not in env


# --------------------------------------------------------------------------------
# Every variable the deploy sets must reach code that uses it
#
# This section exists because eleven variables were deleted from this file's `env:`
# block and the suite stayed green. Nothing here could see them, so nothing objected.
#
# The obvious check -- "is this key read anywhere?" -- is worse than no check. It
# passes all eleven. `config.py` genuinely read `SEARCH_ENDPOINT`,
# `SEARCH_CATALOG_INDEX` and `AC_JUDGE_DEPLOYMENT`, straight into dataclass fields that
# nothing consumed. The read was real; the use was not. So the walk is two hops:
#
#     hop 1   manifest env key  ->  a Settings field      (AST over config.py)
#     hop 2   that field        ->  a consumer in src/    (excluding config.py itself)
#
# Hop 2 has to follow derived members or it produces false alarms: `build_stamp` has
# no direct reader outside `config.py`, because its only reader is the
# `application_version` property defined two hundred lines below it, and *that* is
# what the package calls.
# --------------------------------------------------------------------------------

CONFIG_PY = SOLUTION_ROOT / "src" / PACKAGE / "config.py"

# Empty on purpose, and the bar for adding to it is high: a variable belongs here only
# if something outside this repository reads it out of the container's environment --
# an SDK, the platform, a sidecar. "A script uses it" is not enough, because a script
# does not run in the container. `AZURE_OPENAI_ENDPOINT` failed exactly that test: it
# is real, `scripts/grant_roles.sh` needs it, and it still had no reader inside the
# image, so it was deleted from the `env:` block rather than exempted here.
ENV_KEYS_READ_FROM_OUTSIDE: dict[str, str] = {}


def _settings_class() -> ast.ClassDef:
    tree = ast.parse(CONFIG_PY.read_text(encoding="utf-8"))
    return next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings"
    )


def _env_names_in(node: ast.AST) -> set[str]:
    """Every literal used as a key against ``os.environ`` anywhere inside ``node``."""
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant):
            if ast.unparse(sub.value).endswith("environ"):
                names.add(sub.slice.value)
        if isinstance(sub, ast.Call) and sub.args:
            fn, first = ast.unparse(sub.func), sub.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                # ``_flag`` was missing here and the omission had teeth: every boolean
                # the deploy sets -- ``AC_TOOLBOX_ENABLED``, ``AC_MEMORY_ENABLED`` --
                # reads through it, so the walk below reported them as variables no
                # field reads while ``config.py`` was reading them two lines away. A
                # reader who trusted the message would have deleted live configuration.
                if fn.endswith("environ.get") or fn in {
                    "_num", "_flag", "_decision_number", "_decision_calls", "_decision_enabled",
                }:
                    names.add(first.value)
    return names


def _env_to_fields() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for stmt in _settings_class().body:
        if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
            continue
        for name in _env_names_in(stmt.value) if stmt.value else ():
            out.setdefault(name, []).append(stmt.target.id)
    return out


@lru_cache(maxsize=None)
def _attributes_read(path: Path) -> frozenset[str]:
    r"""Every attribute name a module reads off anything, taken from its parse tree.

    Deliberately not a text search. ``window.location.assign``, written in a docstring
    to explain where a redirect ends up, is not a module reading ``Settings.location``
    — but a regex for ``\.location\b`` cannot tell those apart, and the first time it
    cannot, this control reports a field as wired because somebody wrote a sentence
    about it. Comments are absent from the tree entirely and prose inside a docstring is
    a string constant, so both stop counting as use.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    )


def _consumers(field: str) -> list[str]:
    """Shipping modules that use ``field``, directly or through a derived member.

    ``tests/`` is not a consumer. A field read only by a test that was written to read
    it is the same circularity this whole section exists to break.
    """
    members = {
        m.name
        for m in _settings_class().body
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
        and re.search(rf"\bself\.{re.escape(field)}\b", ast.unparse(m))
    }
    wanted = {field} | members
    return [
        str(p.relative_to(SOLUTION_ROOT))
        for p in sorted((SOLUTION_ROOT / "src").rglob("*.py"))
        if p != CONFIG_PY
        and "__pycache__" not in p.parts
        and wanted & _attributes_read(p)
    ]


def _dead_keys(env: dict) -> dict[str, str]:
    """Every key in ``env`` that no shipping code path consumes, with the reason."""
    env_to_fields = _env_to_fields()
    dead: dict[str, str] = {}
    for key in env:
        if key in ENV_KEYS_READ_FROM_OUTSIDE:
            continue
        fields = env_to_fields.get(key, [])
        if not fields:
            dead[key] = "no Settings field reads it"
        elif not any(_consumers(f) for f in fields):
            dead[key] = f"settings.{'/'.join(fields)} is read by nothing in src/"
    return dead


def test_every_variable_the_agent_deploy_sets_is_actually_consumed():
    """A key here that nothing reads deploys clean, logs nothing and changes nothing.

    That silence is the danger. A wrong value in ``config.py`` is inert and a reader
    can at least grep for it; a wrong value in this file was, on one occasion, used as
    the evidence that an architecture diagram showing a search service was accurate --
    the identifier did appear in a manifest that does ship. See F20 and F21.
    """
    env = _agent_service(checker._load_azure_yaml())["env"]
    assert not _dead_keys(env), (
        "dead variables in the agent env block: "
        + "; ".join(f"{k} ({why})" for k, why in sorted(_dead_keys(env).items()))
    )


def test_the_walk_above_can_actually_fail():
    """Otherwise the test before this one is a green line that means nothing.

    Both halves matter. The first is a name no field reads. The second is the shape
    that actually shipped: a variable a field *does* read, whose field nothing uses.
    A one-hop check passes the second and would have certified every dead key.
    """
    assert _dead_keys({"AC_NOT_A_REAL_VARIABLE": "x"}) == {
        "AC_NOT_A_REAL_VARIABLE": "no Settings field reads it"
    }

    dead_but_read = _dead_keys({"AC_CHALLENGER_DEPLOYMENT": "x"})
    assert "AC_CHALLENGER_DEPLOYMENT" in dead_but_read, (
        "settings.challenger_model has a consumer now -- if the A/B grew a second "
        "deployment arm, delete this line and say so in F19"
    )
    assert "read by nothing" in dead_but_read["AC_CHALLENGER_DEPLOYMENT"]


# Every ``Settings`` field that no module under ``src/`` reads. Twelve of forty-five,
# and each one is a real Azure coordinate that something *outside* the image needs:
# ``az`` wants the subscription, resource group and location; ``scripts/grant_roles.sh``
# wants the endpoints; and the four model names are the arms of an A/B that
# ``evaluations/`` drives from outside the container. None is a mistake. The mistake
# would be a thirteenth arriving unnoticed.
#
# Deliberately compared by equality, not containment. A field that *gains* a consumer
# has to be struck from this list, which forces the counts quoted in F19 and in the blog
# to be re-derived rather than left to rot -- a number no longer re-derived is exactly
# how F21 happened.
FIELDS_WITH_NO_CONSUMER_IN_SRC: frozenset[str] = frozenset({
    "subscription_id",
    "resource_group",
    "location",
    "openai_endpoint",
    "openai_api_version",
    "planner_model",
    "judge_model",
    "challenger_model",
    "embedding_model",
    "search_endpoint",
    "search_catalog_index",
    "search_reviews_index",
})


def _fields_with_no_consumer() -> set[str]:
    return {
        stmt.target.id
        for stmt in _settings_class().body
        if isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and not _consumers(stmt.target.id)
    }


def test_no_settings_field_arrives_with_nothing_reading_it():
    """F19's structural half: the hand count is now a gate.

    F19 was found by reading ``config.py`` top to bottom and asking, field by field,
    whether anything downstream used it. That method works once and produces a number,
    and a number produced by hand is precisely the thing that goes stale -- the count in
    that finding was written as arithmetic on the previous count and was wrong by one
    within a day, because the fix that struck two fields had added a third.

    So the walk is the test now. The next field added with nothing reading it fails
    here, at the commit that adds it, rather than being rediscovered by whoever next
    reads the file closely enough to notice.
    """
    dead = _fields_with_no_consumer()

    arrived = sorted(dead - FIELDS_WITH_NO_CONSUMER_IN_SRC)
    assert not arrived, (
        f"{arrived} were added to Settings with nothing in src/ reading them. A field "
        f"nothing reads is inert, which is why it survives review: it deploys clean and "
        f"changes nothing. Either wire it up, or add it above with the reason it is "
        f"read from outside the image."
    )

    wired = sorted(FIELDS_WITH_NO_CONSUMER_IN_SRC - dead)
    assert not wired, (
        f"{wired} now have a consumer in src/ -- strike them from the list above, and "
        f"re-derive the counts in the independent review "
        f"(F19) and blog/agentic-commerce-on-microsoft-foundry.md rather than "
        f"subtracting from the old ones."
    )


def test_the_dead_field_walk_can_actually_fail():
    """A field with no consumer must be *found*, not merely absent from the list.

    Without this, ``_consumers`` returning something truthy for everything -- one
    over-broad regex is all it would take -- would make the test above a green line
    that asserts nothing. ``challenger_model`` is the probe because F19 names it and
    because a second A/B arm is the plausible future that makes it live.
    """
    assert not _consumers("challenger_model"), (
        "settings.challenger_model has a consumer now; pick another field that is "
        "still on FIELDS_WITH_NO_CONSUMER_IN_SRC for this probe"
    )
    assert _consumers("model"), (
        "_consumers finds nothing for the one field every turn depends on, so it is "
        "not measuring what this section thinks it measures"
    )


# Words that have already been published on ``/api/health`` as a capability this
# system could not back, plus the three platform objects most likely to be claimed
# before they exist. The tuple is a filter, not the verdict: a key containing one of
# these gets examined, and it passes only if something under ``src/`` reads what it
# publishes.
SUSPECT_CAPABILITY_TOKENS = (
    "judge", "search", "toolbox", "embedding", "planner", "memory", "skill",
)


def _redacted_claims() -> dict[str, list[str]]:
    """Each key ``redacted()`` publishes, and the symbols its value is built from.

    ``self.foo`` contributes the field ``foo``; a module constant such as ``SKILLS``
    contributes itself. A literal contributes nothing, which is the right answer -- a
    hardcoded ``True`` published under a capability name is the exact shape this
    section exists to catch.
    """
    fn = next(
        m
        for m in _settings_class().body
        if isinstance(m, ast.FunctionDef) and m.name == "redacted"
    )
    ret = next(n for n in ast.walk(fn) if isinstance(n, ast.Return))
    assert isinstance(ret.value, ast.Dict), "redacted() no longer returns a dict literal"
    claims: dict[str, list[str]] = {}
    for key, value in zip(ret.value.keys, ret.value.values):
        fields = {
            n.attr
            for n in ast.walk(value)
            if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id == "self"
        }
        constants = {
            n.id for n in ast.walk(value) if isinstance(n, ast.Name) and n.id.isupper()
        }
        claims[key.value] = sorted(fields | constants)
    return claims


def _reads_symbol(symbol: str) -> list[str]:
    """Shipping modules that read ``symbol`` -- a ``Settings`` field or a constant."""
    if symbol.isupper():
        pat = re.compile(rf"\b{re.escape(symbol)}\b")
        return [
            str(p.relative_to(SOLUTION_ROOT))
            for p in sorted((SOLUTION_ROOT / "src").rglob("*.py"))
            if p != CONFIG_PY
            and "__pycache__" not in p.parts
            and pat.search(p.read_text(encoding="utf-8"))
        ]
    return _consumers(symbol)


def _unbacked_claims(claims: dict[str, list[str]]) -> list[str]:
    return sorted(
        key
        for key, symbols in claims.items()
        if any(t in key for t in SUSPECT_CAPABILITY_TOKENS)
        and not any(_reads_symbol(s) for s in symbols)
    )


def test_the_health_endpoint_claims_no_capability_this_system_lacks():
    """``redacted()`` is an attestation, not a dump of the settings object.

    It used to report ``judge_model``, two search index names and ``search_enabled``.
    None of the three was real: ``judge.py`` makes no model call and no search client
    is constructed anywhere in this package. Unread config is inert, but *published*
    config is a claim, made to the one surface an operator checks first. See F22.

    This was a word blocklist, and a blocklist can only answer the question it was
    written for. When ``ac-shopping-tools`` was genuinely built and attached, the test
    failed on the word ``toolbox`` -- correct by its own rule, wrong about the system
    -- and the cheap repair was to strike the word, which would have left the guard
    unable to catch the next toolbox that *was* imaginary. So the words are now only a
    filter for which keys get examined; the verdict comes from the same field-to-
    consumer walk the section above uses.
    """
    claims = _redacted_claims()
    assert set(claims) == set(_load_settings_for_shape().redacted()), (
        "the AST read of redacted() disagrees with the dict it returns at run time"
    )
    unbacked = _unbacked_claims(claims)
    assert not unbacked, (
        f"/api/health publishes {unbacked}, which nothing under src/ reads. A "
        f"published name is a claim; back it or stop publishing it."
    )


def test_the_health_claim_walk_can_actually_fail():
    """Otherwise the test above lets this system publish anything it likes.

    Three shapes, because the walk has three ways to be wrong: a field that exists and
    is read by nothing, a claim built from no symbol at all, and a claim that is
    genuinely backed and must not be flagged.
    """
    assert _unbacked_claims({"search_enabled": ["search_endpoint"]}) == ["search_enabled"]
    assert _unbacked_claims({"toolbox_active": []}) == ["toolbox_active"]
    assert _unbacked_claims({"toolbox_active": ["toolbox_active"]}) == []
    # A key with no suspect word in it is never examined. That is the filter working
    # as designed, and the reason the three assertions above it carry the weight.
    assert _unbacked_claims({"cosmos_database": []}) == []


def _load_settings_for_shape():
    """The settings object, built with whatever environment the suite already has."""
    from shopping_concierge.config import settings

    return settings()


def test_both_dockerfiles_run_a_real_console_script():
    scripts = checker._console_scripts()
    for name in ("Dockerfile", "Dockerfile.agent"):
        cmd = checker._dockerfile_cmd(name)
        assert cmd, f"{name} has no JSON-form CMD"
        assert cmd[0] in scripts, f"{name} runs {cmd[0]}, not in {sorted(scripts)}"


def test_the_agent_dockerfile_and_the_startup_command_agree():
    svc = _agent_service(checker._load_azure_yaml())
    path = (svc.get("docker") or {}).get("path", "Dockerfile").lstrip("./")
    assert checker._dockerfile_cmd(path) == svc["startupCommand"].split()


def _instructions(name: str) -> str:
    """A Dockerfile with its comments removed.

    Checked against instructions rather than raw text on purpose. The first version of
    the test below matched the whole file and failed on ``Dockerfile.agent`` — because
    the comment explaining why there is no node stage contains the word ``node``. A
    check that fires on the sentence documenting the correct behaviour is the same
    defect this repository found seven times in its own evaluation datasets, and it is
    no more acceptable here.
    """
    return "\n".join(
        line
        for line in (SOLUTION_ROOT / name).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def test_the_api_dockerfile_builds_the_web_bundle_and_the_agent_one_does_not():
    """The agent speaks a protocol to the platform; there is no browser on the far end.

    A React bundle in that image would be pull latency and attack surface with no user.
    """
    api = _instructions("Dockerfile")
    agent = _instructions("Dockerfile.agent")
    assert "npm run build" in api and "web/dist" in api
    assert "npm" not in agent and "node:" not in agent


def test_the_api_dockerfile_installs_editable():
    """``api.py`` resolves the SPA relative to its own ``__file__``.

    A non-editable install puts a second copy of the package in site-packages with no
    ``web/`` beside it, and the UI 404s while every API route works — a failure that
    looks like a frontend bug and is not.

    Comments stripped for the opposite reason to the test above: the Dockerfile header
    explains ``pip install -e .`` in prose, so a raw-text match would keep passing
    after somebody deleted the instruction itself. An unearned pass and an unearned
    failure mislead in the same direction.
    """
    assert "pip install -e ." in _instructions("Dockerfile")


def test_every_third_party_import_in_src_has_a_declared_provider():
    """The manifest names a distribution for everything this package imports.

    The release verifier already asks this, once, at export time. That was late: a
    direct ``azure.core`` import went into the store with the conditional write, the
    manifest was not touched, and the tree sat that way through a full green suite
    because nothing a test ran could tell the difference — azure-core is underneath
    every other ``azure-*`` dependency here, so it is always installed. It would have
    surfaced on the first export after the change, as a fail in a gate that is meant to
    confirm work rather than discover it.

    So the same check is asked here, where it costs a tenth of a second and answers at
    the moment the import is written. The verifier is imported by path rather than
    reimplemented, because two tables that can disagree are worse than one that is
    reached awkwardly.
    """
    path = SOLUTION_ROOT.parent / "scripts" / "release_verify.py"
    assert path.is_file(), (
        f"{path} is missing; the repository root is the unit that ships, and this "
        "check lives there"
    )
    spec = importlib.util.spec_from_file_location("_release_verify", path)
    assert spec and spec.loader
    verify = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify)

    src = SOLUTION_ROOT / "src"
    declared = verify.declared_dependencies(SOLUTION_ROOT / "pyproject.toml")
    used = verify.source_imports(src, {p.name for p in src.iterdir() if p.is_dir()})
    assert used, "no third-party imports found at all, so this proves nothing"

    unresolved: list[str] = []
    for module, where in sorted(used.items()):
        parts = module.split(".")
        for depth in range(len(parts), 0, -1):
            providers = verify.IMPORT_PROVIDERS.get(".".join(parts[:depth]))
            if providers is None:
                continue
            absent = [d for d in providers if verify.canonical(d) not in declared]
            if absent:
                unresolved.append(f"{module} needs {'+'.join(absent)} ({where})")
            break
        else:
            unresolved.append(f"{module} has no provider in IMPORT_PROVIDERS ({where})")

    assert not unresolved, "; ".join(unresolved)


def test_the_dockerignore_excludes_env_but_keeps_the_example():
    """Everything a layer copies is in the image history even if a later layer deletes it."""
    lines = [
        ln.strip()
        for ln in (SOLUTION_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    ]
    assert ".env" in lines and ".env.*" in lines
    assert "!.env.example" in lines


def test_the_dockerignore_keeps_the_vendored_interpreter_out_of_the_build_context():
    """A 170 MB CPython install sits in this folder and nobody here put it there.

    The Python manager dropped it in; ``remoteBuild: true`` means the whole context is
    uploaded to the registry before the first layer is built, so an unexcluded copy is
    170 MB on the wire every time anyone deploys. None of today's ``COPY`` lines are
    broad enough to bake it into a layer, which is the only reason this is a cost
    problem rather than a correctness one — and exactly why it would go unnoticed.
    """
    lines = [
        ln.strip()
        for ln in (SOLUTION_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    ]
    assert "Python/" in lines, (
        "the vendored CPython install is back in the build context; it is excluded on "
        "purpose, see the comment beside it in .dockerignore"
    )


def test_the_container_app_is_tagged_for_azd_service_discovery():
    """Without the tag azd provisions fine and then has nowhere to put the image."""
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    assert "azd-service-name" in bicep
    services = checker._load_azure_yaml()["services"]
    containerapps = [n for n, s in services.items() if isinstance(s, dict) and s.get("host") == "containerapp"]
    assert containerapps, "no containerapp service declared"
    for name in containerapps:
        assert name in bicep, f"azure.yaml declares '{name}' but no Bicep resource is tagged with it"


def test_the_infrastructure_creates_nothing_that_is_shared():
    """The estate is shared. This template may create only what nobody else has.

    A Bicep file that declared the Foundry account, Cosmos, AI Search or the
    Application Insights component would either fail on first provision or, worse,
    succeed and reconfigure a resource another team depends on.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    declared = set(re.findall(r"^resource\s+\w+\s+'([^@']+)@", bicep, re.MULTILINE))
    forbidden = {
        "Microsoft.CognitiveServices/accounts",
        "Microsoft.DocumentDB/databaseAccounts",
        "Microsoft.Search/searchServices",
        "Microsoft.Insights/components",
        "Microsoft.KeyVault/vaults",
        "Microsoft.MachineLearningServices/workspaces",
    }
    assert not (declared & forbidden), f"template creates shared resources: {declared & forbidden}"


def test_the_ingress_port_matches_the_port_the_api_listens_on():
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    assert "targetPort: 8080" in bicep
    assert "AC_API_PORT=8080" in _instructions("Dockerfile")


def test_the_connection_string_reaches_the_container_as_a_secret_not_a_literal():
    """It embeds an ingestion key — the only secret material in this system."""
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    assert "secretRef: 'appinsights-connection-string'" in bicep
    assert "@secure()" in bicep


# ---------------------------------------------------------------------------------
# Who the caller is, as deployed
# ---------------------------------------------------------------------------------
#
# `AC_ENV=hosted` means the API refuses to start unless the deployment has stated its
# authentication posture. What follows reads that statement out of the template and runs
# it through the app's own rule, rather than restating the rule here: a test asserting
# "platform implies AC_AUTH_TRUSTED_INGRESS=1" as a string would still pass with the
# ternary inverted, and an inverted ternary is the only mistake in this wiring worth
# catching.

TEST_TENANT = "00000000-0000-0000-0000-000000000000"
TEST_CLIENT_ID = "11111111-2222-3333-4444-555555555555"

_AUTH_ENV = re.compile(r"\{\s*name:\s*'(AC_AUTH_[A-Z_]+)'\s*value:\s*([^\n]+?)\s*\}")
_AUTH_VAR = re.compile(r"^var (platformAuth|browserSignIn) = (.+)$", re.MULTILINE)
_HOSTED_ENV = re.compile(r"name: 'AC_ENV'\s*value: '([^']+)'")


def _bicep_value(expression: str, scope: dict) -> object:
    """A reader for the handful of Bicep shapes the auth wiring uses.

    Deliberately small. It refuses anything it does not recognise instead of guessing,
    so a template that grows a new construct fails here loudly rather than being
    evaluated wrongly and quietly.
    """
    expression = expression.strip()
    ternary = re.fullmatch(r"(.+?)\s*\?\s*'([^']*)'\s*:\s*'([^']*)'", expression)
    if ternary:
        return ternary.group(2 if _bicep_value(ternary.group(1), scope) else 3)
    if "&&" in expression:
        return all(_bicep_value(part, scope) for part in expression.split("&&"))
    negated = re.fullmatch(r"!(.+)", expression)
    if negated:
        return not _bicep_value(negated.group(1), scope)
    emptiness = re.fullmatch(r"empty\((\w+)\)", expression)
    if emptiness:
        return not _bicep_value(emptiness.group(1), scope)
    equality = re.fullmatch(r"(\w+) == '([^']*)'", expression)
    if equality:
        return _bicep_value(equality.group(1), scope) == equality.group(2)
    literal = re.fullmatch(r"'([^']*)'", expression)
    if literal:
        return literal.group(1)
    assert expression in scope, (
        f"main.bicep uses {expression!r} and this reader cannot evaluate it"
    )
    return scope[expression]


def _hosted_auth_env(**parameters: str) -> dict[str, str]:
    """The ``AC_AUTH_*`` the template would put in the container, for given parameters."""
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    scope: dict = {
        "authMode": "demo",
        "authClientId": "",
        "authAudience": "",
        "authTenantId": TEST_TENANT,
        # Empty, as the template declares it. This one is not cosmetic: it is what
        # decides whether the ingress gets a login or only validates tokens, so a
        # parameter set that omits it is asking about the API-only posture.
        "authClientSecret": "",
    }
    scope.update(parameters)
    for name, expression in _AUTH_VAR.findall(bicep):
        scope[name] = _bicep_value(expression, scope)
    found = _AUTH_ENV.findall(bicep)
    assert len(found) >= 3, "the env scan found almost nothing; it is probably broken"
    return {name: str(_bicep_value(expression, scope)) for name, expression in found}


def _apply_hosted_env(monkeypatch, env: dict[str, str]) -> None:
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    hosted = _HOSTED_ENV.search(bicep)
    assert hosted, "the template sets no AC_ENV, so none of these rules would apply"
    assert hosted.group(1) != "local", (
        "AC_ENV=local turns off every deployed-environment check in identity.py"
    )
    monkeypatch.setenv("AC_ENV", hosted.group(1))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    settings_module.reset_settings()


@pytest.mark.parametrize("parameters", [
    pytest.param({}, id="default"),
    pytest.param(
        {"authMode": "platform", "authClientId": TEST_CLIENT_ID}, id="platform",
    ),
    pytest.param(
        {"authMode": "bearer", "authAudience": "api://ac-shopping-deployed"}, id="bearer",
    ),
])
def test_the_hosted_container_starts_under_the_authentication_the_template_ships(
    monkeypatch, parameters,
):
    """The template's output, fed to the check that decides whether the app comes up.

    Two files, two authors, two reasons to change. The app grew a rule — a deployed
    environment has to say whether it authenticates anyone — and a template that had
    never heard of it provisions cleanly, passes every string assertion in this file, and
    then produces a container that crash-loops with nobody the wiser until somebody opens
    the URL.
    """
    _apply_hosted_env(monkeypatch, _hosted_auth_env(**parameters))
    assert identity.startup_problem() == ""


def test_a_template_claiming_platform_without_the_ingress_is_refused(monkeypatch):
    """The control. Without this the test above proves only that three configurations
    happen to be valid, not that an invalid one is caught.

    ``authMode=platform`` with no client id creates no authConfig, so nothing in front of
    the container strips ``x-ms-client-principal-id`` on the way in. The template must
    report that honestly and the app must refuse — the failure being guarded against is
    a container that advertises verified identity and serves a forged header.
    """
    env = _hosted_auth_env(authMode="platform")
    assert env["AC_AUTH_TRUSTED_INGRESS"] == "0", (
        "the template promised a trusted ingress it is not creating"
    )
    _apply_hosted_env(monkeypatch, env)
    assert "AC_AUTH_TRUSTED_INGRESS" in identity.startup_problem()


# ---------------------------------------------------------------------------------
# Whether a person can sign in to what the template built
# ---------------------------------------------------------------------------------

#: Not a secret. Its only property that matters here is being non-empty, which is what
#: `browserSignIn` keys on; nothing in this suite sends it anywhere.
PLACEHOLDER_SECRET = "placeholder-not-a-real-secret"


@pytest.mark.parametrize("parameters, advertised", [
    pytest.param({}, "0", id="demo-authenticates-nobody"),
    pytest.param({"authMode": "bearer"}, "0", id="bearer-expects-a-token-already-held"),
    pytest.param(
        {"authMode": "platform", "authClientId": TEST_CLIENT_ID},
        "0", id="platform-validating-tokens-only",
    ),
    pytest.param(
        {"authMode": "platform", "authClientId": TEST_CLIENT_ID,
         "authClientSecret": PLACEHOLDER_SECRET},
        "1", id="platform-with-a-login-behind-it",
    ),
])
def test_the_template_tells_the_container_whether_it_built_a_login(parameters, advertised):
    """Two ``platform`` deployments, one mode name, and only one of them has a sign-in.

    Supplying a client secret is what turns the ingress into something a browser can
    complete a login against: the authorization-code leg exchanges a code at the token
    endpoint, and that exchange is what the secret is for. Without one the ingress
    validates tokens that arrive and answers everyone else 401 at the door.

    Both are ``authMode=platform``, both produce the same default ``/.auth/login/aad``,
    and from inside the container the two are indistinguishable — which is how inferring
    the capability advertised a Sign in button whose first hop is a refusal. The template
    is the only party that knows, because it is the thing that decides.
    """
    env = _hosted_auth_env(**parameters)
    assert env["AC_AUTH_BROWSER_SIGN_IN"] == advertised
    if advertised == "1":
        # The inversion worth catching: a button offering to start a login at an ingress
        # that was never created. `platformAuth` gates both, so this cannot currently
        # happen — which is the point of asserting it rather than assuming it.
        assert env["AC_AUTH_TRUSTED_INGRESS"] == "1"


def test_the_advertised_sign_in_and_the_secret_that_performs_it_are_one_decision():
    """Read structurally, because the two live two hundred lines apart in the same file.

    The flag is a claim about the ingress; the secret is what makes the claim true. Wired
    to two conditions that merely agree today, they drift apart in whichever direction the
    next edit breaks them: a deployment advertising a login it has no secret to perform,
    or one holding a secret and telling the container not to offer it.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    flag = re.search(r"name: 'AC_AUTH_BROWSER_SIGN_IN'\s*value: ([^\n]+)", bicep)
    assert flag, "the container is told nothing about whether it has a sign-in to offer"

    secret = re.search(r"(\w+)\s*\?\s*\[\s*\{\s*name: 'easyauth-client-secret'", bicep)
    assert secret, "the ingress is given no client secret, so no login could complete"

    assert secret.group(1) in flag.group(1), (
        f"AC_AUTH_BROWSER_SIGN_IN comes from {flag.group(1).strip()!r} and the client "
        f"secret from {secret.group(1)!r}. The flag has to follow the secret; otherwise "
        "it is an offer of a login the ingress has nothing to perform it with."
    )


def test_an_extra_client_id_survives_the_space_after_the_comma():
    """``'a,b'`` and ``'a, b'`` are one list to the operator who typed them, two to ``split``.

    This value lands in ``allowedApplications``, which compares client ids exactly. An
    entry arriving as ``' 1111-...'`` matches nothing, and it fails in the direction that
    wastes the most time: the parameter names the client, the portal shows it listed, and
    the token is refused anyway with nothing in the configuration looking wrong.

    Structural rather than evaluated. The functions in this expression are ARM's, and a
    Python reimplementation of ``split``/``trim``/``filter`` here would be testing the
    reimplementation. What is checked is that each correction is present, that the
    untrimmed form no longer reaches the output, and that the result is used.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    extra = re.search(r"^var extraClients = (.+)$", bicep, re.MULTILINE)
    allowed = re.search(r"^var allowedClients = (.+)$", bicep, re.MULTILINE)
    assert extra and allowed, "the allowed-caller list is not built where this expects"

    assert "split(authAllowedClientIds, ',')" in extra.group(1), (
        "the comma-separated parameter is no longer the source of the extra clients"
    )
    assert "trim(" in extra.group(1), "a space after a comma is still part of the id"
    assert "!empty(" in extra.group(1), (
        "a trailing comma still contributes an empty entry to allowedApplications"
    )
    assert "split(" not in allowed.group(1), (
        "allowedClients splits the parameter itself again, which is the untrimmed form "
        "this replaced"
    )
    assert allowed.group(1).startswith("union("), (
        "concat duplicates the application's own id when an operator names it again; "
        "union is what makes repeating it a no-op"
    )
    assert "allowedApplications: allowedClients" in bicep, (
        "the trimmed list is built and never used, which is worse than not building it"
    )


# ---------------------------------------------------------------------------------
# What the deployed agent is actually composed of
# ---------------------------------------------------------------------------------
#
# The toolbox and the memory store default OFF in the image, for a good reason: they
# are reached over the project data plane with this process's Entra identity, so they
# cannot work offline, in CI or in the evaluation harness. The hosted container is the
# one place they can, and for a while the template did not say so — it set twenty-one
# environment variables and neither of these two. The result provisioned cleanly,
# started cleanly, passed every check in this file, and served an agent with no toolbox,
# no skills and no memory while the hosted agent service beside it attached all three.
#
# Read out of the template and run through the app's own rule, for the same reason the
# auth section above does it: asserting the literal '1' would still pass with the
# ternary inverted, and an inverted ternary is the mistake worth catching.

_PLATFORM_ENV = re.compile(
    r"\{\s*name:\s*'(AC_(?:TOOLBOX|MEMORY)_ENABLED)'\s*value:\s*([^\n]+?)\s*\}"
)
_BOOL_PARAM = re.compile(r"^param (\w+) bool = (true|false)$", re.MULTILINE)

# Supplied by azd from the environment at deploy time, so it is not a literal in the
# template. Both properties below need a project endpoint to be reachable at all, and
# the deployment that has none has a larger problem than this test.
TEST_PROJECT_ENDPOINT = "https://example.invalid/api/projects/p"


def _hosted_platform_env(**parameters: bool) -> dict[str, str]:
    """The two composition flags the template would put in the container.

    Parameter defaults come out of the template rather than being restated here. A test
    carrying its own copy of ``= true`` keeps passing on the day someone flips the
    template to ``= false``, which is precisely the drift it exists to detect.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    scope: dict = {
        name: value == "true" for name, value in _BOOL_PARAM.findall(bicep)
    }
    scope.update(parameters)
    found = _PLATFORM_ENV.findall(bicep)
    assert len(found) == 2, (
        f"the template sets {[n for n, _ in found]} of the two composition flags; "
        f"a hosted container that is not told about one of them silently drops it"
    )
    return {name: str(_bicep_value(expression, scope)) for name, expression in found}


def _apply_hosted_platform_env(monkeypatch, env: dict[str, str]) -> None:
    """The hosted world, including the variables the template deliberately leaves unset.

    The suite runs with ``AC_OFFLINE=1`` — it has no Azure — and offline defeats both
    properties on its own. The template sets no ``AC_OFFLINE``, so a hosted container
    takes the image default of false; clearing it here reproduces that rather than
    inventing it, and the assertion is what keeps the two statements tied together.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    assert "AC_OFFLINE" not in bicep, (
        "the template now sets AC_OFFLINE, so clearing it below no longer reproduces "
        "what a hosted container sees"
    )
    monkeypatch.delenv("AC_OFFLINE", raising=False)
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", TEST_PROJECT_ENDPOINT)
    _apply_hosted_env(monkeypatch, env)


def test_the_hosted_container_tries_to_attach_the_toolbox_and_the_memory_store(
    monkeypatch,
):
    """The template's own output, fed to the predicates ``build_agent`` branches on.

    The subject is the *decision*, not the outcome. ``toolbox_active`` and
    ``memory_active`` are predicates over settings: true means this container will try.
    Whether the toolbox answered, published a matching tool, or timed out is not
    knowable from a template and is not asserted here — that lives in
    ``agent.composition()`` and, past ``entered``, only in telemetry from a served turn.

    Which leaves this test with a real and narrow job: a template that shipped the image
    defaults would make both predicates false, and the container would build an agent
    with the in-image tools alone and never once try to reach either object.
    """
    _apply_hosted_platform_env(monkeypatch, _hosted_platform_env())

    cfg = settings_module.settings()
    assert cfg.toolbox_active, (
        f"the hosted container reaches {cfg.toolbox_url or 'no toolbox endpoint'} and "
        f"would build an agent with the in-image tools only"
    )
    assert cfg.memory_active, (
        "the hosted container would build an agent with no platform memory, so every "
        "session would start without the profile the previous one observed"
    )


@pytest.mark.parametrize("off", ["toolboxEnabled", "memoryEnabled"])
def test_turning_either_one_off_in_the_template_turns_it_off_in_the_container(
    monkeypatch, off,
):
    """The control, and the operator's escape hatch in one.

    Without it the test above proves only that two booleans are currently true. With
    it, the wiring is shown to carry the decision in both directions and one parameter
    is shown not to move the other — they are separate parameters because they fail for
    separate reasons, and a template that collapsed them would pass a one-sided test.
    """
    _apply_hosted_platform_env(monkeypatch, _hosted_platform_env(**{off: False}))

    cfg = settings_module.settings()
    assert cfg.toolbox_active is (off != "toolboxEnabled")
    assert cfg.memory_active is (off != "memoryEnabled")


def _apply_agent_env(monkeypatch, env: dict) -> None:
    """The agent manifest's ``env:`` block, in the process, as the platform would set it.

    Only the literals. ``${...}`` entries are substituted by azd from the environment at
    deploy time, and none of them is an ``AC_AUTH_*`` or ``AC_ENV`` — the values this
    check turns on are all written out in the file, which is the property that makes
    reading it meaningful rather than approximate.
    """
    for name, value in env.items():
        if not (isinstance(value, str) and "${" in value):
            monkeypatch.setenv(name, str(value))
    settings_module.reset_settings()


def test_the_hosted_agent_starts_under_the_authentication_its_manifest_ships(monkeypatch):
    """The same check as the Container App above, for the process that had no such check.

    The container app's wiring is read out of ``main.bicep`` and fed to
    ``startup_problem()`` three tests up. The hosted agent is configured in a different
    file, by a different mechanism, and nothing did the equivalent for it — so the exact
    failure that test's docstring describes happened to the other process instead.

    ``host.py`` sets ``AC_ENV: hosted`` in the manifest and treats ``startup_problem()``
    as fatal, unlike ``api.py``, which only reports it on ``/api/health``. With
    ``AC_AUTH_MODE`` unset it defaults to ``demo``; ``demo_permitted()`` is false outside
    ``local``; the container exits at startup. Every string assertion in this file passed,
    ``azd deploy`` reported success, and the agent version registered — the deployment is
    only observably broken if something invokes it.

    What makes this cheap to get wrong is that ``host.py``'s module docstring *describes*
    this opt-in as though it were configured. A docstring is not a manifest. This test is
    the thing that makes the sentence true.
    """
    _apply_agent_env(monkeypatch, _agent_service(checker._load_azure_yaml()).get("env", {}))
    assert settings_module.settings().environment != "local", (
        "AC_ENV=local turns off every deployed-environment check in identity.py, so this "
        "would pass without establishing anything"
    )
    assert identity.startup_problem() == ""


def test_the_agent_manifest_check_can_actually_fail(monkeypatch):
    """The control. Drop the opt-in and the check above must object.

    Without this, the test above proves only that one configuration happens to be valid —
    not that it is reading the manifest, and not that removing the line is caught. The
    assertion names the variable because that is what the reader of a red test needs.
    """
    env = dict(_agent_service(checker._load_azure_yaml()).get("env", {}))
    removed = env.pop("AC_AUTH_ALLOW_DEMO", None)
    assert removed is not None, (
        "the manifest no longer sets AC_AUTH_ALLOW_DEMO, so this control removes nothing"
    )
    monkeypatch.delenv("AC_AUTH_ALLOW_DEMO", raising=False)
    _apply_agent_env(monkeypatch, env)
    assert "AC_AUTH_ALLOW_DEMO" in identity.startup_problem()


def test_the_flag_and_the_ingress_are_gated_on_the_same_thing():
    """Read structurally, because the two live ninety lines apart in the same file."""
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    gate = re.search(
        r"resource \w+ 'Microsoft\.App/containerApps/authConfigs@[^']+' = if \((\w+)\)",
        bicep,
    )
    assert gate, "platform mode has nothing standing in front of the container"

    flag = re.search(r"name: 'AC_AUTH_TRUSTED_INGRESS'\s*value: ([^\n]+)", bicep)
    assert flag and gate.group(1) in flag.group(1), (
        f"AC_AUTH_TRUSTED_INGRESS comes from {flag.group(1).strip()!r} and the authConfig "
        f"from {gate.group(1)!r}. The flag has to follow the resource; otherwise it is a "
        "claim about a network nobody built."
    )
    assert "unauthenticatedClientAction: 'Return401'" in bicep, (
        "the API-only posture is gone. A deployment with no sign-in configured must "
        "still turn unauthenticated callers away at the ingress: nothing behind it "
        "could offer them a way in, so letting them reach it achieves nothing"
    )


def test_anonymous_reach_is_only_offered_where_there_is_a_sign_in_to_complete():
    """``AllowAnonymous`` must be a branch, never the posture.

    This pair is the infrastructure half of a defect that reached customers: the ingress
    was serving the SPA to anonymous browsers while the template still described a
    posture that refused them, and the SPA had no sign-in to offer either way. Both
    halves have to hold together — a caller who is let through the door has to be told
    where the door is.

    Read structurally rather than by string, because the thing being asserted is which
    condition the relaxation hangs off, and that is not visible in the text alone.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")

    anon = re.search(
        r"globalValidation: (\w+)\s*\n?\s*\?\s*\{\s*\n\s*"
        r"unauthenticatedClientAction: 'AllowAnonymous'",
        bicep,
    )
    assert anon, (
        "AllowAnonymous must be the branch of a condition, not the only posture. "
        "Letting every caller reach the container is defensible only when a sign-in "
        "exists for them to complete"
    )
    condition = anon.group(1)

    gate = re.search(rf"var {condition} = ([^\n]+)", bicep)
    assert gate, f"{condition} is used but never defined"
    assert "authClientSecret" in gate.group(1), (
        f"{condition} is {gate.group(1).strip()!r}. Browser sign-in has to be gated on "
        "the secret that makes it possible, not on a flag somebody can set without one: "
        "the authorization-code exchange cannot complete without it, so a deployment "
        "claiming a sign-in it cannot finish would send every caller into a dead end"
    )

    # The relaxation and the redirect are one decision. Allowing anonymous requests
    # without naming the provider leaves /.auth/login with nowhere to send anybody,
    # which is the same unusable deployment with an extra step.
    assert re.search(
        r"unauthenticatedClientAction: 'AllowAnonymous'\s*\n(?:\s*//[^\n]*\n)*"
        r"\s*redirectToProvider: 'azureactivedirectory'",
        bicep,
    ), "AllowAnonymous without redirectToProvider: callers are let in with no way to sign in"


def test_the_client_secret_is_referenced_by_name_and_never_carried_in_the_template():
    """A secret in a template is a secret in source control, in history, and in what-if."""
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")

    assert re.search(r"@secure\(\)\s*\nparam authClientSecret string", bicep), (
        "authClientSecret must be @secure() or its value is echoed into deployment "
        "history and every what-if that touches this template"
    )
    assert "clientSecretSettingName: 'easyauth-client-secret'" in bicep, (
        "the provider must name a Container App secret rather than take a value"
    )
    assert "clientSecret:" not in bicep, (
        "the provider is being handed a literal secret instead of the name of one"
    )

    secret = re.search(
        r"name: 'easyauth-client-secret'\s*\n\s*value: (\w+)", bicep
    )
    assert secret and secret.group(1) == "authClientSecret", (
        "the named secret must be fed from the secure parameter and nothing else"
    )


def test_a_completed_sign_in_is_an_audience_this_api_accepts():
    """The login succeeds and the app still 401s, unless both audiences are listed.

    A token *requested for* this API carries ``api://<client id>``; the id token the
    sign-in itself hands back carries the bare client id. A browser completing the
    redirect flow arrives with the second. Listing only the first is a configuration
    that passes every review and fails every customer.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")

    block = re.search(
        r"allowedAudiences: (\w+)\s*\n\s*\?\s*\[(.*?)\]\s*\n\s*:\s*\[(.*?)\]",
        bicep,
        re.DOTALL,
    )
    assert block, "allowedAudiences is not conditional on the sign-in posture"
    with_sign_in = block.group(2)
    assert "authClientId\n" in with_sign_in or with_sign_in.rstrip().endswith("authClientId"), (
        "the browser branch does not accept the bare client id, which is the audience "
        "its own sign-in issues"
    )

    policy = re.search(r"allowedApplications: (\w+)", bicep)
    assert policy, (
        "no defaultAuthorizationPolicy: any application in the tenant that can get a "
        "token for this audience would be accepted"
    )


def test_the_template_reader_can_actually_fail():
    """The reader above is the load-bearing part of three tests and has no other cover."""
    scope = {"authMode": "platform", "authClientId": "abc", "authAudience": ""}
    assert _bicep_value("authMode == 'platform' && !empty(authClientId)", scope) is True
    assert _bicep_value("authMode == 'demo' && !empty(authClientId)", scope) is False
    assert _bicep_value("authMode == 'platform' && !empty(authAudience)", scope) is False
    assert _bicep_value("authMode == 'demo' ? '1' : '0'", scope) == "0"
    assert _bicep_value("authMode == 'platform' ? '1' : '0'", scope) == "1"
    with pytest.raises(AssertionError):
        _bicep_value("someFunctionNobodyTaughtItAbout(authMode)", scope)


def test_no_deployment_file_names_the_sibling_solution():
    """The two trees are near-identical and the second was ported from the first."""
    for name in ("azure.yaml", "Dockerfile", "Dockerfile.agent", ".dockerignore",
                 "infra/main.bicep", "infra/main.parameters.json",
                 "scripts/grant_roles.sh"):
        text = (SOLUTION_ROOT / name).read_text(encoding="utf-8").lower()
        assert SIBLING not in text, f"{name} mentions '{SIBLING}'"


def test_azure_yaml_connects_to_the_existing_project_and_manages_no_model():
    """Declaring the models would hand azd authority over deployments others use."""
    project = [
        s for s in checker._load_azure_yaml()["services"].values()
        if isinstance(s, dict) and s.get("host") == "azure.ai.project"
    ]
    assert len(project) == 1
    assert project[0].get("endpoint"), "no endpoint: azd would provision a new project"
    assert "deployments" not in project[0]


# ---------------------------------------------------------------------------------
# The checker must actually fail
# ---------------------------------------------------------------------------------


def test_it_catches_an_agent_name_from_another_workload(monkeypatch, config):
    """The one this script exists for. create_version upserts by name, silently.

    The name is fictional on purpose. This test originally used a real neighbouring
    workload's agent name, on the reasoning that the most realistic collision makes the
    best test -- and ``test_no_root_application_identifier_appears_anywhere_in_the_project``
    failed it, correctly. The check needs *a* name outside the namespace, not a
    specific one, so nothing is lost by inventing one; and writing a real neighbour's
    name into a file in order to demonstrate care about not overwriting neighbours was
    the wrong trade however it is argued.
    """
    _agent_service(config)["name"] = "someone-elses-deployed-agent"
    found = _problems_for(monkeypatch, config)
    assert any("someone-elses-deployed-agent" in p and "overwrite" in p for p in found)


def test_it_catches_the_sibling_solutions_database(monkeypatch, config):
    _agent_service(config)["env"]["COSMOS_DATABASE"] = f"ac-{SIBLING}"
    found = _problems_for(monkeypatch, config)
    assert any("COSMOS_DATABASE" in p for p in found)


def test_it_catches_a_reserved_connection_string(monkeypatch, config):
    _agent_service(config)["env"]["APPLICATIONINSIGHTS_CONNECTION_STRING"] = "x"
    found = _problems_for(monkeypatch, config)
    assert any("APPLICATIONINSIGHTS_CONNECTION_STRING" in p for p in found)


def test_it_catches_a_reserved_prefix(monkeypatch, config):
    """The defect that moved this solution's agent name to ``AC_AGENT_NAME``."""
    _agent_service(config)["env"]["FOUNDRY_AGENT_NAME"] = f"{SOLUTION}-concierge-agent"
    found = _problems_for(monkeypatch, config)
    assert any("FOUNDRY_" in p and "reserved" in p for p in found)


def test_it_catches_a_protocol_version_the_code_does_not_serve(monkeypatch, config):
    for p in _agent_service(config)["protocols"]:
        if p["protocol"] == "responses":
            p["version"] = "1.0.0"
    found = _problems_for(monkeypatch, config)
    assert any("1.0.0" in p and "invocation" in p for p in found)


def test_it_catches_a_startup_command_that_is_not_an_entry_point(monkeypatch, config):
    _agent_service(config)["startupCommand"] = f"{SOLUTION}-hsot"
    found = _problems_for(monkeypatch, config)
    assert any("hsot" in p for p in found)


def test_it_catches_a_startup_command_that_drifted_from_the_dockerfile(monkeypatch, config):
    """Both halves are individually valid; only the disagreement is the bug."""
    _agent_service(config)["startupCommand"] = f"{SOLUTION}-api"
    found = _problems_for(monkeypatch, config)
    assert any("drift" in p for p in found)


def test_a_clean_config_produces_no_problems_after_all_that(monkeypatch, config):
    """The fixture is a deep copy; the mutations above must not have leaked."""
    assert _problems_for(monkeypatch, config) == []


# ---------------------------------------------------------------------------------
# scripts/grant_roles.sh
#
# The one script in the solution that changes a shared estate. It is driven here through
# a stub ``az`` on PATH and a synthetic subscription, so these tests contact nothing.
# ---------------------------------------------------------------------------------

GRANT_SCRIPT = SOLUTION_ROOT / "scripts" / "grant_roles.sh"

#: Nothing here names a real resource. Every value is a shape the parser must handle.
SYNTHETIC_ESTATE = {
    "AZURE_SUBSCRIPTION_ID": "00000000-1111-2222-3333-444444444444",
    "AZURE_RESOURCE_GROUP": "rg-example",
    "SEARCH_ENDPOINT": "https://example-search.search.windows.net",
    "AZURE_OPENAI_ENDPOINT": "https://example-foundry.openai.azure.com",
    # Deliberately awkward: a port and a trailing slash, which is how the Cosmos
    # endpoint is actually spelled, and a trailing slash on the project endpoint, which
    # parsed to the empty string before the guard below existed.
    "COSMOS_ENDPOINT": "https://example-cosmos.documents.azure.com:443/",
    "FOUNDRY_PROJECT_ENDPOINT":
        "https://example-foundry.services.ai.azure.com/api/projects/example-project/",
}

PRINCIPAL = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _run_grant(tmp_path, *args, **overrides):
    """Run the script with a stub ``az`` first on PATH, and report whether it was used.

    The stub is what makes the pair of tests below meaningful. Asserting that a dry run
    changes nothing is worth very little on its own — an empty file would pass it. The
    stub records every invocation, so the same mechanism proves both that ``--apply``
    reaches ``az`` and that the default does not.
    """
    import os
    import shutil
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)  # a test may run the script more than once
    log = tmp_path / "az-calls.log"
    log.unlink(missing_ok=True)
    (bin_dir / "az").write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{log.as_posix()}"\nexit 0\n',
        encoding="utf-8",
    )
    (bin_dir / "az").chmod(0o755)

    env = {**os.environ, **SYNTHETIC_ESTATE, **overrides}
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env.pop("COSMOS_DATABASE", None)  # the script's default is what is under test
    env.pop("COSMOS_ACCOUNT", None)   # force derivation from the endpoint
    if "COSMOS_RESOURCE_GROUP" not in overrides:
        env.pop("COSMOS_RESOURCE_GROUP", None)  # the single-group estate is the baseline
    if "AC_DECISION_ENABLED" not in overrides:
        env.pop("AC_DECISION_ENABLED", None)    # Decision-1 off is the baseline

    bash = shutil.which("bash")
    assert bash, "these tests drive a shell script and need bash on PATH"
    proc = subprocess.run(
        [bash, str(GRANT_SCRIPT), *args],
        capture_output=True, text=True, env=env, cwd=str(SOLUTION_ROOT),
    )
    # Read as bytes and split on newline only. ``splitlines`` also breaks on a lone
    # carriage return, which would silently repair the exact corruption these tests
    # exist to detect — a stray CR would look like two clean arguments lists rather
    # than one with a control character in it.
    raw = log.read_bytes().decode("utf-8") if log.exists() else ""
    calls = [ln for ln in raw.split("\n") if ln]
    return proc, calls


def test_the_bicep_points_at_a_role_script_that_exists():
    """It named this script before the script was written.

    A comment and an output description both send the reader to
    ``scripts/grant_roles.sh``. A dangling pointer in deployment instructions is read as
    an instruction to go and find it, and the natural place to look next is the root
    application, whose equivalent grants a different estate different roles.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    assert "scripts/grant_roles.sh" in bicep
    assert GRANT_SCRIPT.exists(), "main.bicep names a script that does not exist"


def test_the_script_tells_you_to_read_a_principal_id_the_bicep_really_emits():
    """The header says to grep ``azd env get-values`` for a specific variable.

    Which is only useful if the template emits that exact name. This is the kind of
    agreement that survives a rename in one file and not the other, and the failure is
    an empty grep result with nothing to suggest why.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    script = GRANT_SCRIPT.read_text(encoding="utf-8")
    outputs = set(re.findall(r"^output\s+(\w+)\s", bicep, re.MULTILINE))
    named = set(re.findall(r"\bAC_[A-Z_]+_PRINCIPAL_ID\b", script))
    assert named, "the script does not say where to get the principal id"
    assert named <= outputs, f"script names {named - outputs}, which main.bicep does not output"


def test_a_dry_run_reaches_az_not_even_once(tmp_path):
    """The default must be inert. This is the property the whole script is shaped around.

    Not one role assignment in this estate was made by this project, and the way that
    stops being true is somebody running this script to see what it would do.
    """
    proc, calls = _run_grant(tmp_path, "--principal", PRINCIPAL)
    assert proc.returncode == 0, proc.stderr
    assert calls == [], f"dry run invoked az: {calls}"
    assert "Nothing was changed" in proc.stdout


def test_apply_does_reach_az_so_the_test_above_is_not_vacuous(tmp_path):
    """The inverse, and the reason the one above means anything.

    A script that had been emptied, or whose argument parsing silently ignored
    ``--apply``, would pass the dry-run test perfectly. An unearned pass on a safety
    property is worse than no test, because it is a safety property people stop checking
    by hand once something claims to check it for them.
    """
    proc, calls = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    assert proc.returncode == 0, proc.stderr
    joined = "\n".join(calls)
    assert any(c.startswith("role assignment create") for c in calls), joined
    # Cosmos is a different command family entirely, not ARM role assignment. If this
    # one is missing the identity can read every model and index and not one document.
    assert any(c.startswith("cosmosdb sql role assignment create") for c in calls), joined


def test_the_cosmos_grant_stops_at_this_solutions_own_database(tmp_path):
    """Account scope would reach the sibling solution's data and the root application's.

    Both live in the same account. The difference between sharing an account and sharing
    a dataset is this one ``--scope`` argument, and an over-broad grant behaves
    identically to a correct one until somebody reads a document they should not have.
    """
    _, calls = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    cosmos = [c for c in calls if c.startswith("cosmosdb sql role assignment create")]
    assert len(cosmos) == 1, calls
    assert f"/dbs/ac-{SOLUTION}" in cosmos[0], cosmos[0]
    assert f"ac-{SIBLING}" not in cosmos[0], cosmos[0]


def test_a_cosmos_account_in_its_own_group_moves_only_the_cosmos_grant(tmp_path):
    """The shared estate may span groups: Foundry in one, the Cosmos account in another.

    ``COSMOS_RESOURCE_GROUP`` names the second. Unset, every scope stays in
    ``AZURE_RESOURCE_GROUP``; set, only the Cosmos command and both of its ids move, and
    the ARM grants on the Foundry account stay exactly where they were.
    """
    _, single = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    cosmos = [c for c in single if c.startswith("cosmosdb sql role assignment create")]
    assert len(cosmos) == 1 and "--resource-group rg-example " in cosmos[0], single

    _, split = _run_grant(
        tmp_path, "--principal", PRINCIPAL, "--apply", COSMOS_RESOURCE_GROUP="rg-example-data",
    )
    cosmos = [c for c in split if c.startswith("cosmosdb sql role assignment create")]
    assert len(cosmos) == 1, split
    assert "--resource-group rg-example-data " in cosmos[0], cosmos[0]
    assert cosmos[0].count("/resourceGroups/rg-example-data/providers/Microsoft.DocumentDB/") == 2, cosmos[0]
    assert "/resourceGroups/rg-example/" not in cosmos[0], cosmos[0]
    arm = [c for c in split if c.startswith("role assignment create")]
    assert arm and all("/resourceGroups/rg-example/providers/Microsoft.CognitiveServices/" in c for c in arm), arm


def test_decision_1_gets_its_foundry_models_grant_on_the_resource_only_when_enabled(tmp_path):
    """Decision-1 is a Foundry Model called on the resource, not the project.

    Cognitive Services OpenAI User covers OpenAI models only and Foundry User stops at the
    project, so a Decision-enabled identity without this grant fails every call with
    ``401 Principal does not have access to API/Operation``. Off, nothing calls it and
    nothing is granted.
    """
    _, off = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    assert not [c for c in off if "Cognitive Services User" in c], off

    proc, on = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply", AC_DECISION_ENABLED="1")
    assert proc.returncode == 0, proc.stderr
    decision = [c for c in on if "--role Cognitive Services User " in c]
    assert len(decision) == 1, on
    scope = decision[0].split("--scope ", 1)[1].split(" ", 1)[0]
    assert scope.endswith("/accounts/example-foundry"), scope
    assert "/projects/" not in scope, scope


def test_model_inference_is_granted_on_the_account_and_the_agent_role_on_the_project(tmp_path):
    """These two scopes are not interchangeable and the wrong one fails far from here.

    A project-scoped inference grant leaves every chat completion returning 401 while the
    portal shows the deployments perfectly well — which reads as a broken deployment, not
    as a scope that is one segment too long.
    """
    _, calls = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    inference = [c for c in calls if "Cognitive Services OpenAI User" in c]
    assert len(inference) == 1, calls
    assert "/projects/" not in inference[0], inference[0]

    agent = [c for c in calls if "Foundry User" in c or "Azure AI User" in c]
    assert agent, calls
    assert "/projects/example-project" in agent[0], agent[0]


def test_the_memory_store_gets_its_own_inference_grant_only_when_it_needs_one(tmp_path):
    """The branch ``SYNTHETIC_ESTATE`` never takes, driven deliberately.

    That estate puts the Azure OpenAI endpoint and the Foundry project on one account,
    which is both the common case and the case where the memory store needs no second
    grant: an account-scoped assignment already covers the project beneath it. So the
    other branch runs nowhere in this file on its own, and an untaken branch in the one
    script that changes a shared estate is not a branch anyone should trust.

    The failure it guards is quiet in the way that costs the most time. With the grant
    missing, the store is created, ``azd ai`` reports it healthy, every retrieval comes
    back empty, and the agent reads as a system that was built without memory rather
    than one with a role assignment on the wrong account.
    """
    _, same = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    assert len([c for c in same if "Cognitive Services OpenAI User" in c]) == 1, same

    _, split = _run_grant(
        tmp_path, "--principal", PRINCIPAL, "--apply",
        AZURE_OPENAI_ENDPOINT="https://example-openai.openai.azure.com",
    )
    inference = [c for c in split if "Cognitive Services OpenAI User" in c]
    assert len(inference) == 2, split
    # Account scope both times. A project-scoped inference grant is note 2's 401.
    assert not any("/projects/" in c for c in inference), inference
    accounts = {c.rsplit("/accounts/", 1)[1].split()[0] for c in inference}
    assert accounts == {"example-openai", "example-foundry"}, inference


def test_it_refuses_a_project_endpoint_with_no_project_segment(tmp_path):
    """This guard was written wrong the first time and a test is why it is not still wrong.

    The original checked that the last path segment was non-empty and unlike the whole
    string. A bare account endpoint passes that: ``${url##*/}`` on ``https://host``
    returns ``host``, because the last slash in the string is the one in ``https://``.
    The script then built a scope ending ``/projects/host.services.ai.azure.com`` and
    handed it to az, which reports a malformed resource id and names neither this script
    nor the variable behind it.
    """
    proc, calls = _run_grant(
        tmp_path, "--principal", PRINCIPAL, "--apply",
        FOUNDRY_PROJECT_ENDPOINT="https://example-foundry.services.ai.azure.com",
    )
    assert proc.returncode == 2
    assert "FOUNDRY_PROJECT_ENDPOINT" in proc.stderr
    assert calls == [], "refused the input and called az anyway"


def test_it_refuses_to_run_without_a_principal(tmp_path):
    """A grant to the wrong identity is not self-correcting: nothing fails and nobody
    is notified. The access simply exists."""
    proc, calls = _run_grant(tmp_path, "--apply")
    assert proc.returncode == 2
    assert "--principal" in proc.stderr
    assert calls == []


def test_the_script_names_no_resource_of_its_own(tmp_path):
    """Every scope is derived from the environment at run time.

    That is what lets the dry run above be driven by a synthetic estate at all, and it is
    the same property that keeps tenant names out of a deliverable. A hardcoded fallback
    would be invisible until the day the derivation broke and the fallback quietly
    granted a role somewhere else.
    """
    proc, _ = _run_grant(tmp_path, "--principal", PRINCIPAL)
    scopes = [ln.split("scope", 1)[1].strip() for ln in proc.stdout.splitlines() if "scope /" in ln]
    assert len(scopes) == 3, proc.stdout
    for scope in scopes:
        assert scope.startswith("/subscriptions/" + SYNTHETIC_ESTATE["AZURE_SUBSCRIPTION_ID"]), scope
        assert "example-" in scope, f"scope ignored the environment it was given: {scope}"


def test_nothing_is_granted_on_search_because_nothing_queries_search(tmp_path):
    """A deliberate omission, pinned so that restoring it has to be a decision.

    The solution reserves index names and the deployment passes ``SEARCH_ENDPOINT`` into
    the container, so the grant looks obviously required — and the first version of this
    script made it. Nothing queries Search: the catalogue is in-process and
    ``search_enabled`` is computed, reported in the config snapshot, and read by nothing.

    That is how least privilege erodes. Not by anyone deciding to widen access, but by
    matching a config value to the role whose name it resembles. This test fails the day
    someone adds the grant back, which is the right moment to also point at the tool that
    needs it.
    """
    assert not settings_reads_search(), (
        "something now reads the Search endpoint — add the grant back, "
        "and replace this test with one asserting it is made"
    )
    proc, calls = _run_grant(tmp_path, "--principal", PRINCIPAL, "--apply")
    assert not any("Search" in c for c in calls), calls
    assert "no grant" in proc.stdout, "the omission is silent; an operator will read it as a bug"


# ---------------------------------------------------------------------------------
# scripts/provision_cosmos.sh
#
# The database and containers must exist before the first request: ``CosmosBackend``
# calls ``get_container_client`` and creates nothing.
# ---------------------------------------------------------------------------------

PROVISION_SCRIPT = SOLUTION_ROOT / "scripts" / "provision_cosmos.sh"


def _run_provision(tmp_path, *args, **overrides):
    """Same stub-``az`` mechanism as the grant script, plus a working ``PYTHON``.

    The script reads the container list out of the package, so it needs an interpreter
    that can import it — which is the one running these tests.
    """
    import os
    import shutil
    import subprocess
    import sys

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)  # a test may run the script more than once
    log = tmp_path / "az-calls.log"
    log.unlink(missing_ok=True)
    (bin_dir / "az").write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{log.as_posix()}"\nexit 0\n',
        encoding="utf-8",
    )
    (bin_dir / "az").chmod(0o755)

    env = {
        **os.environ,
        "AZURE_RESOURCE_GROUP": "rg-example",
        "COSMOS_ACCOUNT": "example-cosmos",
        "PYTHON": sys.executable,
        **overrides,
    }
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env.pop("COSMOS_DATABASE", None)
    if "COSMOS_RESOURCE_GROUP" not in overrides:
        env.pop("COSMOS_RESOURCE_GROUP", None)

    proc = subprocess.run(
        [shutil.which("bash"), str(PROVISION_SCRIPT), *args],
        capture_output=True, text=True, env=env, cwd=str(SOLUTION_ROOT),
    )
    # Read as bytes and split on newline only. ``splitlines`` also breaks on a lone
    # carriage return, which would silently repair the exact corruption these tests
    # exist to detect — a stray CR would look like two clean arguments lists rather
    # than one with a control character in it.
    raw = log.read_bytes().decode("utf-8") if log.exists() else ""
    calls = [ln for ln in raw.split("\n") if ln]
    return proc, calls


def _declared_containers() -> dict[str, str]:
    """``CONTAINERS`` as the package defines it, imported the way the script reads it."""
    import importlib
    return dict(importlib.import_module(f"{PACKAGE}.store").CONTAINERS)


def test_a_cosmos_account_in_its_own_group_is_provisioned_there(tmp_path):
    """``COSMOS_RESOURCE_GROUP`` outranks ``AZURE_RESOURCE_GROUP`` for the one account."""
    _, calls = _run_provision(tmp_path, "--apply", COSMOS_RESOURCE_GROUP="rg-example-data")
    assert calls, "no az calls to inspect"
    assert all("--resource-group rg-example-data " in c for c in calls), calls


def test_store_points_at_a_provisioning_script_that_exists():
    """``store.py`` says this script reads its container map. It said so first."""
    store = (SOLUTION_ROOT / "src" / PACKAGE / "store.py").read_text(encoding="utf-8")
    assert "scripts/provision_cosmos.sh" in store
    assert PROVISION_SCRIPT.exists(), "store.py names a script that does not exist"


def test_it_creates_exactly_the_containers_the_code_expects(tmp_path):
    """The agreement ``store.py`` claims, checked rather than asserted in a comment.

    A container list restated in a shell script drifts the first time one is added, and
    the failure arrives at run time as a not-found naming a container the code was
    certain existed. Reading the map is what makes that impossible; this is the test that
    the reading still works, which a refactor of ``store.py`` can quietly break.
    """
    _, calls = _run_provision(tmp_path, "--apply")
    created = {
        c.split("--name ", 1)[1].split(" ", 1)[0]
        for c in calls if c.startswith("cosmosdb sql container create")
    }
    assert created == set(_declared_containers()), f"script {created} vs code {set(_declared_containers())}"


def test_every_container_is_partitioned_the_way_the_code_reads_it(tmp_path):
    """A point-read passes the partition key; a wrong path turns it into a cross-partition
    query that returns nothing and costs more to return it."""
    _, calls = _run_provision(tmp_path, "--apply")
    declared = _declared_containers()
    for call in calls:
        if not call.startswith("cosmosdb sql container create"):
            continue
        name = call.split("--name ", 1)[1].split(" ", 1)[0]
        pk = call.split("--partition-key-path ", 1)[1].split(" ", 1)[0]
        assert pk == declared[name], f"{name}: script {pk}, code {declared[name]}"


def test_no_argument_carries_a_stray_control_character(tmp_path):
    """The bug that made this whole section worth writing.

    The container map is read by shelling out to Python, and a Windows Python writes
    CRLF. ``$( )`` strips the final newline and leaves the rest, so every partition key
    arrived as ``/userId<CR>``. Cosmos would have accepted it and created containers
    partitioned on a path no point-read can match: no error, every read empty, each one
    charged as a cross-partition scan.

    It was invisible on a terminal. The carriage return returned the cursor to column
    zero and the remainder of the line overwrote the beginning of it by coincidentally
    the same width, so the output read as correct. Only parsing the arguments found it.
    """
    _, calls = _run_provision(tmp_path, "--apply")
    assert calls, "no az calls to inspect"
    for call in calls:
        bad = {c for c in call if c in "\r\n\t\x00" or ord(c) < 32}
        assert not bad, f"control character {bad!r} in: {call!r}"


def test_per_item_ttl_is_enabled_where_the_code_writes_a_ttl_field(tmp_path):
    """Without ``--ttl -1`` the ``ttl`` field this code writes is silently ignored.

    Consent tokens are single-use *and* time-bounded; the bound is a Cosmos-native
    expiry, with the explicit check in ``policy.py`` as the backstop rather than the
    mechanism. On a container with TTL disabled nothing errors — the documents simply
    never expire, and a system that looks like it enforces a ten-minute window does not.
    """
    _, calls = _run_provision(tmp_path, "--apply")
    ttl_state = {}
    for call in calls:
        if not call.startswith("cosmosdb sql container create"):
            continue
        name = call.split("--name ", 1)[1].split(" ", 1)[0]
        ttl_state[name] = "--ttl -1" in call

    for name in ("confirmations", "sessions"):
        assert ttl_state.get(name) is True, f"{name} would ignore the ttl field the code writes"


def test_annotations_cannot_be_expired_by_an_accidental_ttl_field(tmp_path):
    """The one record type here that re-running something cannot reproduce.

    Everything else in this database is derived: carts and itineraries are rebuilt by
    using the product, sessions are a cache, evaluation results come from re-running the
    harness. A human judgement on a turn is a person's time, and it is the raw material
    for an evaluation dataset six months from now. Leaving TTL disabled means a stray
    ``ttl`` field is inert rather than destructive.
    """
    _, calls = _run_provision(tmp_path, "--apply")
    annotations = [c for c in calls if "--name annotations " in c or c.endswith("--name annotations")]
    assert len(annotations) == 1, calls
    assert "--ttl" not in annotations[0], annotations[0]


def test_provisioning_is_a_dry_run_by_default(tmp_path):
    proc, calls = _run_provision(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert calls == [], f"dry run invoked az: {calls}"
    assert "Nothing was created" in proc.stdout


def test_throughput_is_omitted_unless_asked_for(tmp_path):
    """A serverless account rejects ``--throughput`` and a provisioned one may require it.

    The account mode is not knowable from the endpoint, so neither is guessed. Sending it
    unconditionally fails on exactly the account shape that is most common for a shared
    development estate.
    """
    _, default = _run_provision(tmp_path, "--apply")
    assert not any("--throughput" in c for c in default), default

    _, asked = _run_provision(tmp_path, "--apply", "--throughput", "400")
    database = [c for c in asked if c.startswith("cosmosdb sql database create")]
    assert database and "--throughput 400" in database[0], asked


def settings_reads_search() -> bool:
    """True if any module outside config/tests consumes the Search endpoint or indexes.

    Deliberately a source scan rather than a call into the package. The question is
    whether a *code path* exists, and importing the package and inspecting a settings
    object answers a different question — the attribute is there either way.
    """
    src = SOLUTION_ROOT / "src" / PACKAGE
    for path in src.rglob("*.py"):
        if path.name == "config.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"\.search_(endpoint|enabled|\w*index)\b", text):
            return True
    return False


def test_the_role_name_default_matches_what_is_deployed():
    """``cloud_RoleName`` must not depend on where the process happens to run.

    ``OTEL_SERVICE_NAME`` is set in two places — as a default in ``config.py`` for a
    laptop run, and on the container app by ``infra/main.bicep`` for a deployed one.
    They drifted: the default said ``{solution}-concierge-agent`` while the template
    shipped ``{solution}-concierge-api``. Nothing failed, because both are real strings
    and each file is individually consistent.

    What it cost is the isolation story itself. ``00-telemetry-isolation.kql`` states
    plainly that "if one solution's name shows up under two role names ... isolation is
    broken and the KPI numbers downstream are mixing workloads" — and two role names for
    one solution is precisely what the drift produced. A query written against either
    value silently omits every turn that ran under the other, and an omission reads as
    low traffic rather than as a broken filter.

    So the two are pinned to each other here rather than to a literal. A future rename is
    then a one-line change that this test forces to happen in both places at once.
    """
    bicep = (SOLUTION_ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
    deployed = re.search(r"'OTEL_SERVICE_NAME'\s+value:\s*'([^']+)'", bicep)
    assert deployed, "main.bicep no longer sets OTEL_SERVICE_NAME as a literal"

    config = (SOLUTION_ROOT / "src").rglob("config.py")
    source = next(config).read_text(encoding="utf-8")
    default = re.search(r'"OTEL_SERVICE_NAME":\s*"([^"]+)"', source)
    assert default, "config.py no longer carries an OTEL_SERVICE_NAME default"

    assert default.group(1) == deployed.group(1), (
        f"config.py defaults the role name to {default.group(1)!r} but the container app "
        f"is deployed with {deployed.group(1)!r}, so this solution reports two different "
        "cloud_RoleName values depending on where it runs"
    )
