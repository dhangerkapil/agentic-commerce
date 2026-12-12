"""Binding the tool surface to a model, and to Foundry.

Everything below this module is framework-neutral: :mod:`tools` holds plain async
functions, :mod:`pricing` is arithmetic, :mod:`policy` is regexes and comparisons.
That separation is not tidiness — it is what lets the unit tests, the evaluation
harness and the offline mode run with no Agent Framework, no credentials and no
network. The framework enters here and nowhere else.

## What this module actually decides

* **Which functions the model can call.** The allow-list is :data:`tools.REGISTRY`,
  wrapped into framework tools at build time. Schemas are derived from the Python
  signatures, so there is no second copy of the parameter list to drift.
* **What the model is told.** ``instructions.load()``, selected by
  ``AC_PROMPT_VARIANT``, which is the axis the optimization loop moves.
* **Who the request belongs to.** :class:`UserScopeMiddleware`, from a header, before
  any tool runs — never from a model-supplied argument.
* **What gets measured.** :class:`TelemetryMiddleware` records tokens, latency and
  estimated cost for every model call, including the ones inside the tool-calling
  loop, which is where most of them are.
* **What the model chose, and from what.** :func:`record_tool_selection` emits the
  ``tool_selection`` lifecycle stage at the one moment the choice space is still
  observable — before the tool runs.
* **How far the loop may go.** :func:`invocation_limits` binds the configured
  iteration, tool-call and duration ceilings to the framework's tool-calling loop.
  Before it existed the loop ran on the framework's defaults and the configured
  numbers were read by nothing.

## What comes from the platform rather than from this image

Three of the agent's parts live in the Foundry project and are attached here:

* **The toolbox** (:func:`build_toolbox`) — a versioned tool surface fetched over MCP.
  It carries the read-only web context the concierge uses to answer questions the
  catalogue cannot, and it can gain or lose a tool by publishing a new version, with
  no rebuild and no redeploy.
* **The skills** (:func:`build_skills_provider`) — the behavioural rules the toolbox
  serves alongside its tools, advertised to the model by name and loaded only when it
  decides one applies. Rewriting a rule is a skill version, not a release.
* **The memory** (:func:`build_memory_provider`) — a conversation summary and an
  observed traveller profile the platform maintains, retrieved before each model call
  and updated after each turn, with no tool call in the transcript.

What stays here, deliberately: pricing, itinerary writes, and the ``request_booking``
→ ``confirm_booking`` gate. Those are in :data:`tools.REGISTRY`, in this image, behind
this repository's tests. A surface that can be re-pointed by publishing a new version
is the wrong home for the one control that must not move.

All three fail closed. Offline, in CI and in the evaluation harness the settings gates
are off and the agent is exactly what it was before they existed; if the toolbox is
unreachable at build time the agent is built without it and the degradation is
recorded rather than raised.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from contextlib import AsyncExitStack
from typing import Any

from opentelemetry import trace

from . import identity, instructions, memoryguard, policy, store, telemetry, tools
from .config import SKILLS, settings
from .payments import principal as payment_principal

logger = logging.getLogger(__name__)

#: Headers the Foundry gateway forwards to a hosted container. Only ``x-client-*`` and
#: a small set of known platform headers survive the hop; anything else is stripped,
#: so a custom header name without that prefix silently arrives empty.
#:
#: Re-exported from :mod:`identity` rather than spelled again, because that module is
#: what decides whether either of them counts for anything and two spellings of a
#: security-relevant header name is one spelling too many.
CLIENT_USER_HEADER = identity.CLIENT_USER_HEADER
CLIENT_SESSION_HEADER = "x-client-session-id"
PLATFORM_USER_HEADER = identity.PLATFORM_USER_HEADER


def build_tools() -> list[Any]:
    """Wrap the registry into framework tools.

    Wrapping happens here rather than as a decorator on each function so that
    ``tools`` stays importable without ``agent_framework`` installed. The evaluation
    harness and every unit test call the raw functions directly.
    """
    from agent_framework import tool as ft

    wrapped = [ft(fn) for fn in tools.tool_list()]
    logger.info("tool surface (%d): %s", len(wrapped), ", ".join(tools.tool_names()))
    return wrapped


#: Tool names the Foundry toolbox published on this process's last connect.
#:
#: Populated by :func:`build_toolbox`, read by :func:`record_tool_selection`. It exists
#: because the registry stopped being the complete answer to "is this a tool we
#: publish?" the moment a toolbox started contributing tools this image has never
#: heard of. Without it, the first web search of a live run would be filed as a
#: hallucinated tool name — a false positive in the one signal that exists to catch
#: real ones, in the direction that trains a reviewer to ignore it.
#:
#: Module state rather than a settings value on purpose: the answer is not
#: configuration, it is what the service actually returned, and it is empty whenever
#: the toolbox is off or did not connect.
_TOOLBOX_TOOLS: set[str] = set()

#: Which of the toolbox's web tools this concierge may actually reach.
#:
#: The connection behind the toolbox publishes ten: ``web``, ``news``, ``places``,
#: ``images``, ``videos``, ``finance``, ``sports``, ``autosuggest``, ``sonic`` and
#: ``browse``. Attaching all ten would put ten more function schemas in front of the
#: model on every single call of every turn, to buy a travel concierge the ability to
#: look up a football score.
#:
#: Three are kept. ``web`` and ``news`` answer the questions a sandbox catalogue cannot
#: — whether a festival is on that week, whether an airport has closed — and ``places``
#: is the one that maps to what a traveller is actually asking about.
#:
#: ``browse`` is excluded deliberately rather than incidentally. Fetching a URL the
#: model chose returns text somebody else wrote, straight into the context window, and
#: ``ac-travel-injection-defense`` should not have to be the only thing standing
#: between that and a preference write.
#:
#: A name here that the toolbox does not publish is silently dropped by the framework's
#: filter, so :func:`build_toolbox` checks the result and says so rather than starting
#: up with a toolbox that contributes nothing.
TOOLBOX_ALLOWED_TOOLS: tuple[str, ...] = (
    "WebIQ___web",
    "WebIQ___news",
    "WebIQ___places",
)

#: The one Web IQ content format this agent sends.
#:
#: ``passage`` is the part of each result that answers the query, at most 3,000
#: characters, and every Web IQ AppID may ask for it. ``text``, ``html`` and ``markdown``
#: return the whole document and need full document access. Without it Web IQ answers
#: 403 ``AuthContentFormatForbidden``, the call fails, and a turn under Decision-1
#: orchestration stops on a failed tool. The tool schema lists all four formats, and the
#: model does pick ``text``: a live news call did, although the schema says passage-only
#: callers cannot.
#:
#: Pinned for every AppID, including one with full document access. Web IQ recommends
#: passages for grounding, and with that access an omitted format returns whole
#: documents, up to 10,000 characters per result, into the context of every web call.
WEB_CONTENT_FORMAT = "passage"

#: The format names Web IQ defines. ``content_format_requested`` is recorded even with
#: content recording off, and arguments that fail the tool's schema still reach this
#: middleware for repair, so the value the model sent can be any text. Only these names
#: are recorded as sent; anything else is recorded as ``other``.
_WEB_CONTENT_FORMATS = frozenset({"passage", "text", "html", "markdown"})


def _pin_web_content_format(context: Any) -> str:
    """Send ``contentFormat: passage`` on a toolbox call whose tool takes a format.

    Replaces ``context.arguments`` rather than editing it. The framework validates
    arguments that changed after it prepared them against the tool's schema again, and
    calls the tool with what is on the context, so the call that runs is the one this
    middleware records. Returns the format the model asked for when it was replaced:
    one of Web IQ's format names, or ``other``.
    """
    arguments = getattr(context, "arguments", None)
    if not isinstance(arguments, Mapping):
        return ""
    try:
        properties = context.function.parameters().get("properties") or {}
    except Exception:
        # A schema this cannot read: decide from what the model sent.
        properties = {}
    requested = arguments.get("contentFormat")
    takes_format = "contentFormat" in arguments or "contentFormat" in properties
    if not takes_format or requested == WEB_CONTENT_FORMAT:
        return ""
    context.arguments = {**arguments, "contentFormat": WEB_CONTENT_FORMAT}
    if requested is None:
        return ""
    return requested if isinstance(requested, str) and requested in _WEB_CONTENT_FORMATS else "other"


#: The tools the skills provider contributes, which belong to neither other surface.
#:
#: Progressive disclosure is implemented as function calls: the model is shown the skill
#: names and descriptions, and asks for a body with ``load_skill``. So a live turn calls
#: a function that is in no registry this application wrote, and the first one did —
#: ``load_skill`` was recorded as a tool the application does not publish, next to the
#: skill it had just successfully loaded.
#:
#: Named as a constant rather than probed off the provider because the provider registers
#: them lazily, and a guardrail that depends on construction order is not a guardrail.
SKILL_TOOLS: frozenset[str] = frozenset(
    {"load_skill", "read_skill_resource", "run_skill_script"}
)


def toolbox_tool_names() -> frozenset[str]:
    """The tools the toolbox contributed, or nothing if it contributed none."""
    return frozenset(_TOOLBOX_TOOLS)


#: What the last :func:`build_agent` in this process *observed* about the two platform
#: objects, as distinct from what the configuration asked for.
#:
#: ``config.toolbox_active`` and ``config.memory_active`` are predicates over settings —
#: enabled, not offline, an endpoint to aim at. They answer "will this process try?",
#: which is a different question from "did it get one?", and publishing the first under
#: the name of the second is the kind of health endpoint that reads green while the agent
#: is running on half its parts. So the builders below record what actually happened and
#: ``/api/health`` publishes both, the same way it already publishes ``auth_mode``
#: alongside ``identity_verified``.
_COMPOSITION: dict[str, str] = {}

#: The states :data:`_COMPOSITION` can hold, and exactly what each one is worth.
#:
#: * ``not_built`` — no agent has been constructed in this process. The offline planner
#:   and the test harness sit here, and so does an API that has not served a turn yet.
#: * ``disabled`` — the configuration predicate was false, so nothing was attempted.
#: * ``failed`` — construction or context entry raised. The guardrail event beside it
#:   names the exception type.
#: * ``empty`` — the toolbox connected and contributed no tools the allow-list matched.
#: * ``entered`` — the client context opened without raising, and for the toolbox its
#:   ``functions`` were readable.
#:
#: **``entered`` is not service health.** Opening the client context does not issue a
#: memory-store read, and the SDK's own ``before_run``/``after_run`` hooks catch their
#: failures internally — so a store that answers no request still leaves this at
#: ``entered`` and emits no ``memory_unavailable``. The honest ceiling of this field is
#: *what construction observed*; proving the service answers a request needs evidence
#: from a request, and that evidence does not exist here yet.
COMPOSITION_STATES: frozenset[str] = frozenset(
    {"not_built", "disabled", "failed", "empty", "entered"}
)


def composition() -> dict[str, Any]:
    """What construction observed, for ``/api/health`` and for anyone auditing a run."""
    result = {
        "toolbox": _COMPOSITION.get("toolbox", "not_built"),
        "toolbox_tools": sorted(_TOOLBOX_TOOLS),
        "skills": _COMPOSITION.get("skills", "not_built"),
        "memory": _COMPOSITION.get("memory", "not_built"),
    }
    if settings().multi_agent:
        from .orchestration import SPECIALISTS
        result["orchestration"] = {
            "mode": "agents_as_tools", "state": _COMPOSITION.get("orchestration", "not_built"),
            "specialists": [role.name for role in SPECIALISTS],
        }
    if settings().decision_enabled:
        result["decision"] = {
            "state": _COMPOSITION.get("decision", "not_built"),
            "deployment": settings().decision_deployment,
            "scope": "client construction, not inference health",
        }
    return result


def _observed(part: str, state: str) -> None:
    assert state in COMPOSITION_STATES, state
    _COMPOSITION[part] = state


async def build_toolbox(stack: AsyncExitStack, credential: Any) -> Any | None:
    """Connect this solution's Foundry toolbox, or return ``None`` and say why.

    The endpoint comes from :attr:`config.Settings.toolbox_url`, which derives it from
    the project endpoint rather than trusting a configured string. That is not
    belt-and-braces: this project is shared, it already contains another workload's
    toolbox whose name differs from ours by two characters, and an endpoint pointing at
    the wrong one is a failure that authenticates successfully and returns somebody
    else's tools.

    **Connected here rather than lazily.** The framework will connect an MCP tool on
    first use, which would move an unreachable-toolbox failure into the middle of a
    traveller's first question. Connecting at build time turns it into a startup event
    with a log line, and is also what makes ``toolbox.functions`` readable — which is
    how :data:`_TOOLBOX_TOOLS` gets filled and how the skills index is discovered.

    **A failure here is not fatal.** The toolbox carries web context and behavioural
    skills; it does not carry the booking gate. Losing it costs answer quality, not
    safety, so it is caught, recorded as a guardrail event and stepped over. Raising
    would drop the whole agent to the offline planner over a degraded side surface.
    """
    _TOOLBOX_TOOLS.clear()
    cfg = settings()
    if not cfg.toolbox_active:
        _observed("toolbox", "disabled")
        logger.info(
            "toolbox not attached | enabled=%s offline=%s url=%s",
            cfg.toolbox_enabled, cfg.offline, bool(cfg.toolbox_url),
        )
        return None

    from agent_framework.foundry import FoundryToolbox

    toolbox = FoundryToolbox(
        credential,
        url=cfg.toolbox_url,
        name=cfg.toolbox_name,
        allowed_tools=list(TOOLBOX_ALLOWED_TOOLS),
    )
    try:
        await stack.enter_async_context(toolbox)
    except Exception as exc:  # noqa: BLE001 — degrade visibly, never take the turn down
        _observed("toolbox", "failed")
        logger.warning("toolbox %r unreachable: %s", cfg.toolbox_name, exc, exc_info=True)
        telemetry.guardrail_event(
            "toolbox_unavailable", action="degraded", toolbox=cfg.toolbox_name,
            error_type=type(exc).__name__,
            detail="agent built without the toolbox; in-image tools unaffected",
        )
        return None

    _TOOLBOX_TOOLS.update(str(getattr(fn, "name", "")) for fn in toolbox.functions)
    _TOOLBOX_TOOLS.discard("")
    _observed("toolbox", "entered" if _TOOLBOX_TOOLS else "empty")
    if not _TOOLBOX_TOOLS:
        # Connected, authenticated, and contributed nothing. Either the toolbox version
        # that is default no longer publishes the names in TOOLBOX_ALLOWED_TOOLS, or it
        # publishes no tools at all. Silent otherwise: the agent would run, answer, and
        # never once reach the web, which reads as a model that chose not to.
        logger.warning(
            "toolbox %r contributed no tools — allow-list %s matched nothing",
            cfg.toolbox_name, ", ".join(TOOLBOX_ALLOWED_TOOLS),
        )
        telemetry.guardrail_event(
            "toolbox_empty", action="recorded", toolbox=cfg.toolbox_name,
            detail="allow-list matched none of the tools the published version offers",
        )
    logger.info(
        "toolbox %r attached (%d tools): %s",
        cfg.toolbox_name, len(_TOOLBOX_TOOLS), ", ".join(sorted(_TOOLBOX_TOOLS)) or "none",
    )
    return toolbox


def build_skills_provider(toolbox: Any) -> Any | None:
    """The toolbox's skills, as something the agent can advertise and load.

    Skills arrive by reference, not by copy. The toolbox version pins which skills are
    attached; each skill's own default version decides what they say. Rewriting a rule
    is ``azd ai skill create`` plus a promote — the running agent picks it up without a
    rebuild, which is the entire reason the behavioural rules live there and not in
    ``instructions/``.

    Progressive disclosure is the point: the model is shown the skill *names and
    descriptions*, and pays for the body of one only when it decides the situation
    calls for it.

    ## Why two of the three approvals are disabled and one is not

    Every skill operation requires human approval by default. ``load_skill`` and
    ``read_skill_resource`` are reads — they put text in front of the model and change
    nothing — and requiring a human to approve each one would make the feature
    unusable in a product that answers questions.

    ``run_skill_script`` is left requiring approval. Our eight skills ship no scripts,
    so a request to run one cannot come from anything we published; it would mean the
    toolbox is serving something we did not put there. Leaving the approval in place
    makes that stop instead of execute, which is the correct answer to a request whose
    only possible origins are a mistake and an attack.
    """
    if toolbox is None:
        _observed("skills", "disabled")
        return None
    provider = toolbox.as_skills_provider(
        source_id="ac_travel_skills",
        disable_load_skill_approval=True,
        disable_read_skill_resource_approval=True,
    )
    # ``entered`` here means the provider was built on a toolbox that had itself
    # connected. It says nothing about whether a skill body was ever fetched: skills
    # arrive by reference and the first read happens when the model asks for one.
    _observed("skills", "entered")
    logger.info("skills provider attached, serving: %s", ", ".join(SKILLS))
    return provider


def _record_screening(screening: memoryguard.Screening) -> None:
    """Report what the retrieval boundary let through, and what it did not.

    Only a block is a guardrail event. Reporting every clean search as one would bury the
    signal in exactly the audience that must not miss it, so the ordinary case is a counter
    on the span instead — which still answers "how often" without an event per turn.

    Total by construction: this runs inside the SDK's ``try``, and an exception raised here
    would be caught by the provider's own handler, logged as a retrieval failure and read
    by :func:`telemetry.watch_memory_provider` as a memory store that refused the request.
    The one thing this must never do is make the store look broken.
    """
    try:
        if screening.blocked:
            telemetry.guardrail_event(
                "memory_retrieval_filtered",
                action="blocked",
                # The ownership failure wins the description when both fired. A retrieval
                # that came back carrying a namespace nobody asked for is a different
                # severity of event from an extraction writing a kind we decline, and
                # filing it under the quieter of the two is how it gets missed.
                detail=(
                    "retrieval returned memory scoped to someone other than the requester"
                    if screening.foreign
                    else "retrieved memory of a kind that may not reach the prompt"
                ),
                # Kinds and counts. The content is the traveller's and is not an attribute,
                # and neither is a foreign scope — that value is another traveller's id.
                dropped_kinds=",".join(sorted(set(screening.dropped))),
                dropped=len(screening.dropped),
                foreign=screening.foreign,
                kept=screening.kept,
            )
        else:
            span = trace.get_current_span()
            if span and span.is_recording():
                span.set_attribute("ac.memory.retrieved", screening.kept)
    except Exception:  # noqa: BLE001 — see the docstring: never fail inside the SDK's try
        logger.debug("memory screening telemetry failed", exc_info=True)


def _record_rebind(dropped: tuple[str, ...]) -> None:
    """Report that cached memory state was thrown away before it could be injected.

    This fires when a session's memory state was built for a different traveller, a
    different store, or by an older version of the filter — see
    :func:`memoryguard.bind_state`. It is the same customer-visible outcome as a screened
    retrieval, which is why it carries the same guardrail name: something remembered was
    left out of this answer. The ``reason`` field is what separates the two for an
    operator, because the causes are not the same and only one of them is routine.

    Total, for the same reason :func:`_record_screening` is: this runs on the path into
    the SDK's hook, and a raise here would be read as a memory store that refused.
    """
    try:
        telemetry.guardrail_event(
            "memory_retrieval_filtered",
            action="blocked",
            reason="stale_session_cache",
            detail="cached memory held for a different traveller, store or filter "
            "version was discarded before it could reach the prompt",
            # Key names, which are the SDK's own and carry no content. The traveller it
            # was cached for is deliberately not here: it is another traveller's id.
            dropped_keys=",".join(dropped),
        )
    except Exception:  # noqa: BLE001 — see the docstring
        logger.debug("memory rebind telemetry failed", exc_info=True)


async def build_memory_provider(stack: AsyncExitStack, credential: Any) -> Any | None:
    """Attach the Foundry memory store, scoped to whoever the request belongs to.

    ## The scope is per request, and it has to be

    ``FoundryMemoryProvider`` takes its scope — the namespace memories are isolated in —
    once, in its constructor. This agent is constructed once per process and then serves
    every traveller that reaches it, so a scope fixed at construction would put all of
    them in one namespace: the agent would recall one person's rejected hotels while
    talking to another. That is not a quality bug, it is a disclosure.

    So the subclass replaces ``scope`` with a property reading the same context variable
    the rest of the application binds a request to, in
    :class:`UserScopeMiddleware` — the value the model cannot choose because it is never
    a tool argument. The setter exists only because the base constructor assigns to
    ``self.scope``; the value it passes is kept as the fallback for a call arriving with
    no bound user, which is how a background task or a direct harness call looks.

    ## What this holds, and what it does not

    Observed context only: a running summary and a profile the platform extracts, with
    an explicit instruction about what not to extract (see ``scripts/provision_memory.py``
    for the full text — it names passports and payment details specifically). Declared
    preferences stay in Cosmos behind ``remember_preference``, where the traveller can
    read and delete them and where the injection-defence rules apply before a write.
    An inference the platform made and a statement the traveller owns are different
    kinds of fact, and they are stored in different places so they cannot be confused.
    """
    cfg = settings()
    if not cfg.memory_active:
        _observed("memory", "disabled")
        logger.info(
            "memory not attached | enabled=%s offline=%s", cfg.memory_enabled, cfg.offline
        )
        return None

    from agent_framework.foundry import FoundryMemoryProvider

    class ScopedFoundryMemory(FoundryMemoryProvider):
        """:class:`FoundryMemoryProvider` with a per-request scope. See above.

        ## And with its two hooks observed

        The base hooks catch every exception, log a warning and return. Nothing about a
        failed lookup reaches this application otherwise: no exception, no return value,
        no change the caller can see. So the overrides below wrap each hook and record
        what it was observed to do — see the module note above
        :func:`telemetry.record_memory_operation` for why these three signals and not
        others.

        They do not change behaviour. Each one calls ``super()`` and reports; a raise
        would be a new failure mode in a surface whose whole design is that it cannot
        take down a turn.
        """

        _fallback_scope: str = ""

        @property
        def scope(self) -> str:  # type: ignore[override]
            return store.current_user() or self._fallback_scope

        @scope.setter
        def scope(self, value: str) -> None:
            self._fallback_scope = value

        async def before_run(self, **kwargs: Any) -> None:  # type: ignore[override]
            # ``or {}`` here would be a bug: an empty dict is falsy, and an empty dict
            # is precisely what a session's first turn passes. The wrapper would then
            # be reading a throwaway the base never touched, and every first lookup —
            # the one that reads the stored profile — would report as inconclusive.
            state = kwargs.get("state")
            state = state if isinstance(state, dict) else {}
            # Before anything reads it. The SDK caches the first turn's static read as
            # bare content — no kind, no scope — and then skips the read that would
            # refresh it, so from the second turn on the cache is injected without
            # passing through the screen on the client. Tying the state to the traveller,
            # the store and the filter version turns "this cache is ours" into something
            # checked rather than assumed; a stamp that does not match drops the cache
            # and the two service-side cursors, and leaves the rest of the state alone.
            dropped = memoryguard.bind_state(
                state, scope=self.scope, store=self.memory_store_name
            )
            if dropped:
                _record_rebind(dropped)
            # Both ids persist across the turns of a session, so both are compared
            # rather than tested for truth: "is set" would report every turn after a
            # single successful one as a hit, including turns whose search came back
            # empty. The static list is read the same way — it appears once, on the
            # initialising turn, and an empty list is what a *failed* static lookup
            # leaves behind, so only a non-empty one counts.
            was = (state.get("previous_search_id"), bool(state.get("static_memories")))
            started = time.perf_counter()
            with telemetry.watch_memory_provider() as failures:
                await super().before_run(**kwargs)
            now = (state.get("previous_search_id"), bool(state.get("static_memories")))
            telemetry.record_memory_operation(
                "lookup",
                duration_ms=(time.perf_counter() - started) * 1000,
                # Either half is enough: a contextual search that returned memories, or
                # a first-turn profile read that returned some. Neither happening is
                # reported as inconclusive, not as failure — a traveller with nothing
                # stored yet is the ordinary first case, not a broken store.
                served=(bool(now[0]) and now[0] != was[0]) or (now[1] and not was[1]),
                failures=failures,
            )

        async def after_run(self, **kwargs: Any) -> None:  # type: ignore[override]
            state = kwargs.get("state")  # see ``before_run`` on why not ``or {}``
            state = state if isinstance(state, dict) else {}
            # The write path needs the same check, and gets it before ``before`` is read
            # so the comparison below reflects what survived. ``previous_update_id`` is
            # handed back to the service as the head of an incremental chain: carrying
            # one traveller's into another traveller's write would link two people's
            # conversations inside the store. On an ordinary turn ``before_run`` has
            # already stamped this state, so this costs one dict lookup and drops nothing.
            dropped = memoryguard.bind_state(
                state, scope=self.scope, store=self.memory_store_name
            )
            if dropped:
                _record_rebind(dropped)
            before = state.get("previous_update_id")
            started = time.perf_counter()
            with telemetry.watch_memory_provider() as failures:
                await super().after_run(**kwargs)
            after = state.get("previous_update_id")
            telemetry.record_memory_operation(
                "update",
                duration_ms=(time.perf_counter() - started) * 1000,
                # Compared rather than tested for truth: the id persists across turns,
                # so "is set" would report every later turn as a write even when the
                # hook returned early with nothing to store.
                served=bool(after) and after != before,
                failures=failures,
            )

    provider = ScopedFoundryMemory(
        source_id="ac_travel_memory",
        project_endpoint=cfg.project_endpoint,
        credential=credential,
        memory_store_name=cfg.memory_store_name,
        # The constructor rejects an empty scope, and this is the value the property
        # falls back to when nothing bound a traveller to the call.
        scope=cfg.demo_user_id,
        allow_preview=True,
        # The base preamble is "Consider the following memories when answering user
        # questions", which says nothing about what a memory may authorise. See
        # :mod:`memoryguard` for what replaces it and why that is only the second layer.
        context_prompt=memoryguard.CONTEXT_PROMPT,
    )
    # Screen what the store returns before the provider flattens it into prompt text. The
    # client is wrapped after construction rather than passed in, so the SDK still builds
    # it: the wrapper replaces one method and forwards everything else, including the async
    # context protocol the line below depends on.
    try:
        provider.project_client = memoryguard.guard(
            provider.project_client, on_screened=_record_screening
        )
    except Exception as exc:  # noqa: BLE001 — fail closed, and only here
        # Every other failure in this function degrades to absence. This one degrades to
        # something worse unless it is caught: a provider whose client could not be
        # wrapped still reads the store and still writes what it reads into a user-role
        # message, with the kind filter gone and nothing saying so. An unscreened memory
        # channel is a worse product than no memory channel, so this returns ``None``
        # rather than a provider it cannot vouch for, and says the same thing to the
        # traveller that an unreachable store says.
        logger.warning("memory retrieval screening could not be attached: %s", exc)
        _observed("memory", "failed")
        telemetry.guardrail_event(
            "memory_unavailable",
            action="degraded",
            memory_store=cfg.memory_store_name,
            error_type=type(exc).__name__,
            detail="retrieval screening could not be attached; agent built without "
            "platform memory, stated preferences unaffected",
        )
        return None
    # Entering it owns the project client it built; the caller's stack closes both.
    try:
        await stack.enter_async_context(provider)
    except Exception as exc:  # noqa: BLE001 — degrade visibly, never take the turn down
        # The same bargain :func:`build_toolbox` strikes, for the same reason: memory
        # carries continuity, not correctness. A traveller who has to repeat a
        # preference is inconvenienced; a traveller who cannot reach the agent at all
        # because a summary store was unreachable has lost the product entirely. The
        # comment at the call site says each of these degrades to absence — true of the
        # toolbox, and merely asserted of this one until the handler existed.
        #
        # **What this handler does and does not cover.** It covers context entry, which
        # is where the provider builds its project client. It is not what protects a
        # request: the SDK's own ``before_run``/``after_run`` hooks catch their failures
        # internally and return normally, so a memory store that refuses every lookup
        # once the agent is running reaches neither this ``except`` nor the guardrail
        # below. Runtime degradation is invisible from here by design of the provider,
        # not by omission here — see :data:`COMPOSITION_STATES`.
        _observed("memory", "failed")
        logger.warning(
            "memory store %r unreachable: %s", cfg.memory_store_name, exc, exc_info=True
        )
        telemetry.guardrail_event(
            "memory_unavailable", action="degraded",
            memory_store=cfg.memory_store_name, error_type=type(exc).__name__,
            detail="context entry failed; agent built without platform memory, "
                   "stated preferences unaffected",
        )
        return None
    # The context opened. That is the whole claim: no memory-store read has been issued
    # at this point, so this is not evidence the store answers requests.
    _observed("memory", "entered")
    logger.info("memory store %r attached, scoped per traveller", cfg.memory_store_name)
    return provider


async def record_chat_call(context: Any, call_next: Any) -> None:
    """Record one model call: tokens, latency, estimated cost.

    A middleware rather than a wrapper around the agent, because the calls that matter
    are the ones *inside* the tool-calling loop — a single traveller turn is routinely
    four or five model calls, and instrumenting only the outer one under-reports cost
    by most of it.

    Kept as a plain function so the behaviour is testable with no framework installed;
    :func:`telemetry_middleware` wraps it in the framework's base class at build time.
    """
    started = time.perf_counter()
    model = (getattr(context, "options", None) or {}).get("model") or settings().model
    try:
        await call_next()
    except Exception as exc:
        telemetry._emit(
            "model", "agent", status="error", model=model,
            error_type=type(exc).__name__,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        raise

    duration_ms = (time.perf_counter() - started) * 1000
    usage = _usage_of(context)
    telemetry.record_model_call(
        model=model,
        prompt_tokens=usage[0],
        completion_tokens=usage[1],
        duration_ms=duration_ms,
        purpose="agent",
    )


def telemetry_middleware() -> Any:
    """The above, as something the chat-client seam will actually run.

    The framework classifies middleware by the *annotation on the first parameter* or
    by an explicit base class, and treats anything it cannot place as agent-level
    middleware — which the chat client then declines, with a warning rather than an
    error. A duck-typed class with ``context: Any`` therefore installs cleanly, logs
    one line at INFO, and never executes.

    That failure is invisible in exactly the way that matters: the agent still answers,
    the traces still appear, and every model call silently reports zero tokens. Cost
    per completed itinerary, cost per booking and the whole ROI ledger would have read
    ``$0.00`` on a live run while looking like measurements rather than absences.

    Subclassing ``ChatMiddleware`` is what makes the classification explicit. It is
    done here, lazily, so :mod:`agent` still imports without ``agent_framework`` —
    which the offline planner, the unit tests and the evaluation harness all rely on.
    """
    from agent_framework import ChatContext, ChatMiddleware

    class TelemetryMiddleware(ChatMiddleware):
        async def process(self, context: ChatContext, call_next: Any) -> None:
            await record_chat_call(context, call_next)

    return TelemetryMiddleware()


#: The prefix the skills provider uses for a failure it *returns* instead of raising.
#:
#: An unservable skill call — an empty name, a skill the toolbox is not serving — comes
#: back as the plain string ``Error: Skill 'x' not found.``. That is deliberate and it
#: should stay: the model reads it and asks for a skill that exists, which is a better
#: turn than one killed by an exception. But nothing raised, so the tool record said
#: ``status: ok`` — and a skill request that failed was being counted as a successful
#: tool call by :func:`judge.score`'s ``tools_ok``, by the KPI tool-success rate, and by
#: every evaluator that filters on that field. The success rate was a measure of how
#: often a tool *returned*, which it can do while telling the model it did nothing.
_RETURNED_ERROR_PREFIX = "Error: "

#: The skills tools whose refusals name a second thing besides the skill.
#:
#: ``load_skill`` can only fail on the skill; the other two can also fail on the
#: resource or the script, and the sentence says which. Keyed by tool name so the
#: argument the refusal quotes is read from the call rather than assumed.
_RETURNED_ERROR_SUBJECTS = {
    "read_skill_resource": ("resource_name", "Resource"),
    "run_skill_script": ("script_name", "Script"),
}


def _returned_text(result: Any) -> str:
    """The text a tool result carries, whatever wrapper the framework put it in.

    ``FunctionTool.invoke`` parses every return value into ``list[Content]`` before the
    middleware sees it, so the string the provider returned arrives here inside a text
    ``Content`` rather than as a ``str``. Read by attribute rather than by class so this
    needs no framework import at module scope, and so the raw-string case — what a tool
    configured with ``SKIP_PARSING`` yields — falls out of the same few lines.
    """
    if isinstance(result, str):
        return result
    parts: list[str] = []
    for item in result if isinstance(result, list) else [result]:
        text = getattr(item, "text", None)
        if getattr(item, "type", None) == "text" and isinstance(text, str):
            parts.append(text)
    return "\n".join(parts)


def _blank(value: Any) -> bool:
    """The provider's own emptiness test — ``not x or not x.strip()`` — on one argument."""
    return not str(value or "").strip()


