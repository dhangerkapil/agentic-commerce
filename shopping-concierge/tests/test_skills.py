"""The Foundry half of the tool surface, checked against the files that define it.

Four skills and a toolbox live in the shared Foundry project rather than in this
container image. That buys the thing an image cannot offer — a behavioural rule can be
rewritten and promoted without a rebuild — and costs the thing an image gives away
free: there is no import that fails when a name drifts. ``config.SKILLS`` says the
skills are called one thing, ``skills/`` says another, ``toolbox.yaml`` attaches a
third, and all three are strings no compiler reads.

So they are read here, off disk, and compared.

Three failures are worth naming, because every one of them is quiet in production:

* **A skill declared and never published.** ``build_skills_provider`` advertises the
  names in ``config.SKILLS``; the model asks for a body with ``load_skill``; the
  toolbox has nothing under that name because it was never attached. The turn carries
  on without the rule, and the only trace is an answer that ignores a policy.
* **A skill published and never declared.** The reverse, and worse: the file exists,
  someone maintains it, and no agent ever loads it.
* **A name that lands in a neighbour's namespace.** This project is shared, and this
  solution is the one with the near-miss: another workload owns a toolbox called
  ``shopping-tools`` and skills called ``shopping-injection-defense`` and
  ``shopping-consent-gate``. Ours are three characters away from all three.
  :func:`test_every_published_name_stays_inside_this_solutions_namespace` is that
  isolation boundary, written down.

What is deliberately *not* checked here: whether any of these objects exist in the
project. That needs an Entra token and a network, which a unit test has neither of and
must not acquire — ``scripts/_probe_platform_surface.py`` is the live check.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import yaml

from shopping_concierge import agent, config

SOLUTION_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = SOLUTION_ROOT / "skills"
TOOLBOX_YAML = SOLUTION_ROOT / "toolbox.yaml"

#: Every object this solution creates in the shared project begins with this.
NAMESPACE = f"ac-{config.SOLUTION}-"

#: ``azd ai skill create`` requires YAML front matter fenced by ``---`` at byte zero.
#: A file missing it is rejected at upload, so this is a real format, not a convention.
FRONT_MATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)

#: A body shorter than this is not a skill, it is a sentence that belonged in the
#: system prompt. Progressive disclosure costs a round trip and a tool call; what comes
#: back has to be worth them. The shortest of the four is ~3.2k.
MIN_BODY = 1000


def _skill_file(name: str) -> Path:
    return SKILLS_DIR / name / "SKILL.md"


def _front_matter(name: str) -> dict:
    path = _skill_file(name)
    assert path.is_file(), (
        f"{name} is in config.SKILLS but {path.relative_to(SOLUTION_ROOT)} does not exist"
    )
    match = FRONT_MATTER.match(path.read_text(encoding="utf-8"))
    assert match, (
        f"{name}/SKILL.md has no `---` front matter — `azd ai skill create` rejects it"
    )
    data = yaml.safe_load(match.group(1))
    assert isinstance(data, dict), f"{name}: front matter is not a mapping"
    return data


def _body(name: str) -> str:
    text = _skill_file(name).read_text(encoding="utf-8")
    match = FRONT_MATTER.match(text)
    return text[match.end():] if match else text


def _toolbox() -> dict:
    assert TOOLBOX_YAML.is_file(), "toolbox.yaml is missing — the toolbox has no source"
    doc = yaml.safe_load(TOOLBOX_YAML.read_text(encoding="utf-8"))
    assert isinstance(doc, dict), "toolbox.yaml is not a mapping"
    return doc


def _attached_skill_names() -> list[str]:
    entries = _toolbox().get("skills") or []
    return [e["name"] if isinstance(e, dict) else str(e) for e in entries]


# --------------------------------------------------------------------------------
# The files
# --------------------------------------------------------------------------------


def test_every_declared_skill_has_a_body_on_disk():
    """A name in ``SKILLS`` with no file is a rule the agent advertises and cannot load."""
    for name in config.SKILLS:
        body = _body(name)
        assert len(body) >= MIN_BODY, (
            f"{name}/SKILL.md is {len(body)} characters — too short to be worth the "
            f"round trip that loading it costs"
        )


def test_every_skill_names_the_directory_it_lives_in():
    """Front matter ``name`` is what the project registers; the directory is what we edit.

    They are two separate strings and the upload takes the first one. Letting them
    diverge means editing ``skills/ac-shopping-budget-discipline/SKILL.md`` and
    promoting a skill by some other name, with both operations reporting success.
    """
    for name in config.SKILLS:
        assert _front_matter(name).get("name") == name, (
            f"{name}/SKILL.md declares name={_front_matter(name).get('name')!r} — "
            f"`azd ai skill create` would register it under that, not under {name!r}"
        )


def test_every_skill_describes_itself_well_enough_to_be_picked():
    """The description is the *whole* of what the model sees until it loads the body.

    Progressive disclosure means the choice to spend a tool call on a skill is made
    from this string alone. Two skills sharing one, or one that says "shopping rules",
    does not fail anything — it just means the right skill is never chosen.
    """
    seen: dict[str, str] = {}
    for name in config.SKILLS:
        description = str(_front_matter(name).get("description") or "").strip()
        assert 60 <= len(description) <= 1024, (
            f"{name}: description is {len(description)} characters; it is the only "
            f"thing the model reads when deciding whether to load this skill"
        )
        assert description not in seen, (
            f"{name} and {seen[description]} describe themselves identically — the "
            f"model has nothing to choose between them on"
        )
        seen[description] = name


def test_no_skill_on_disk_is_missing_from_the_declared_tuple():
    """The reverse direction, which is the one that rots silently.

    A skill nobody declared is a file somebody keeps updating, in a directory that
    ships, which no agent ever loads and no other test in this suite reads.
    """
    on_disk = {p.name for p in SKILLS_DIR.iterdir() if (p / "SKILL.md").is_file()}
    assert on_disk == set(config.SKILLS), (
        f"skills/ and config.SKILLS disagree — only on disk: "
        f"{sorted(on_disk - set(config.SKILLS))}; only declared: "
        f"{sorted(set(config.SKILLS) - on_disk)}"
    )


# --------------------------------------------------------------------------------
# The toolbox manifest
# --------------------------------------------------------------------------------


def test_the_toolbox_attaches_exactly_the_declared_skills_in_order():
    """``toolbox.yaml`` is the third place these four names are written down."""
    assert _attached_skill_names() == list(config.SKILLS), (
        "toolbox.yaml's `skills:` list and config.SKILLS have drifted apart; the "
        "toolbox is what the project actually serves"
    )


def test_no_skill_is_attached_at_a_pinned_version():
    """Attaching by reference is the reason the skills live in the project at all.

    Pin a version here and promoting a rewritten rule stops reaching the agent: it
    would need a new toolbox version and a publish, which is the rebuild-and-redeploy
    cycle the skills were moved out of the image to escape.
    """
    for entry in _toolbox().get("skills") or []:
        assert isinstance(entry, dict) and set(entry) == {"name"}, (
            f"toolbox.yaml pins {entry!r} — attach by name only, so the toolbox "
            f"follows each skill's default version"
        )


def test_the_toolbox_declares_no_rai_policy():
    """The failure that passes every check the CLI offers.

    Version 1 carried ``policies.rai_config.rai_policy_name: Microsoft.Default``,
    copied from the CLI's own ``--help``. It was accepted at create time. ``show`` and
    ``versions`` both reported a healthy toolbox with one connection and four skills.
    Every ``tools/list`` against the endpoint returned HTTP 400 — the policy name has
    to be a fully qualified ARM resource id — so an agent attaching it received no
    tools at all, and nothing short of a live MCP connect said so.

    Omitting the block inherits the account's configured policy, which is the one we
    want. Naming it would mean writing a subscription id, a resource group and an
    account name into a file that ships, to pin a value that is already the default.

    The explanation may stay in the file. The setting may not, so the check is that
    every line mentioning it is a comment.
    """
    assert "policies" not in _toolbox(), (
        "toolbox.yaml declares `policies:` — see this test's docstring; a malformed "
        "rai_policy_name produces a toolbox that creates cleanly and serves nothing"
    )
    for number, line in enumerate(TOOLBOX_YAML.read_text(encoding="utf-8").splitlines(), 1):
        if "rai_policy_name" in line:
            assert line.lstrip().startswith("#"), (
                f"toolbox.yaml:{number} sets rai_policy_name outside a comment"
            )


def test_the_manifest_names_the_toolbox_the_code_goes_looking_for():
    """One name, three places: the manifest, the owned defaults, the live settings."""
    assert _toolbox().get("name") == config._OWNED_DEFAULTS["TOOLBOX_NAME"]
    assert config.settings().toolbox_name == _toolbox()["name"]


def test_the_only_connection_is_the_read_only_one():
    """What is in the toolbox is a governance statement, not a packaging detail.

    Read-only web context can be re-pointed by publishing a new toolbox version and
    that is fine — the worst case is worse answers. The checkout gate cannot, which is
    why ``request_checkout`` and ``confirm_checkout`` are Python in this image and a
    connection that could write appearing here would be the moment that stopped being
    true.
    """
    names = [c["name"] if isinstance(c, dict) else str(c) for c in _toolbox().get("connections") or []]
    assert names == ["WebIQ"], (
        f"toolbox.yaml attaches {names} — anything beyond the read-only web "
        f"connection needs the same argument the transactional tools lost"
    )


def test_every_published_name_stays_inside_this_solutions_namespace():
    """The whole isolation boundary in the shared project, as one assertion.

    The neighbouring workload owns ``shopping-tools`` — at version 9, actively
    maintained — plus ``shopping-injection-defense`` and ``shopping-consent-gate``.
    There is no tenancy separating them from ours. Only the prefix.
    """
    cfg = config.settings()
    published = [
        *config.SKILLS,
        _toolbox()["name"],
        cfg.toolbox_name,
        cfg.memory_store_name,
    ]
    offenders = [n for n in published if not n.startswith(NAMESPACE)]
    assert not offenders, (
        f"{offenders} are outside the {NAMESPACE!r} namespace — in a shared project "
        f"that is how you edit, or overwrite, somebody else's object"
    )


# --------------------------------------------------------------------------------
# What the agent asks the toolbox for
# --------------------------------------------------------------------------------


def test_the_allowed_tools_all_come_from_the_declared_connection():
    """A name the published version does not offer is dropped without a word.

    The framework filters ``allowed_tools`` against what the toolbox actually serves
    and says nothing about the misses, which is why ``build_toolbox`` checks the
    result. Keeping the prefix honest here catches the typo before it gets that far.
    """
    connection = (_toolbox()["connections"][0])["name"]
    # Not a formality. An empty allow-list does not mean "no tools" to the framework,
    # it means "no filter" — all ten the connection publishes, `browse` among them.
    assert agent.TOOLBOX_ALLOWED_TOOLS, "an empty allow-list attaches everything"
    for name in agent.TOOLBOX_ALLOWED_TOOLS:
        assert name.startswith(f"{connection}___"), (
            f"{name!r} is not published by the {connection!r} connection, and the "
            f"toolbox attaches no other"
        )


def test_the_browsing_tool_is_not_asked_for():
    """Excluded deliberately, and the deliberateness is the part worth pinning.

    ``browse`` fetches a URL the model chose and returns text somebody else wrote,
    straight into the context window. ``ac-shopping-injection-defense`` already has
    enough to do with product reviews without a second, wider carrier beside them.
    """
    assert "WebIQ___browse" not in agent.TOOLBOX_ALLOWED_TOOLS


def test_the_skill_tools_are_the_ones_the_framework_actually_registers():
    """``SKILL_TOOLS`` is a hand-written copy of three names the framework owns.

    It is hand-written for a reason — the provider registers them lazily, so probing
    it would make a guardrail depend on construction order — and that leaves it to
    drift when the framework is upgraded. The approval switches are the same three
    names in the same package, so they are the check.

    Drift is not cosmetic: the names are how ``record_tool_selection`` tells a skill
    load apart from a hallucinated function. Stale, they turn every ``load_skill``
    into an ``unknown_tool_selected`` guardrail event.
    """
    from agent_framework.foundry import FoundryToolbox

    switches = {
        p[len("disable_"):-len("_approval")]
        for p in inspect.signature(FoundryToolbox.as_skills_provider).parameters
        if p.startswith("disable_") and p.endswith("_approval")
    }
    assert switches == set(agent.SKILL_TOOLS), (
        f"agent.SKILL_TOOLS is {sorted(agent.SKILL_TOOLS)} but the installed framework "
        f"gates {sorted(switches)}"
    )


def test_only_the_two_reads_have_their_approval_waived():
    """Two of three approvals off, one on, and the one left on is the point.

    ``load_skill`` and ``read_skill_resource`` put text in front of the model and
    change nothing; a human approving each would make the feature unusable. Our eight
    skills ship no scripts at all, so a ``run_skill_script`` request cannot have come
    from anything we published — it means the toolbox is serving something we did not
    put there, and the only two explanations are a mistake and an attack. Both are
    better stopped than executed.
    """
    tree = ast.parse(inspect.getsource(agent.build_skills_provider))
    call = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("as_skills_provider")
    )
    waived = {
        kw.arg for kw in call.keywords
        if kw.arg and kw.arg.endswith("_approval")
        and isinstance(kw.value, ast.Constant) and kw.value.value is True
    }
    assert waived == {
        "disable_load_skill_approval",
        "disable_read_skill_resource_approval",
    }, f"approvals waived: {sorted(waived)}"


def test_the_skills_provider_is_labelled_as_this_solutions():
    """``source_id`` is what the trace attributes the skill context to.

    Both solutions attach a provider to the same Application Insights resource. One
    shared label and a reviewer asking "which agent loaded a rule before that
    checkout" gets an answer covering two applications.
    """
    tree = ast.parse(inspect.getsource(agent.build_skills_provider))
    call = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("as_skills_provider")
    )
    source_id = next(k.value.value for k in call.keywords if k.arg == "source_id")
    assert source_id == f"ac_{config.SOLUTION}_skills", source_id


# --------------------------------------------------------------------------------
# Whether any of it is switched on
# --------------------------------------------------------------------------------


def _online(monkeypatch, **env: str):
    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    config.reset_settings()
    return config.settings()


def test_the_toolbox_url_is_derived_rather_than_configured(monkeypatch):
    """The failure this prevents is the one that produces no error at all.

    A hand-typed endpoint aimed at the wrong project authenticates perfectly well and
    returns another workload's tools — and in this project there is a live toolbox
    three characters from ours for it to land on. Derived from the project endpoint
    and the toolbox name, it cannot point somewhere the rest of the configuration
    does not.
    """
    cfg = _online(monkeypatch, TOOLBOX_ENDPOINT="")
    assert cfg.toolbox_url == (
        f"https://example.invalid/api/projects/p/toolboxes/{cfg.toolbox_name}"
        f"/mcp?api-version=v1"
    )
    # No `/versions/<n>/` in it: the consumer endpoint follows whichever version is
    # published as default, which is what makes `azd ai toolbox publish` reach a
    # running agent.
    assert "/versions/" not in cfg.toolbox_url


def test_a_configured_endpoint_wins_because_that_is_how_a_new_version_is_tested(monkeypatch):
    pinned = "https://example.invalid/api/projects/p/toolboxes/t/versions/7/mcp?api-version=v1"
    assert _online(monkeypatch, TOOLBOX_ENDPOINT=pinned).toolbox_url == pinned


def test_no_project_endpoint_means_no_toolbox_to_attach(monkeypatch):
    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "")
    monkeypatch.setenv("AZURE_AI_PROJECT_ENDPOINT", "")
    monkeypatch.setenv("TOOLBOX_ENDPOINT", "")
    config.reset_settings()
    assert config.settings().toolbox_url == ""
    assert config.settings().toolbox_active is False


def test_neither_platform_object_is_attached_offline_however_loudly_it_is_enabled(monkeypatch):
    """The evaluation harness, CI and a laptop with no Azure are three of the four
    places this code runs, and all three set ``AC_OFFLINE``. Honouring the enable flag
    there would mean every offline run spending its first seconds failing to reach a
    network it has no route to.
    """
    monkeypatch.setenv("AC_OFFLINE", "1")
    monkeypatch.setenv("AC_TOOLBOX_ENABLED", "true")
    monkeypatch.setenv("AC_MEMORY_ENABLED", "true")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p")
    config.reset_settings()
    cfg = config.settings()
    assert cfg.toolbox_enabled and cfg.memory_enabled
    assert cfg.toolbox_active is False
    assert cfg.memory_active is False


def test_the_toolbox_and_the_memory_store_switch_independently(monkeypatch):
    """Separate flags because they fail separately: memory needs the embedding
    deployment and a second role assignment that the toolbox does not.
    """
    cfg = _online(monkeypatch, AC_TOOLBOX_ENABLED="true", AC_MEMORY_ENABLED="false")
    assert (cfg.toolbox_active, cfg.memory_active) == (True, False)

    cfg = _online(monkeypatch, AC_TOOLBOX_ENABLED="false", AC_MEMORY_ENABLED="true")
    assert (cfg.toolbox_active, cfg.memory_active) == (False, True)


def test_the_health_endpoint_reports_the_decision_not_the_bare_flag(monkeypatch):
    """``/api/health`` is an attestation, so the narrower of the two values wins here.

    An offline process with ``AC_TOOLBOX_ENABLED=true`` will not attempt a toolbox, and
    that is what ``redacted()`` has to say — the raw flag would say the opposite.

    It is a decision, not an outcome, and the endpoint no longer implies otherwise. A
    process that *does* attempt one can still fail to authenticate or connect and match
    nothing; what the attempt observed is published separately as ``composition``, from
    ``agent.composition()``. Two values, because they answer two questions, and folding
    them was what let a broken toolbox look identical to a working one.
    """
    monkeypatch.setenv("AC_TOOLBOX_ENABLED", "true")
    monkeypatch.setenv("AC_MEMORY_ENABLED", "true")
    config.reset_settings()
    claims = config.settings().redacted()

    assert claims["toolbox_active"] is False
    assert claims["memory_active"] is False
    assert claims["toolbox_name"] == config._OWNED_DEFAULTS["TOOLBOX_NAME"]
    assert claims["memory_store_name"] == config._OWNED_DEFAULTS["AC_MEMORY_STORE_NAME"]
    assert claims["skills"] == list(config.SKILLS)
    # The flags themselves stay out. "Someone asked for a toolbox" is not a capability.
    assert "toolbox_enabled" not in claims and "memory_enabled" not in claims
