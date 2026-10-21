"""Every name, endpoint and tunable this solution has, resolved in one place.

Two rules hold this module together, and both exist because this solution shares a
Foundry project, a Cosmos account, a Search service and an Application Insights
component with other workloads (see ../../../SHARED_AZURE_RESOURCES.md, at the
project root):

1. **No literal from another workload appears anywhere in this package.** Every
   default below is in this solution's own ``ac-shopping`` / ``shopping-concierge-agent``
   namespace. ``tests/test_no_contamination.py`` greps the whole tree for the names
   that belong to other applications — including the sibling Travel solution — and
   fails if one appears.

2. **Defaults are real, not placeholders.** A missing environment variable must not
   turn into ``None`` that surfaces as a 404 twenty minutes later. Config that cannot
   be defaulted safely -- the Cosmos endpoint, the project endpoint -- is reported by
   :func:`missing` and the process refuses to serve rather than starting degraded.

``.env`` is read at import, before any module constant elsewhere is evaluated. That
ordering is the whole reason this file is imported for its side effect: a constant
written as ``X = os.environ.get(...)`` at module scope in some other file runs at
*import* time, which is earlier than any ``load_dotenv()`` call in ``main()``. Doing
it here, once, means no other module has to care.
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------------
# .env loading
# --------------------------------------------------------------------------------

PACKAGE_ROOT = Path(__file__).resolve().parent
SOLUTION_ROOT = PACKAGE_ROOT.parent.parent          # shopping-concierge/
PROJECT_ROOT = SOLUTION_ROOT.parent                  # azure-agentic-commerce/


def _load_env_file(path: Path) -> int:
    """Minimal ``.env`` reader. Returns how many names it set.

    ``setdefault``, not assignment: a variable already present in the process
    environment was put there by the hosting runtime, by ``azd``, or by the shell,
    and all three outrank a file on disk. In the hosted container there is no
    ``.env`` at all and this is a no-op, which is the intended shape -- the same
    code path serves a laptop and a Foundry-hosted container with no branch.
    """
    if not path.is_file():
        return 0
    count = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            count += 1
    return count


def load_env() -> None:
    """Load this solution's ``.env``, then the project root's, in that order.

    The solution's own file wins on every key it defines. The project-root file is
    read second and only fills gaps -- it is where the shared *infrastructure*
    addresses live (subscription, resource group, Foundry endpoint, Cosmos endpoint,
    Search endpoint), which are genuinely the same resources for both solutions and
    would be wrong to duplicate.

    **Nothing above** :data:`PROJECT_ROOT` **is read.** This used to walk one level
    further up, into the workspace that happened to contain this project while it was
    being developed, and that made the layout of one machine a runtime dependency:
    clone the repository on its own and the addresses were simply gone, with the
    failure arriving later as a 404 rather than at startup. A checkout has no "above",
    so there is nothing up there to read and no reason to look. ``.env.example`` at
    the project root documents the ten keys this file is expected to supply, and
    ``test_config.py`` puts a sentinel file one level up to prove it is never opened.

    What is emphatically NOT inherited from it: agent names, database names, index
    names, telemetry identifiers. Every one of those is defaulted below in this
    solution's own namespace, so a key that happens to exist in the root file --
    ``COSMOS_DATABASE`` is the dangerous one -- cannot reach this process. The
    ``_OWNED_DEFAULTS`` sweep below is what enforces that, and it runs before the
    root file is read.

    The sibling Travel solution's ``.env`` is never read. The two solutions share
    infrastructure and nothing else; a shared process environment that let one pick
    up the other's database name would silently merge two funnels into one.
    """
    _load_env_file(SOLUTION_ROOT / ".env")

    # Names this solution owns outright. If one of these is still unset after
    # reading our own .env, it must fall through to the hardcoded default below --
    # NOT to whatever the repository root happens to call its database. Claiming
    # them with our own values first makes the root file's copy unreachable.
    for key, value in _OWNED_DEFAULTS.items():
        os.environ.setdefault(key, value)

    # Not a namespace claim like the block above — a behaviour default, set here
    # because here is early enough. The Azure AI Projects instrumentor reads this flag
    # when it is first imported, which happens before ``telemetry.configure()`` runs,
    # so setting it there logs "GenAI tracing is not enabled" and then configures
    # tracing that has no model spans in it.
    #
    # Without it there are no ``gen_ai.*`` spans: model calls, prompts and token
    # counts never reach the trace, the Foundry portal's trace view shows tool calls
    # with a gap where the reasoning was, and a trace-based evaluation filtered on
    # agent name and version matches zero rows — and reports success, because zero
    # failures out of zero rows is a pass. ``setdefault`` keeps it switchable for
    # anyone who needs to turn an experimental feature off.
    os.environ.setdefault("AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING", "true")

    # Last, and inside the project. See the docstring: one level up is somebody's
    # workspace, not part of this repository, and reading it made a laptop's directory
    # layout into a deployment prerequisite.
    _load_env_file(PROJECT_ROOT / ".env")


SOLUTION = "shopping"
SOLUTION_TITLE = "Shopping Concierge"

# The defaults that make the root repository's .env — and the sibling solution's —
# unable to contaminate this process. Each is this solution's own name; none appears
# in any other workload. The table these come from is SHARED_AZURE_RESOURCES.md §4.
_OWNED_DEFAULTS: dict[str, str] = {
    "COSMOS_DATABASE": "ac-shopping",
    # Two keys, one name, on purpose. ``AC_AGENT_NAME`` is the one to set: Foundry
    # reserves the ``FOUNDRY_`` and ``AGENT_`` prefixes for variables it injects into
    # hosted containers itself, and the hosted-agent reference is explicit that a
    # project must not define them in ``azure.yaml``'s ``env`` block. Our own agent
    # name was sitting in that namespace, which made it the one setting a hosted
    # deployment could not express. ``FOUNDRY_AGENT_NAME`` still resolves, so every
    # existing ``.env`` keeps working; it is kept here rather than deleted so that
    # :meth:`Settings.foreign_names` still reports a contaminated copy of it.
    "AC_AGENT_NAME": "shopping-concierge-agent",
    "FOUNDRY_AGENT_NAME": "shopping-concierge-agent",
    # Must equal the value ``infra/main.bicep`` sets on the container app. It used to be
    # ``shopping-concierge-agent``, which meant the same solution reported one role name
    # on a laptop and another once deployed — the exact condition
    # ``00-telemetry-isolation.kql`` defines as broken isolation ("if one solution's name
    # shows up under two role names"). ``-api`` is also the truer name: this process is
    # the API in front of the agent, and ``AC_AGENT_NAME`` already owns ``-agent``.
    # ``test_the_role_name_default_matches_what_is_deployed`` keeps the two in step.
    "OTEL_SERVICE_NAME": "shopping-concierge-api",
    "TOOLBOX_NAME": "ac-shopping-tools",
    "AC_MEMORY_STORE_NAME": "ac-shopping-memory",
    "SEARCH_CATALOG_INDEX": "ac-shopping-catalog-idx",
    "SEARCH_REVIEWS_INDEX": "ac-shopping-reviews-idx",
    "EVAL_DATASET_NAME": "ac-shopping-core",
    "EVAL_RUBRIC_NAME": "ac-shopping-quality",
    "DEMO_USER_ID": "demo-shopper",
}

#: The behavioural skills this solution publishes to the Foundry project, in the order
#: they are attached to the toolbox. Each is a ``SKILL.md`` under ``skills/<name>/``,
#: created with ``azd ai skill create`` and attached by reference — no version pinned,
#: so promoting a skill reaches the agent without a toolbox change or a redeploy.
#:
#: Listed here rather than discovered from the directory because this tuple is the
#: contract: ``tests/test_skills.py`` asserts that every name has a file, that every
#: file's YAML front matter agrees with its directory, and that nothing on disk is
#: missing from this list. A skill that exists in the project but in no test is a skill
#: whose behaviour nobody is checking.
#:
#: The ``ac-`` prefix is load-bearing rather than decorative. The shared Foundry project
#: also holds another workload's ``shopping-consent-gate``, ``shopping-return-policy``
#: and ``shopping-injection-defense``. Ours are distinguishable from those by the prefix
#: and by nothing else, so no code may select Foundry objects with ``startswith`` on the
#: bare solution name.
SKILLS: tuple[str, ...] = (
    "ac-shopping-tradeoff-explainer",
    "ac-shopping-budget-discipline",
    "ac-shopping-checkout-consent",
    "ac-shopping-injection-defense",
)

#: The two shapes every name this solution owns takes. Derived from :data:`SOLUTION`
#: rather than spelled out, so the sibling solution's copy of this file reads identically
#: and a rename cannot leave half the namespace behind.
_NAMESPACES = (f"ac-{SOLUTION}", f"{SOLUTION}-concierge")

#: ``DEMO_USER_ID`` is excluded on purpose: it names a person, not a resource. Two demo
#: workloads sharing ``demo-shopper`` costs nothing, because a user id partitions data
#: *within* a database and cannot reach across one.
_NAMESPACED_KEYS = tuple(k for k in _OWNED_DEFAULTS if k != "DEMO_USER_ID")

load_env()


#: How the caller's identity is established. Spelled here rather than in ``identity.py``
#: because that module reads this one, and one of these names is a default that has to
#: sit next to the field it defaults. ``identity`` re-exports them, and that is the import
#: every other module should use.
DEMO_AUTH = "demo"
PLATFORM_AUTH = "platform"
BEARER_AUTH = "bearer"
AUTH_MODES: tuple[str, ...] = (DEMO_AUTH, PLATFORM_AUTH, BEARER_AUTH)


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _tristate(name: str) -> bool | None:
    """``True``, ``False``, or ``None`` for "nobody said".

    Separate from :func:`_flag` because the absent case is not a default here, it is a
    third answer. A flag with a default cannot tell a deployment that chose ``0`` from one
    that predates the setting, and for a capability advertisement those must behave
    differently: the first is a deployment saying the capability is not there, the second
    is a deployment that knows nothing about the question and whose behaviour must not
    change underneath it.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, TypeError, ValueError):
        return default