def _returned_refusals(name: str, arguments: Any) -> set[str]:
    """Every sentence the skills provider can *return* for this exact call.

    Built from the call's own arguments rather than recognised by shape, because the
    two ways of getting this wrong are mirror images and no shape test avoids both.
    A refusal is short only because the arguments were short: ask for a skill whose
    name is a paragraph and the refusal is a paragraph, so a length bound records a
    real failure as a success. Meanwhile a resource may legitimately be a
    troubleshooting note that opens with the word Error, so the prefix on its own
    records a real success as a failure.

    There is nothing to guess at. The provider refuses with a closed set of templates
    over ``skill_name`` and one sibling argument, and both are in front of us here, so
    we can construct the exact strings this call could have been refused with and ask
    whether the result is one of them. The cost is that a reworded SDK stops matching —
    which is why the tests drive the real provider rather than a stand-in, so a
    rewording fails them rather than silently restoring the defect.

    ## Reachable, not merely nameable

    Those templates are not four standing alternatives. The provider tests the names in
    a fixed order and returns on the first one that fails, so each argument shape leaves
    exactly one branch reachable — or one pair, when both names were supplied and the
    lookups are still ahead. Only a blank name reaches "cannot be empty"; only a name
    that was actually supplied reaches "not found".

    So the set follows that order rather than being the union of everything the module
    can say, and the difference is not pedantry. A resource whose *content* is the
    sentence ``Error: Resource name cannot be empty.`` was read by a call that named
    it, and a call that named it could never have been refused with that sentence.
    Under a union, the successful read of that resource is recorded as a failure: the
    original defect again, in a smaller and much harder place to see it.
    """
    args = arguments if isinstance(arguments, dict) else {}
    skill = str(args.get("skill_name", "") or "")
    if _blank(skill):
        return {"Error: Skill name cannot be empty."}

    subject = _RETURNED_ERROR_SUBJECTS.get(name)
    if subject is None:
        return {f"Error: Skill '{skill}' not found."}

    key, noun = subject
    value = str(args.get(key, "") or "")
    if _blank(value):
        # The sibling name is tested before the skill is looked up, so this is the only
        # sentence the call can reach: "skill not found" is behind a check it never got to.
        return {f"Error: {noun} name cannot be empty."}
    return {
        f"Error: Skill '{skill}' not found.",
        f"Error: {noun} '{value}' not found in skill '{skill}'.",
    }


def _returned_error(name: str, arguments: Any, result: Any) -> str:
    """The failure a skills call *returned* rather than raised, or ``""``.

    Applied to the skills surface only, and that restriction is the point. The toolbox
    reaches its tools over MCP, where failure has a structured signal — ``isError`` on
    the result — that the framework already turns into a ``ToolExecutionException``, so
    a toolbox failure raises and lands on ``tool_call``'s except branch with its real
    type. Second-guessing that with a string match would mean an MCP server whose
    *successful* output happens to start with "Error:" gets recorded as a failure, which
    trades a defect for its mirror image. Here the returned string *is* the framework's
    documented error contract, so matching it is reading the contract, not guessing.

    The prefix is only a cheap first question; the answer is the exact-sentence match
    below it. A resource or a script is free to return content that starts this way,
    and on this path that content is a success.
    """
    text = _returned_text(result)
    if not text.startswith(_RETURNED_ERROR_PREFIX):
        return ""
    return text if text in _returned_refusals(name, arguments) else ""


async def record_tool_selection(context: Any, call_next: Any) -> None:
    """Record *which* tool the model chose, out of what, before it runs.

    This is the ``tool_selection`` lifecycle stage on the live path, and it is a
    genuinely different measurement from ``tool_execution``. By the time a tool is
    executing, the thing a reviewer wants to know has already been thrown away: how many
    tools were on offer when this one was picked, and whether the name the model asked
    for is one this application actually publishes.

    ``call_next()`` is deliberately **outside** the stage span. Wrapping it would make
    the selection stage's duration the execution's duration plus framework overhead, and
    a lifecycle dashboard would then report that choosing a tool takes as long as running
    one. Selection is an instant; what the span carries is the *facts* of the choice and
    the one check that belongs at that instant.

    That check is not decoration. The framework's ``terminate_on_unknown_calls`` defaults
    to ``False``, so a model can request a function that is not in the tool map and the
    loop will simply report the miss back to it and continue. Silent by default, and
    worth a guardrail record: a name this application publishes from nowhere is either a
    hallucinated tool or an instruction that got through, and both are things to see.

    "Publishes" now has three halves, and the span says which one a call came from.
    :data:`tools.REGISTRY` is the image: pricing, itinerary writes, the booking gate,
    everything under this repository's tests. :data:`_TOOLBOX_TOOLS` is whatever the
    Foundry toolbox handed over when it connected, which can change between two runs of
    the same build. :data:`SKILL_TOOLS` is how the model asks for a skill body it has
    only seen the description of. Recording ``source`` is what lets a reviewer ask the
    question that only matters once a governed surface exists: how much of this turn was
    the image, and how much was the platform.

    Kept as a plain function for the same reason as :func:`record_chat_call` — so the
    behaviour is testable with no framework installed.
    """
    function = getattr(context, "function", None)
    name = str(getattr(function, "name", "") or "unknown")
    offered = getattr(context, "tools", None)
    from_toolbox = name in _TOOLBOX_TOOLS
    from_skills = name in SKILL_TOOLS
    from .orchestration import DELEGATIONS
    # Orchestration tools exist only in their composition: the delegations in multi-agent
    # mode and Decision-1's ``rank_candidates`` when Decision is enabled. Name first, so
    # the settings are consulted only for the names they govern.
    from_specialist = name in DELEGATIONS and settings().multi_agent
    from_decision = name == "rank_candidates" and settings().decision_enabled
    if from_specialist:
        source, fallback_capability = "specialist", "delegation"
    elif from_decision:
        source, fallback_capability = "decision", "ranking"
    elif from_toolbox:
        source, fallback_capability = "toolbox", "web_context"
    elif from_skills:
        source, fallback_capability = "skills", "skill_disclosure"
    else:
        source, fallback_capability = "image", ""
    with telemetry.stage(
        "tool_selection",
        tool=name,
        # The size of the choice space at the moment of choosing. ``context.tools`` is
        # the framework's *live, mutable* list, so this is what the model actually saw
        # on this iteration rather than what was registered at build time.
        selected_from=len(offered) if offered is not None else len(tools.REGISTRY),
        selector="model",
        capability=tools.CAPABILITY.get(name, fallback_capability),
        source=source,
    ):
        if name not in tools.REGISTRY and not (from_toolbox or from_skills or from_specialist or from_decision):
            telemetry.guardrail_event(
                "unknown_tool_selected", action="recorded", tool=name,
                detail="model requested a function this application does not publish",
            )

    if not (from_toolbox or from_skills):
        # An in-image tool records its own execution from inside its own body, where the
        # domain outcome is known. Wrapping it here as well would put two ``tool`` records
        # in the event log for one call, and every number in this repository is counted
        # off that log — so the double would land in the KPI tool counts, in the cost per
        # tool call, and in the tool-success rate, all at once.
        await call_next()
        return

    # The platform surfaces are the other half of that sentence. Nothing in this image
    # runs inside ``WebIQ___news`` or ``load_skill``; the toolbox and the skills execute on
    # the platform, so there is no body to record from and the event log had a *selection*
    # for them and no *execution*.
    #
    # How that stayed invisible is worth naming, because it is the same trap as the dead
    # limit above. The framework emits its own ``execute_tool`` span either way, so the
    # portal showed the call, with a duration, under the right trace. Everything derived
    # from the event log — ``tool_call_count`` in the API response, the KPI tools-per-turn
    # and cost-per-tool figures, and every evaluation metric that filters on
    # ``kind == "tool"`` — counted zero for a turn that reached the live web. A deployed
    # turn that used the toolbox reported using no tools at all, and the two sinks
    # disagreed without either of them looking wrong.
    requested_format = _pin_web_content_format(context) if from_toolbox else ""
    arguments = getattr(context, "arguments", None)
    with telemetry.tool_call(
        name,
        # Behind the same gate the span uses. A toolbox web query is the traveller's own
        # words, and the event log is the sink that gets copied into notebooks and reports.
        dict(arguments) if isinstance(arguments, Mapping) and settings().record_content else {},
    ) as outcome:
        # Before the call, not after. Which surface a tool came from is known here and
        # does not depend on how the call ends — and a toolbox timeout is exactly the
        # record an analyst most wants to attribute to the toolbox.
        outcome["source"] = source
        outcome["capability"] = tools.CAPABILITY.get(name, fallback_capability)
        if requested_format:
            outcome["content_format_requested"] = requested_format
        await call_next()
        returned = (
            _returned_error(name, arguments, getattr(context, "result", None))
            if from_skills
            else ""
        )
        if returned:
            # The two fields every in-image tool already sets for a failure, so the
            # evaluators, the judge and the activity feed need no new case: they read
            # ``status`` and ``error_code`` and this is now one more thing that fills
            # them. The call still returns its text to the model untouched — what
            # changed is only that the record stopped calling it a success.
            outcome["status"] = "error"
            outcome["error_code"] = "skill_unavailable"
            if settings().record_content:
                # Behind the same gate as the arguments above, and for the same reason:
                # the sentence names the skill the *model* asked for, so it is model
                # authored content and belongs off the record when content is off.
                outcome["message"] = returned[:200]