def _decision_number(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
        if not math.isfinite(value):
            raise ValueError("not finite")
        return value
    except (TypeError, ValueError) as exc:
        logging.getLogger(__name__).error("Invalid numeric configuration for %s", name)
        raise ValueError(f"Invalid numeric configuration for {name}") from exc


def _decision_calls(name: str) -> int:
    value = _decision_number(name, 8)
    if not value.is_integer() or not 1 <= value <= 16:
        logging.getLogger(__name__).error("%s must be an integer from 1 through 16", name)
        raise ValueError(f"{name} must be an integer from 1 through 16")
    return int(value)


def _decision_enabled(name: str) -> bool:
    value = os.environ.get(name, "0").strip().lower()
    if value not in {"0", "1", "false", "true", "no", "yes", "off", "on"}:
        logging.getLogger(__name__).error("Invalid boolean configuration for %s", name)
        raise ValueError(f"Invalid boolean configuration for {name}")
    return value in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # --- identity of this solution ------------------------------------------------
    solution: str = SOLUTION
    solution_title: str = SOLUTION_TITLE
    #: ``AC_AGENT_NAME`` first because it is the only one of the two a hosted
    #: deployment can set -- see the note in ``_OWNED_DEFAULTS``. Neither lookup can
    #: raise: both keys are claimed with this solution's own name before any file is
    #: read, so the fallback exists for an explicitly-set legacy value, not for absence.
    agent_name: str = field(
        default_factory=lambda: os.environ.get("AC_AGENT_NAME")
        or os.environ["FOUNDRY_AGENT_NAME"]
    )
    agent_version: str = field(
        default_factory=lambda: os.environ.get("AC_AGENT_VERSION")
        or os.environ.get("FOUNDRY_AGENT_VERSION", "")
    )
    #: ``local`` on a laptop, ``hosted`` in the Foundry container. Becomes the prefix
    #: of ``application_Version``, so a smoke run never lands in production series.
    environment: str = field(
        default_factory=lambda: os.environ.get("AC_ENV", "local")
    )
    build_stamp: str = field(
        default_factory=lambda: os.environ.get("AC_BUILD", "dev")
    )
    #: Injected by Azure Container Apps on every revision -- ``<app>--<suffix>``.
    #:
    #: ``AC_BUILD`` is a container environment variable, and container environment
    #: variables are rendered at provision time. ``azd deploy`` pushes a new image
    #: without touching them, so two deployments of different code reported the same
    #: ``application_Version`` and no query could tell them apart. This is the part
    #: that changes when the running image does, and it is injected by the platform,
    #: so it cannot go stale the way a hand-set stamp can.
    revision: str = field(
        default_factory=lambda: os.environ.get("CONTAINER_APP_REVISION", "")
    )

    # --- Azure addresses (shared infrastructure, reused as-is) ---------------------
    subscription_id: str = field(
        default_factory=lambda: os.environ.get("AZURE_SUBSCRIPTION_ID", "")
    )
    resource_group: str = field(
        default_factory=lambda: os.environ.get("AZURE_RESOURCE_GROUP", "")
    )
    location: str = field(
        default_factory=lambda: os.environ.get("AZURE_LOCATION", "eastus2")
    )
    project_endpoint: str = field(
        default_factory=lambda: os.environ.get("FOUNDRY_PROJECT_ENDPOINT")
        or os.environ.get("AZURE_AI_PROJECT_ENDPOINT", "")
    )
    #: Account-level Azure OpenAI surface. The SDK appends ``/openai/...``; the
    #: *project* path is a different route and 404s for chat completions.
    openai_endpoint: str = field(
        default_factory=lambda: os.environ.get("AZURE_OPENAI_ENDPOINT", "")
    )
    openai_api_version: str = field(
        default_factory=lambda: os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21")
    )

    # --- models -------------------------------------------------------------------
    #: gpt-5.4 rather than a Claude deployment: both Claude deployments in this
    #: account sit at the regional TPM ceiling and are already load-bearing for
    #: another workload. See SHARED_AZURE_RESOURCES.md §2.
    model: str = field(
        default_factory=lambda: os.environ.get("AC_MODEL_DEPLOYMENT", "gpt-5.4")
    )
    planner_model: str = field(
        default_factory=lambda: os.environ.get("AC_PLANNER_DEPLOYMENT", "")
    )
    judge_model: str = field(
        default_factory=lambda: os.environ.get("AC_JUDGE_DEPLOYMENT", "gpt-4.1-mini")
    )
    challenger_model: str = field(
        default_factory=lambda: os.environ.get("AC_CHALLENGER_DEPLOYMENT", "gpt-5.4-mini")
    )
    embedding_model: str = field(
        default_factory=lambda: os.environ.get(
            "AC_EMBEDDING_DEPLOYMENT", "text-embedding-3-large"
        )
    )

    # --- Foundry platform objects -------------------------------------------------
    # Three things this solution owns *in the Foundry project* rather than in its own
    # container image: a versioned toolbox, the skills attached to it, and a memory
    # store. They exist because they are the half of the agent that should be
    # changeable without a redeploy — a skill can be rewritten and promoted, a tool can
    # be added or withdrawn, and the running agent picks it up.
    #
    # What deliberately stays in the image: pricing, cart writes, promotion codes, and
    # the ``request_checkout`` → ``confirm_checkout`` gate. A governance surface that
    # can be re-pointed by publishing a new version is the wrong place for the one
    # control that must not move.
    #
    # Every value here is read by code in this package. That is the standing rule after
    # F20/F21, where a ``TOOLBOX_NAME`` nothing consumed certified an architecture
    # diagram that drew a toolbox nobody had built.
    #: ``ac-shopping-tools``. Claimed in ``_OWNED_DEFAULTS`` so the sibling solution's
    #: toolbox — and the unrelated ``shopping-tools`` belonging to another workload in
    #: the same project — cannot be reached from this process.
    toolbox_name: str = field(default_factory=lambda: os.environ["TOOLBOX_NAME"])
    #: The consumer endpoint, which follows the toolbox's ``default_version``. Derived
    #: from the project endpoint rather than configured, because the two cannot
    #: disagree: a hand-set endpoint pointing at a different project is a failure that
    #: authenticates successfully and returns another workload's tools.
    #: ``TOOLBOX_ENDPOINT`` overrides it for the version-pinned developer endpoint
    #: (``.../versions/<n>/mcp``), which is how a toolbox change is tested before
    #: ``azd ai toolbox publish`` moves the default.
    toolbox_endpoint: str = field(
        default_factory=lambda: os.environ.get("TOOLBOX_ENDPOINT", "")
    )
    #: Off by default. The toolbox is reached over MCP with this process's Entra
    #: identity, so it cannot work offline, in CI, or in the evaluation harness — and a
    #: feature that fails closed in three of the four places it runs has to be opted
    #: into rather than out of.
    toolbox_enabled: bool = field(
        default_factory=lambda: _flag("AC_TOOLBOX_ENABLED", False)
    )
    #: ``ac-shopping-memory``. Working memory the platform maintains: a conversation
    #: summary and an observed shopper profile, retrieved before each model call and
    #: updated after each turn. Distinct from ``remember_preference``, which writes a
    #: *declared* preference to Cosmos — see ``scripts/provision_memory.py`` for why
    #: both exist and why collapsing them would be wrong.
    memory_store_name: str = field(
        default_factory=lambda: os.environ["AC_MEMORY_STORE_NAME"]
    )
    memory_enabled: bool = field(
        default_factory=lambda: _flag("AC_MEMORY_ENABLED", False)
    )

    # --- data plane ---------------------------------------------------------------
    cosmos_endpoint: str = field(
        default_factory=lambda: os.environ.get("COSMOS_ENDPOINT", "")
    )
    #: ``ac-shopping``. Its own database on the shared account -- serverless, so a
    #: database costs nothing at rest. The data-plane grant is scoped to this database
    #: rather than to the account (see ``scripts/grant_roles.sh``), so the split is a
    #: permission boundary and not only a naming convention. No default: a missing
    #: value is a start-up failure rather than a write into the wrong database.
    cosmos_database: str = field(
        default_factory=lambda: os.environ["COSMOS_DATABASE"]
    )
    search_endpoint: str = field(
        default_factory=lambda: os.environ.get("SEARCH_ENDPOINT", "")
    )
    #: Two indexes, not one. Catalogue documents and review documents have different
    #: shapes, different refresh cadences and — the reason that matters here —
    #: different trust levels: a review is text somebody else wrote, and keeping it in
    #: its own index means "never rank a product on review text alone" is enforceable
    #: at the query rather than asked for in a prompt.
    search_catalog_index: str = field(
        default_factory=lambda: os.environ["SEARCH_CATALOG_INDEX"]
    )
    search_reviews_index: str = field(
        default_factory=lambda: os.environ["SEARCH_REVIEWS_INDEX"]
    )

    # --- telemetry ----------------------------------------------------------------
    appinsights_connection_string: str = field(
        default_factory=lambda: os.environ.get(
            "APPLICATIONINSIGHTS_CONNECTION_STRING", ""
        )
    )
    otel_service_name: str = field(
        default_factory=lambda: os.environ["OTEL_SERVICE_NAME"]
    )
    record_content: bool = field(
        default_factory=lambda: _flag(
            "AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED", True
        )
    )

    # --- who the caller is --------------------------------------------------------
    #: ``demo`` | ``platform`` | ``bearer``. Read through :func:`identity.mode`, which
    #: fails *closed* on an unrecognised value rather than degrading to ``demo`` — a
    #: typo here must not quietly turn authentication off.
    auth_mode: str = field(default_factory=lambda: os.environ.get("AC_AUTH_MODE", DEMO_AUTH))
    #: Permission for a *deployed* environment to serve unauthenticated callers. A
    #: published demo is a real use; it has to be a decision somebody made rather than a
    #: default nobody noticed, so the app refuses to start without this when
    #: ``AC_ENV`` is anything but ``local``.
    auth_allow_demo: bool = field(default_factory=lambda: _flag("AC_AUTH_ALLOW_DEMO", False))
    #: An assertion about the *network*, which is the only thing that makes ``platform``
    #: mode worth anything. That mode believes ``x-ms-client-principal-id``, a header any
    #: client can type; it is trustworthy only when something in front of this process
    #: strips it from inbound requests and re-injects it after validating a login. Setting
    #: ``AC_AUTH_MODE=platform`` claims a trust boundary exists — this is where somebody
    #: states that they actually built it, and the app refuses to start in that mode
    #: without it outside ``AC_ENV=local``.
    auth_trusted_ingress: bool = field(
        default_factory=lambda: _flag("AC_AUTH_TRUSTED_INGRESS", False)
    )
    #: Only used to derive the issuer and JWKS addresses when those are not given
    #: outright. Never published by :meth:`redacted` — see the note there.
    auth_tenant_id: str = field(
        default_factory=lambda: os.environ.get("AC_AUTH_TENANT_ID")
        or os.environ.get("AZURE_TENANT_ID", "")
    )
    #: The application this token had to be minted for. Without it, signature validation
    #: alone accepts any token the same tenant issued for anything.
    auth_audience: str = field(default_factory=lambda: os.environ.get("AC_AUTH_AUDIENCE", ""))
    auth_issuer: str = field(default_factory=lambda: os.environ.get("AC_AUTH_ISSUER", ""))
    auth_jwks_url: str = field(default_factory=lambda: os.environ.get("AC_AUTH_JWKS_URL", ""))
    #: An allow-list, not a suggestion. ``jwt.decode`` takes the algorithm from the
    #: token's own header unless told otherwise, which is how ``alg: none`` and the
    #: RS256-verified-as-HS256 confusion both work.
    auth_algorithms: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            part.strip()
            for part in os.environ.get("AC_AUTH_ALGORITHMS", "RS256").split(",")
            if part.strip()
        ) or ("RS256",)
    )
    #: Where a browser goes to sign in, and to sign out again.
    #:
    #: Same-origin relative URLs, complete including their query, because the whole hop
    #: belongs to the ingress rather than to this process: Container Apps' built-in
    #: authentication answers ``/.auth/login/<provider>`` and ``/.auth/logout`` beside
    #: this container and takes the page to come back to as a query parameter. Published
    #: whole rather than assembled in the browser so that pointing this at a different
    #: gateway is one setting and not a parameter name the client also has to know.
    #:
    #: Only meaningful in ``platform`` mode — the other two modes have no ingress doing
    #: this — and only ever published by the ``/api/auth`` endpoint, which says which
    #: mode is running beside them.
    auth_sign_in_url: str = field(
        default_factory=lambda: os.environ.get(
            "AC_AUTH_SIGN_IN_URL", "/.auth/login/aad?post_login_redirect_uri=%2F"
        )
    )
    auth_sign_out_url: str = field(
        default_factory=lambda: os.environ.get(
            "AC_AUTH_SIGN_OUT_URL", "/.auth/logout?post_logout_redirect_uri=%2F"
        )
    )
    #: Whether the ingress beside this container can actually *complete* a sign-in.
    #:
    #: The two URLs above have a default, which is the right default — they are the
    #: addresses Container Apps' built-in authentication answers on, and a deployment that
    #: has one does not have to repeat them. But having an address is not the same as
    #: having a login: the authorization-code leg exchanges a code at the token endpoint,
    #: and that exchange needs a client secret. A ``platform`` deployment configured
    #: without one validates tokens and answers 401 to anyone who arrives without one —
    #: there is nothing at ``/.auth/login/aad`` for a person to complete. Inferring the
    #: capability from the presence of a URL therefore advertised a sign-in button that
    #: could not work, on exactly the deployments least able to afford one.
    #:
    #: Tri-state, and the absent case is load-bearing. ``None`` means no deployment has
    #: answered, and the inference below stays exactly as it was — the revisions running
    #: today do not carry this variable, and a ``0`` default would withdraw a sign-in that
    #: works. ``infra/main.bicep`` sets it from the same ``browserSignIn`` expression that
    #: decides whether the ingress gets a secret at all, so the advertisement and the
    #: ingress cannot disagree.
    auth_browser_sign_in: bool | None = field(
        default_factory=lambda: _tristate("AC_AUTH_BROWSER_SIGN_IN")
    )

    # --- behaviour ----------------------------------------------------------------
    #: The shopper a laptop run belongs to. Only reachable in ``demo`` mode; in every
    #: other mode the id comes from a validated credential and this is unused.
    demo_user_id: str = field(default_factory=lambda: os.environ["DEMO_USER_ID"])
    #: Hard ceiling on a sandbox order, enforced server-side in ``tools/checkout.py``.
    #: The model cannot raise it; it is not a tool argument.
    order_max_total: float = field(
        default_factory=lambda: _num("AC_ORDER_MAX_TOTAL", 10_000.0)
    )
    #: Most of one line item. A cart that asks for 500 of something is either a typo
    #: or an attempt to turn a $40 accessory into a $20,000 order without tripping a
    #: per-unit price check, and both should be refused by arithmetic.
    max_quantity_per_item: int = field(
        default_factory=lambda: int(_num("AC_MAX_QUANTITY_PER_ITEM", 10))
    )
    max_cart_lines: int = field(
        default_factory=lambda: int(_num("AC_MAX_CART_LINES", 25))
    )
    #: How long a checkout consent token stays redeemable, in seconds. Enforced by
    #: Cosmos TTL, not by clock arithmetic in application code.
    confirmation_ttl_s: int = field(
        default_factory=lambda: int(_num("AC_CONFIRMATION_TTL_S", 600))
    )
    #: Model round-trips in one turn's tool-calling loop. Each round-trip may request
    #: several tools in parallel, so this bounds *conversations with the model*, not
    #: tool executions — which is why ``max_tool_calls`` exists beside it.
    max_tool_iterations: int = field(
        default_factory=lambda: int(_num("AC_MAX_TOOL_ITERATIONS", 12))
    )
    #: Total tool executions in one turn, across every round-trip. The framework calls
    #: this "the primary knob for controlling cost and preventing runaway tool usage",
    #: and its default is *unlimited* — so leaving it unset is a decision, not an
    #: absence, and this is the decision. 30 is roughly eight times the busiest turn in
    #: the evaluation dataset, which is headroom for a legitimate multi-item basket and
    #: still a ceiling on a loop that has stopped making progress.
    max_tool_calls: int = field(
        default_factory=lambda: int(_num("AC_MAX_TOOL_CALLS", 30))
    )
    #: Wall-clock budget for the whole tool-calling loop, in seconds. Best-effort: the
    #: framework checks it after each batch, so it bounds a slow turn rather than
    #: interrupting one.
    request_timeout_s: float = field(
        default_factory=lambda: _num("AC_REQUEST_TIMEOUT_S", 120.0)
    )
    #: Which prompt revision to load from ``instructions/``. The optimization loop
    #: flips this between ``baseline`` and ``optimized`` and re-runs the same
    #: dataset; that is the entire mechanism behind docs/05-optimization.md.
    prompt_variant: str = field(
        default_factory=lambda: os.environ.get("AC_PROMPT_VARIANT", "optimized")
    )
    #: Deterministic offline mode: tools run for real against the local catalogue,
    #: but the planner is a scripted state machine instead of a model. Used by unit
    #: tests and by anyone without Azure credentials. Never a production path, and
    #: every artefact produced under it is labelled.
    offline: bool = field(default_factory=lambda: _flag("AC_OFFLINE", False))
    multi_agent: bool = field(default_factory=lambda: _flag("AC_SHOPPING_MULTI_AGENT", False))
    decision_enabled: bool = field(default_factory=lambda: _decision_enabled("AC_DECISION_ENABLED"))
    decision_endpoint: str = field(default_factory=lambda: os.environ.get("AC_DECISION_ENDPOINT", ""))
    decision_deployment: str = field(default_factory=lambda: os.environ.get("AC_DECISION_DEPLOYMENT", ""))
    decision_timeout_s: float = field(default_factory=lambda: _decision_number("AC_DECISION_TIMEOUT_S", 8.0))
    decision_min_probability: float = field(default_factory=lambda: _decision_number("AC_DECISION_MIN_PROBABILITY", 0.80))
    decision_min_margin: float = field(default_factory=lambda: _decision_number("AC_DECISION_MIN_MARGIN", 0.15))
    decision_max_calls: int = field(default_factory=lambda: _decision_calls("AC_DECISION_MAX_CALLS"))
    decision_rubric: str = field(default_factory=lambda: os.environ.get("AC_DECISION_RUBRIC", "baseline"))
    decision_guardrails_mode: str = field(
        default_factory=lambda: os.environ.get("AC_DECISION_GUARDRAILS_MODE", "off").strip().lower()
    )
    decision_min_safe_probability: float = field(
        default_factory=lambda: _decision_number("AC_DECISION_MIN_SAFE_PROBABILITY", 0.95)
    )
    decision_quality_min_score: float = field(
        default_factory=lambda: _decision_number("AC_DECISION_QUALITY_MIN_SCORE", 3.0)
    )
    #: Comma-separated tool names forced to fail, for the resilience suite.
    fault_tools: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            t.strip()
            for t in os.environ.get("AC_FAULT_TOOLS", "").split(",")
            if t.strip()
        )
    )

    # --- commerce model -----------------------------------------------------------
    #: Sales tax applied at checkout, in percent. A single flat rate rather than a
    #: jurisdiction table: the point of this number is that the order total the
    #: shopper consents to is the order total that is charged, and a real tax engine
    #: would add fidelity to a simulated charge without adding truth to it.
    tax_rate_pct: float = field(
        default_factory=lambda: _num("AC_TAX_RATE_PCT", 8.5)
    )
    #: Standard shipping, waived above the threshold below.
    shipping_flat_usd: float = field(
        default_factory=lambda: _num("AC_SHIPPING_FLAT_USD", 9.95)
    )
    free_shipping_threshold_usd: float = field(
        default_factory=lambda: _num("AC_FREE_SHIPPING_THRESHOLD_USD", 75.0)
    )

    # --- cost model ---------------------------------------------------------------
    #: USD per 1K tokens. Published list prices change; these are configuration so a
    #: price change is an env edit, not a code change, and every cost number in the
    #: ROI ledger states which rate produced it.
    cost_per_1k_input: float = field(
        default_factory=lambda: _num("AC_COST_PER_1K_INPUT", 0.00125)
    )
    cost_per_1k_output: float = field(
        default_factory=lambda: _num("AC_COST_PER_1K_OUTPUT", 0.010)
    )

    # --- business model (simulated) ------------------------------------------------
    #: Inputs to the ROI ledger in ``kpi.py``. Everything they produce is labelled
    #: simulated, because the order values underneath come from a generated catalogue
    #: rather than from anyone's real purchases. They are configuration rather than
    #: constants so a reader who disagrees with an assumption can change it and re-run
    #: instead of arguing with a number welded into the source.
    #:
    #: Gross margin a retailer keeps on a placed order, in percent.
    kpi_margin_pct: float = field(
        default_factory=lambda: _num("AC_KPI_MARGIN_PCT", 22.0)
    )
    #: Contact-centre handling time one comparable assisted-sale conversation costs,
    #: in minutes.
    kpi_human_minutes_per_order: float = field(
        default_factory=lambda: _num("AC_KPI_HUMAN_MINUTES_PER_ORDER", 9.0)
    )
    #: Fully loaded hourly cost of that agent, in USD.
    kpi_human_hourly_usd: float = field(
        default_factory=lambda: _num("AC_KPI_HUMAN_HOURLY_USD", 31.0)
    )
    #: Share of orders a retailer would expect back. Returns are the reason a
    #: shopping funnel's headline conversion overstates realised revenue, and leaving
    #: them out of the ROI ledger would flatter it by exactly this much.
    kpi_return_rate_pct: float = field(
        default_factory=lambda: _num("AC_KPI_RETURN_RATE_PCT", 12.0)
    )

    # --- derived ------------------------------------------------------------------
    @property
    def agent_id(self) -> str:
        """``name:version`` when deployed, bare name locally.

        Foundry's evaluation and Insights surfaces join traces on this composite;
        a trace carrying only the name is ingested, visible in the portal, and
        invisible to every query that gates on the agent id.
        """
        return f"{self.agent_name}:{self.agent_version}" if self.agent_version else self.agent_name

    @property
    def application_version(self) -> str:
        """Lands in App Insights ``application_Version``.

        ``ac-shopping@local-dev`` / ``ac-shopping@hosted-<build>.<revision suffix>``.
        The ``ac-shopping@`` prefix is telemetry isolation dimension 3 -- see
        ../../../SHARED_AZURE_RESOURCES.md §4, at the project root.

        The revision suffix is the half that identifies *which deployment* answered.
        Without it this string is whatever ``AC_BUILD`` was set to at provision time,
        which stays put across every subsequent ``azd deploy`` -- so "the deployed
        version is X" was a claim about a label rather than about the running code.
        The app name is dropped from the revision because ``cloud_RoleName`` already
        carries it, and repeating it would spend the dimension on a constant.
        """
        suffix = self.revision.rpartition("--")[2]
        stamp = f"{self.build_stamp}.{suffix}" if suffix else self.build_stamp
        return f"ac-{self.solution}@{self.environment}-{stamp}"

    @property
    def cosmos_enabled(self) -> bool:
        return bool(self.cosmos_endpoint)

    @property
    def search_enabled(self) -> bool:
        return bool(self.search_endpoint)

    @property
    def toolbox_url(self) -> str:
        """The MCP endpoint this solution's toolbox is reached on, or ``""``.

        ``TOOLBOX_ENDPOINT`` wins when set — that is the version-pinned developer
        endpoint, used to exercise a new toolbox version before it is published.
        Otherwise the consumer endpoint is derived from the project endpoint and the
        toolbox name, which is the form that follows ``default_version``.

        Derived rather than configured because the two cannot be allowed to disagree.
        A hand-typed endpoint pointing at a different project authenticates perfectly
        well and returns another workload's tools, which is the one failure mode here
        that produces no error at all — and this project genuinely contains another
        workload's toolbox whose name differs from ours by two characters.
        """
        if self.toolbox_endpoint:
            return self.toolbox_endpoint
        if not self.project_endpoint:
            return ""
        return (
            f"{self.project_endpoint.rstrip('/')}"
            f"/toolboxes/{self.toolbox_name}/mcp?api-version=v1"
        )

    @property
    def toolbox_active(self) -> bool:
        """Whether the agent will *attempt* to attach the toolbox on this run.

        A predicate over configuration, and nothing more. It is true when an operator
        asked for the toolbox, the process is not offline, and there is a URL to aim at
        — none of which is evidence that the endpoint answered. The attempt can still
        fail to authenticate, time out, or connect and publish no tool this allow-list
        matches. What the attempt actually observed is
        :func:`agent.composition`, which ``/api/health`` publishes beside this flag for
        exactly that reason.

        Both halves of the predicate matter. ``AC_TOOLBOX_ENABLED`` is the operator's
        decision; ``toolbox_url`` being non-empty is whether there is anything to aim at.
        Offline runs — the evaluation harness, CI, a laptop with no Azure — have neither,
        and must not fail: the in-image tools are the whole transactional surface and the
        agent is fully functional without the toolbox.
        """
        return self.toolbox_enabled and not self.offline and bool(self.toolbox_url)

    @property
    def memory_active(self) -> bool:
        """Whether the agent will *attempt* to attach the Foundry memory store.

        Same shape as :attr:`toolbox_active`, same limit on what it proves, and separate
        from it on purpose: the two are independently switchable because they fail
        independently. Memory needs the embedding deployment and a second RBAC grant that
        the toolbox does not.

        The limit is worth stating twice for this one, because memory degrades more
        quietly than the toolbox. Context entry raising is caught and reported; a store
        that opens and then refuses every per-turn lookup is not, because those lookups
        happen inside the provider's own hooks, which catch their failures and return
        normally. So neither this flag nor ``composition()["memory"]`` can be read as
        "memory is serving requests" — only telemetry from an actual turn can.
        """
        return self.memory_enabled and not self.offline and bool(self.project_endpoint)

    def __post_init__(self) -> None:
        error = None
        if self.decision_guardrails_mode not in ("off", "observe", "enforce"):
            error = "AC_DECISION_GUARDRAILS_MODE must be off, observe or enforce"
        elif (
            type(self.decision_min_safe_probability) not in (int, float)
            or not 0.5 <= self.decision_min_safe_probability <= 1
            or not math.isfinite(self.decision_min_safe_probability)
        ):
            error = "AC_DECISION_MIN_SAFE_PROBABILITY must be finite and between 0.5 and 1"
        elif (
            type(self.decision_quality_min_score) not in (int, float)
            or not 0 <= self.decision_quality_min_score <= 4
            or not math.isfinite(self.decision_quality_min_score)
        ):
            error = "AC_DECISION_QUALITY_MIN_SCORE must be finite and between 0 and 4"
        elif self.decision_guardrails_mode != "off" and (
            not self.decision_enabled or not self.multi_agent or self.decision_max_calls < 2
        ):
            error = "Decision guardrails require Decision-1, multi-agent orchestration and at least two calls"
        if error is not None:
            logging.getLogger(__name__).error("%s", error)
            raise ValueError(error)

    def missing(self, *, for_live_agent: bool = True) -> list[str]:
        """Configuration that has no safe default, reported as a list not a raise.

        A list rather than an exception because the caller decides what is fatal:
        the API server can serve a health endpoint and a clear error page without
        a model, while the hosted agent cannot serve anything and exits.
        """
        gaps: list[str] = []
        if for_live_agent and not self.offline:
            # The *project* endpoint specifically, not "either endpoint".
            # FoundryChatClient requires it and raises without it; accepting
            # AZURE_OPENAI_ENDPOINT as a substitute makes this check pass and then
            # lets the build fail one frame later with the framework's message, which
            # names an environment variable this solution does not use for the agent.
            if not self.project_endpoint:
                gaps.append("FOUNDRY_PROJECT_ENDPOINT")
            if not self.model:
                gaps.append("AC_MODEL_DEPLOYMENT")
            if self.decision_enabled:
                if not self.multi_agent:
                    gaps.append("AC_SHOPPING_MULTI_AGENT")
                if not self.decision_endpoint:
                    gaps.append("AC_DECISION_ENDPOINT")
                if not self.decision_deployment:
                    gaps.append("AC_DECISION_DEPLOYMENT")
        return gaps

    def foreign_names(self) -> list[str]:
        """Owned names that resolved outside this solution's namespace, as ``KEY=value``.

        ``_OWNED_DEFAULTS`` claims these before the repository root's ``.env`` is read,
        which closes the file route. It does not close the shell route, and closing it
        would be wrong: a variable already in the process environment was put there by
        the hosting runtime or by ``azd``, and both outrank a file on disk by design.

        But the provisioning workflow in the repository root starts with
        ``set -a; . ./.env``, and that same precedence then carries another workload's
        ``COSMOS_DATABASE`` straight into this process — where it is not a crash. It is
        this solution's carts written into someone else's database, and, on the agent
        name, a ``create_version`` call that upserts over a deployed agent belonging to
        somebody else without so much as a warning.

        The test is a positive one — does this name live in our namespace — rather than
        a list of other people's identifiers. A blocklist would be contamination of a
        different kind, it would go stale the first time anyone renamed anything, and it
        would say nothing about the workload nobody thought to add to it.
        """
        wrong: list[str] = []
        for key in _NAMESPACED_KEYS:
            value = os.environ.get(key, "")
            if value and not value.startswith(_NAMESPACES):
                wrong.append(f"{key}={value}")
        return wrong

    def redacted(self) -> dict[str, object]:
        """Everything a health endpoint may show. Deliberately not ``asdict()``.

        ``asdict`` would include ``appinsights_connection_string``, which embeds an
        ingestion key -- the one piece of secret material this system carries. An
        allow-list means a field added later is invisible until someone decides it
        is safe, which is the correct direction for that mistake.

        ## Four keys used to be here and were false

        ``judge_model``, ``search_catalog_index``, ``search_reviews_index`` and
        ``search_enabled`` were removed because this endpoint is not a description of
        the settings object, it is an attestation about the running system.
        ``judge.py`` is deterministic and calls no model; no search client is
        constructed anywhere in this package, and both corpora are read by
        ``catalog.py`` from JSON on disk.

        The two index names were the more convincing of the four, because the
        distinction they implied is real: catalogue facts and review bodies genuinely
        are different corpora at different trust levels, and ``tools/reviews.py``
        genuinely does run ``policy.scan_untrusted`` over every review body. None of
        that was ever enforced by these two values, and publishing them on a health
        endpoint invited an operator to believe the trust boundary lived somewhere it
        does not. See F19 and F22 in the independent review.

        If a judge model or a search index is ever genuinely wired up, add the line
        back in the same commit as the code that uses it.

        ## None of the ``auth_*`` fields are here

        ``auth_tenant_id``, ``auth_audience``, ``auth_issuer`` and ``auth_jwks_url``
        name a directory, an application registration and an endpoint inside it. None
        is secret, and together on an unauthenticated health endpoint they are a map of
        exactly what to mint a token against. What an operator actually needs from here
        is *whether callers are authenticated*, and ``api.py`` publishes that as
        ``auth_mode`` and ``identity_verified`` — the validated mode and the attestation,
        following the same rule as ``toolbox_active`` above, not the raw flag.
        """
        return {
            "solution": self.solution,
            "agent": self.agent_name,
            "agent_id": self.agent_id,
            "environment": self.environment,
            "application_version": self.application_version,
            "model": self.model,
            "prompt_variant": self.prompt_variant,
            "offline": self.offline,
            "multi_agent": self.multi_agent,
            "decision_enabled": self.decision_enabled,
            "decision_deployment": self.decision_deployment,
            "decision_rubric": self.decision_rubric,
            "decision_guardrails_mode": self.decision_guardrails_mode,
            "decision_min_safe_probability": self.decision_min_safe_probability,
            "decision_quality_min_score": self.decision_quality_min_score,
            "cosmos_database": self.cosmos_database,
            "cosmos_enabled": self.cosmos_enabled,
            "otel_service_name": self.otel_service_name,
            "telemetry_enabled": bool(self.appinsights_connection_string),
            "order_max_total": self.order_max_total,
            # The ``*_active`` booleans, not the ``*_enabled`` flags. The flag is what
            # someone asked for in isolation; the boolean is whether this process will
            # try at all, which is the narrower and more useful of the two. An offline
            # run with ``AC_TOOLBOX_ENABLED=true`` reports ``false`` here, and that is
            # correct: nothing was attempted.
            #
            # It stops there. ``true`` means "attempted", not "attached" — the attempt
            # can fail, and an endpoint that published a settings predicate under the
            # name of an outcome would read green on a degraded agent. What the attempt
            # observed is ``agent.composition()``, published as a sibling of this block
            # under ``composition`` rather than folded into it, so the configured and
            # the observed views stay separable by whoever is reading them.
            "toolbox_name": self.toolbox_name,
            "toolbox_active": self.toolbox_active,
            "skills": list(SKILLS),
            "memory_store_name": self.memory_store_name,
            "memory_active": self.memory_active,
        }


_settings: Settings | None = None


def settings() -> Settings:
    """The process-wide settings object, built once.

    A function rather than a module constant so tests can reset it after patching
    the environment; a frozen dataclass so nothing can mutate it afterwards.
    """
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    """Drop the cached settings. Test-support only."""
    global _settings
    _settings = None