def tool_selection_middleware() -> Any:
    """The above, as something the function-invocation seam will actually run.

    Subclassing ``FunctionMiddleware`` rather than duck-typing, for the reason spelled
    out on :func:`telemetry_middleware`: the framework places middleware by base class
    or by the annotation on the first parameter, and anything it cannot place is
    installed as agent-level middleware and then never invoked at this seam.
    """
    from agent_framework import FunctionInvocationContext, FunctionMiddleware

    class ToolSelectionMiddleware(FunctionMiddleware):
        async def process(self, context: FunctionInvocationContext, call_next: Any) -> None:
            await record_tool_selection(context, call_next)

    return ToolSelectionMiddleware()


def invocation_limits() -> dict[str, Any]:
    """The tool-calling loop's limits, as the framework expects to receive them.

    Separated from :func:`build_agent` so the mapping is assertable without credentials
    or a framework import, because the failure mode being guarded against here is
    specifically a *silent* one.

    Until this existed, ``AC_MAX_TOOL_ITERATIONS`` and ``AC_REQUEST_TIMEOUT_S`` were
    read into the settings object, documented in ``.env.example``, and consumed by
    nothing. The loop ran under the framework's defaults: 40 round-trips, no wall-clock
    budget, and no cap at all on total tool executions. That is a worse class of bug
    than a dead feature flag. A dead flag describes a feature that was never built; a
    dead *limit* describes a control the operator believes they have, and the belief is
    the dangerous part — the number is in the config, it is in the documentation, and
    nothing in the running system has ever read it.
    """
    cfg = settings()
    return {
        "max_iterations": cfg.max_tool_iterations,
        "max_function_calls": cfg.max_tool_calls,
        "max_duration_seconds": cfg.request_timeout_s,
        # Unknown names are recorded by ``record_tool_selection`` and reported back to
        # the model rather than raising. Terminating the turn on a hallucinated tool
        # name would convert a recoverable miss — the model tries again with a real
        # one — into a failed turn for the traveller.
        "terminate_on_unknown_calls": False,
    }


def _token_count(usage: Any, *names: str) -> int:
    """One token field, whether usage is a mapping or an object.

    This is the whole reason the counts were zero on every live turn. The framework
    exposes ``ChatResponse.usage_details`` as a **dict**, and ``getattr`` on a dict
    returns the method or nothing — never the entry. Reading it with attribute access
    is not a near-miss that loses precision, it is a lookup that cannot succeed, and it
    fails the same silent way a missing provider field does: ``0``.

    Both access styles are kept because both really occur. The response object carries
    a dict; the provider payload underneath it (``raw_representation.usage``) carries a
    typed object with different field names again.
    """
    for name in names:
        value = usage.get(name) if isinstance(usage, Mapping) else getattr(usage, name, None)
        if value:
            return int(value)
    return 0


def _usage_of(context: Any) -> tuple[int, int]:
    """Pull (input, output) tokens off whatever the middleware context exposes.

    Defensive by design. Usage lives in different places across framework versions and
    across providers, and a missing field must degrade to ``(0, 0)`` rather than raise —
    losing a cost datapoint is a gap in a report, losing the turn is an outage.

    That tolerance is also the hazard: ``(0, 0)`` is indistinguishable from a model call
    that genuinely cost nothing, so the fallback that protects the turn is the same
    fallback that hides a broken reader. It did, for the whole life of this module.
    ``test_agent.py`` pins the two shapes seen in practice so the next framework upgrade
    fails a test instead of quietly zeroing the ROI ledger.

    The provider payload is searched too, and last: it is the most likely to keep
    reporting usage when a wrapper stops, and the least stable to depend on first.

    One known imprecision, deliberately not folded into the rate: the input count
    includes cached prompt tokens, which bill at a discount. On a tool-calling turn the
    cache hit is routinely over 90%, so the estimate is an upper bound rather than a
    midpoint. It is labelled estimated everywhere it surfaces.
    """
    result = getattr(context, "result", None)
    holders = (
        result,
        getattr(context, "response", None),
        context,
        getattr(result, "raw_representation", None),
    )
    for holder in holders:
        if holder is None:
            continue
        usage = getattr(holder, "usage_details", None) or getattr(holder, "usage", None)
        if usage is None:
            continue
        inp = _token_count(usage, "input_token_count", "prompt_tokens", "input_tokens")
        out = _token_count(usage, "output_token_count", "completion_tokens", "output_tokens")
        if inp or out:
            return inp, out
    return 0, 0


async def build_agent(stack: AsyncExitStack, *, streamed_outcomes: bool = False) -> Any:
    """Construct the concierge. Caller owns the credential's lifetime via ``stack``.

    ``streamed_outcomes`` is for the hosted agent, whose host reads the coordinator's
    stream directly: a failed or stopped streamed turn then ends with the store-reconciled
    reply instead of an exception. The API leaves it off and settles failures itself.
    """
    from agent_framework import Agent
    from agent_framework.foundry import FoundryChatClient
    from azure.identity.aio import DefaultAzureCredential

    # Nothing has been observed about this build yet, and the previous build's states
    # are not evidence about this one. Cleared before the configuration check so a build
    # that dies on missing configuration leaves ``/api/health`` saying ``not_built``
    # rather than repeating what some earlier, unrelated build managed to attach.
    #
    # The tool names go with the states, and for the same reason. They are one
    # observation reported in two fields — ``toolbox`` says whether a toolbox was
    # entered, ``toolbox_tools`` says what it contributed — and clearing only the first
    # left the snapshot self-contradicting: ``not_built`` beside a populated list of
    # names that no longer came from anywhere. :func:`build_toolbox` clears them too, but
    # it is not reached on this path; a build that dies on configuration never gets that
    # far, which is precisely when the stale names survived.
    _COMPOSITION.clear()
    _TOOLBOX_TOOLS.clear()

    cfg = settings()
    missing = cfg.missing(for_live_agent=True)
    if missing:
        raise RuntimeError(
            "Cannot build the agent — missing configuration: "
            + ", ".join(missing)
            + ". Copy .env.example to .env and fill it in, or set AC_OFFLINE=1 to run "
            "against the local planner with no Azure dependency."
        )

    credential = await stack.enter_async_context(DefaultAzureCredential())
    def client_factory() -> Any:
        return FoundryChatClient(
            project_endpoint=cfg.project_endpoint, model=cfg.model, credential=credential,
            allow_preview=True,
            middleware=[telemetry_middleware(), tool_selection_middleware()],
            function_invocation_configuration=invocation_limits(),
        )

    client = client_factory()

    # The platform half. Each one is optional, each one degrades to absence, and each
    # one is attached to the caller's stack so it closes with the credential it uses.
    toolbox = await build_toolbox(stack, credential)
    skills = build_skills_provider(toolbox)
    memory = await build_memory_provider(stack, credential)
    providers = [p for p in (skills, memory) if p is not None]

    prompt = instructions.load(cfg.prompt_variant)
    decisions = None
    if cfg.decision_enabled:
        import httpx
        from .decision import DecisionClient

        http = await stack.enter_async_context(httpx.AsyncClient(
            timeout=cfg.decision_timeout_s, follow_redirects=False,
        ))
        decisions = DecisionClient(cfg, credential, http)
        _observed("decision", "entered")
    if cfg.multi_agent:
        from .orchestration import build_coordinator, streamed_turn_outcome

        outer = [streamed_turn_outcome(
            seconds=cfg.request_timeout_s, steps_observable=decisions is not None,
        )] if streamed_outcomes else []
        agent = build_coordinator(
            client, prompt, build_tools(), agent_factory=Agent, client_factory=client_factory,
            identity={"id": cfg.agent_id, "name": cfg.agent_name},
            providers=providers, toolbox=toolbox,
            extra_coordinator_tools=frozenset(_TOOLBOX_TOOLS | set(SKILL_TOOLS) if skills is not None else _TOOLBOX_TOOLS),
            max_calls=cfg.max_tool_calls, seconds=cfg.request_timeout_s, decisions=decisions,
            outer_middleware=outer,
        )
        _observed("orchestration", "entered")
    else:
        from .orchestration import streamed_turn_outcome

        agent = Agent(
            client,
            prompt,
            # id is the platform's canonical ``<name>:<version>``; name stays bare because
            # that is what the portal groups by and what a person reads.
            id=cfg.agent_id,
            name=cfg.agent_name,
            description=(
                "Travel concierge: destination discovery, flights, hotels, activities, "
                "itinerary building, budgeting and sandbox booking."
            ),
            # In-image tools first. The list is ordered, the registry is the part that must
            # not move, and a toolbox that publishes a colliding name should lose.
            tools=[*build_tools(), toolbox] if toolbox is not None else build_tools(),
            context_providers=providers or None,
            middleware=[streamed_turn_outcome(
                seconds=cfg.request_timeout_s, steps_observable=False,
            )] if streamed_outcomes else None,
            # Ask the service to hold the conversation. Without this the framework attaches
            # an in-memory history provider and the thread lives in this process — fine
            # until the app scales to zero between two turns, or the second turn lands on
            # one of the other two replicas, at which point "book that one" arrives with
            # nothing in front of it. With it, the service returns a conversation id that
            # ``conversation.py`` persists, and any replica can pick the thread back up.
            #
            # This is what makes the durable half a pointer rather than a transcript, which
            # is the property the ``sessions`` container's retention note depends on.
            default_options={"store": True},
        )
    logger.info(
        "agent %r built | model=%s | prompt=%s | %d chars of instructions | "
        "toolbox=%s (%d tools) | skills=%d | memory=%s",
        cfg.agent_id, cfg.model, cfg.prompt_variant, len(prompt),
        cfg.toolbox_name if toolbox is not None else "off", len(_TOOLBOX_TOOLS),
        len(SKILLS) if skills is not None else 0,
        cfg.memory_store_name if memory is not None else "off",
    )
    # One record of what the agent is actually made of, at the one moment it is known.
    # ``toolbox_active`` is what was asked for; ``toolbox`` is what answered. A run where
    # those two disagree is the case this event exists to make visible — for either part,
    # which is why ``degraded`` covers the memory store as well and not only the toolbox.
    #
    # The three ``*_state`` fields are the finer grain :func:`composition` publishes, so
    # a query can tell "never asked for" from "asked for and refused" from "connected
    # and contributed nothing" without having to infer it from the name fields.
    observed = composition()
    telemetry.business_event(
        "agent_surface",
        agent=cfg.agent_name,
        image_tools=len(tools.REGISTRY),
        toolbox=cfg.toolbox_name if toolbox is not None else "",
        toolbox_tools=len(_TOOLBOX_TOOLS),
        skills=len(SKILLS) if skills is not None else 0,
        memory_store=cfg.memory_store_name if memory is not None else "",
        toolbox_state=observed["toolbox"],
        skills_state=observed["skills"],
        memory_state=observed["memory"],
        degraded=bool(
            (cfg.toolbox_active and toolbox is None)
            or (cfg.memory_active and memory is None)
        ),
    )
    return agent


#: How much of a request body the consent extractor will hold. A conversation is
#: kilobytes; past this it is not something a person typed, and the consequence of
#: giving up is a refused booking rather than an allowed one.
_CONSENT_BODY_LIMIT = 1_000_000

#: Keys an agent-protocol body uses for the text of a message. Checked in order.
_TEXT_KEYS = ("text", "content", "input_text", "value")


def _last_user_message(body: bytes) -> str:
    """The most recent thing the human said, dug out of an agent-protocol request body.

    Accepts the Responses protocol's string ``input``, or the last user message in
    its explicit input list. Legacy message envelopes are walked in document order.
    Metadata beside an explicit ``input`` cannot replace the current user's words.

    Deliberately **not** "the body, decoded". A request body carries the conversation so
    far, and any earlier assistant turn or tool result inside it may contain the word
    "yes" — including one an attacker wrote into a hotel description that the model then
    quoted back. Scanning the whole body would promote that attacker's text to the
    traveller's consent, which is the precise failure this function exists to prevent.

    Returns ``""`` on anything it cannot read. That is a refusal, not a default: the
    caller treats an empty result as "no evidence a human agreed".
    """
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""

    if isinstance(payload, dict) and "input" in payload:
        user_input = payload["input"]
        if isinstance(user_input, str):
            return user_input if user_input.strip() else ""
        if not isinstance(user_input, list):
            return ""
        payload = user_input

    found: list[str] = []

    def text_of(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            # Multi-part content. Join the text parts and ignore images and the rest;
            # a part this does not understand contributes nothing rather than being
            # stringified into something that might read as agreement.
            parts = [text_of(p) for p in content]
            return " ".join(p for p in parts if p)
        if isinstance(content, dict):
            for key in _TEXT_KEYS:
                value = content.get(key)
                if isinstance(value, str):
                    return value
                if isinstance(value, list):
                    return text_of(value)
        return ""

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            role = node.get("role")
            if isinstance(role, str) and role.lower() == "user":
                said = text_of(node.get("content", node.get("text", "")))
                if said.strip():
                    found.append(said)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return found[-1] if found else ""


class UserScopeMiddleware:
    """Bind each HTTP request to a traveller and a session before anything runs.

    The traveller id comes from :func:`identity.resolve`, which decides what counts as
    an answer: a platform-validated principal, a token this process checked, or — only
    when the deployment is configured to be anonymous — the header the caller asserted.
    The three modes and their trust arguments live in that module's docstring, not here.

    This is middleware and not a tool argument on purpose, and that was true even while
    the id was unverified. Every itinerary, confirmation, booking and stored preference
    in this system is partitioned on the traveller id; a traveller id the *model* can
    choose is an account-takeover primitive with a booking button attached.
    Authentication closes a second hole — a traveller id the *caller* can choose — and
    neither substitutes for the other.

    It also takes the traveller's own words off the wire and publishes them for the
    turn, for the booking gate to read. Same reasoning, one step further: consent the
    model can assert is a spending primitive.

    A request that cannot be identified is refused here, before the framework's endpoint
    sees it. Refusing at the edge is the point: this middleware wraps a server whose
    routes are the framework's, so there is no per-handler place to put the check and no
    guarantee a future framework version would keep the one we chose.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            try:
                caller = identity.resolve(headers)
            except identity.AuthError as exc:
                await self._refuse(send, exc)
                return
            user = caller.user_id
            store.set_current_user(user)
            # An absent session header means the Playground or a direct API call.
            # ``bind_session`` degrades it to a stable per-traveller ``anon-`` bucket
            # rather than either extreme: empty would put every header-less caller in
            # one shared offer-cache keyspace, and a fresh id per request would make
            # every turn its own session and read as a catastrophic conversion rate.
            telemetry.bind_session(headers.get(CLIENT_SESSION_HEADER, ""), user)
            # Who a payment would be for, from the same verified identity. A demo caller
            # is bound as unverified, which the real payment rail refuses; the session is
            # the one just bound, so an ``anon-`` bucket is refused too.
            payment_principal.bind(caller, telemetry.current_context().session_id)
            # Cleared per request. A hosted replica serves many travellers on one task,
            # and consent evidence surviving into the next request would be the worst
            # possible cross-user leak: someone else's "yes".
            policy.note_turn_message("")
            policy.note_input_signals(())
            if scope.get("method", "").upper() in ("POST", "PUT", "PATCH"):
                receive = await self._record_consent(receive)
        await self.app(scope, receive, send)

    @staticmethod
    async def _refuse(send: Any, exc: identity.AuthError) -> None:
        """Answer the refusal here rather than raising into the framework's handler.

        One implementation, shared with the API's own edge middleware, because the two
        surfaces refusing differently is how a client ends up with code that handles
        authentication failure on one of them.
        """
        await identity.refuse_asgi(send, exc)

    @staticmethod
    async def _record_consent(receive: Any) -> Any:
        """Buffer the request body, take the traveller's words out of it, replay it.

        The API path gets this for free — it has a typed request model and hands the
        message to the planner, which records it. The hosted agent has no such seam:
        the request goes straight into the framework's own endpoint, and by the time any
        code of ours runs, the only account of what the traveller said is the model's.

        So it is taken here, from the bytes, before anything has had a chance to
        summarise them. The messages are replayed verbatim rather than reconstructed,
        so the framework sees exactly the stream it would have seen — including a
        ``http.disconnect`` arriving mid-body.
        """
        buffered: list[dict[str, Any]] = []
        body = bytearray()
        while True:
            message = await receive()
            buffered.append(message)
            if message.get("type") != "http.request":
                break                                   # disconnect: nothing to read
            body += message.get("body", b"") or b""
            if not message.get("more_body", False):
                break
            if len(body) > _CONSENT_BODY_LIMIT:
                # Stop copying and let the rest stream through ``replay``'s fallthrough.
                # No message is recorded, so a booking on this request is refused —
                # giving up here can only ever refuse, never allow.
                body = bytearray()
                break

        said = _last_user_message(bytes(body)) if body else ""
        if said:
            check = policy.check_user_input(said)
            policy.note_input_signals(check.get("signals") or ())
            policy.note_turn_message(check.get("text") or "")

        pending = list(buffered)

        async def replay() -> dict[str, Any]:
            if pending:
                return pending.pop(0)
            return await receive()

        return replay
