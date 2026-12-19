"""The HTTP surface the web UI talks to.

## Why there are two entry points

``host.py`` serves the Foundry-hosted agent: the Responses protocol, on the platform's
terms, for anything that speaks to agents natively — the Playground, another agent, an
orchestration layer. This module serves the *product*: a chat endpoint, a trace
endpoint, a KPI endpoint, and the static UI, shaped for a browser.

They are different surfaces over the same :class:`planner.Concierge`, and neither
proxies the other. A UI that called the hosted agent over HTTP would put the Foundry
gateway in the path of every keystroke and lose the per-turn trace correlation that
makes the demo worth watching.

## What this module refuses to do

* **Take the shopper's identity from the request body.** It comes from a header, or it
  is the configured demo shopper. A user id the client can set is an account-takeover
  primitive with a checkout button attached, and it does not stop being one because
  the client is our own UI.
* **Run two turns in one session at once.** Serialised per session. The checkout gate
  is a two-step protocol over shared state; interleaving turns makes its behaviour a
  function of scheduling, which is not a property you want in a payment flow. A streamed
  message waits for an earlier turn only as long as its own deadline allows, then
  reports that it was not started.
* **Stream anything the trace does not contain.** The activity feed is projected from
  the same telemetry records the KPI report and the traces read, through an allow-list.
  The UI cannot display a tool call that did not happen, and cannot display a field
  nobody decided was safe to show.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
# Starlette's, deliberately: ``fastapi.HTTPException`` is a subclass, and the body parser
# raises the parent. See ``_explain_unreadable_body``.
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import activity, eventstore, feedback, identity, kpi, offercache, payments, planner, store, telemetry, turns
from . import outcome as outcomes
from .payments import principal as payment_principal
from .activity import PUBLIC_EVENT_FIELDS as PUBLIC_EVENT_FIELDS, public_event as _public_event
from .agent import (
    CLIENT_SESSION_HEADER,
    CLIENT_USER_HEADER,
    PLATFORM_USER_HEADER,
    composition,
)
from .config import settings

logger = logging.getLogger(__name__)

#: How often the streaming endpoint checks for new telemetry records, in seconds. Fast
#: enough that tool calls appear to land live; slow enough that a 20-tool turn does not
#: spend more time polling than working.
STREAM_POLL_S = 0.05

#: Backstop on a streamed turn, past the concierge's own budget (``AC_REQUEST_TIMEOUT_S``).
#: The margin is what lets a turn that used its whole budget still stop, reconcile and
#: send its final frame; a backstop equal to the budget cut that frame off.
STREAM_GRACE_S = 30.0
#: Below the 240-second request limit of the Azure Container Apps ingress.
STREAM_CEILING_S = 225.0
#: How long a cancelled turn gets to unwind before its outcome is read from the store.
STREAM_CANCEL_WAIT_S = 5.0
#: The Azure Container Apps ingress closes a request this long after it arrived. Every
#: frame, the last one included, has to be written before then.
STREAM_INGRESS_S = 240.0
#: Kept back from the ingress limit for writing the final frame.
STREAM_FRAME_MARGIN_S = 5.0
#: The longest a stopped stream waits on the store for its outcome; less when the ingress
#: limit is nearer. Running out answers ``unknown``, never "not committed".
STREAM_RECONCILE_S = 10.0


def stream_timeout_s() -> float:
    return min(settings().request_timeout_s + STREAM_GRACE_S, STREAM_CEILING_S)

# --------------------------------------------------------------------------------
# Request / response models
# --------------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = Field(default="", max_length=64)

    # Note what is *not* here: user_id. See the module docstring.


class ResetRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)


class AssuranceIntake(BaseModel):
    """The browser's hand-over of Visa's consumer-authentication result.

    Names the hold and what the consumer authenticated for, and carries the ceremony's
    result. Nothing here names an amount, a merchant, a card or a person: those come from
    the server's own record of the hold, for the caller the request authenticated.
    """

    session_id: str = Field(min_length=1, max_length=64)
    hold_id: str = Field(min_length=1, max_length=64)
    intent: str = Field(pattern=r"^(create|cancel)$")
    result: dict[str, Any] = Field(default_factory=dict)


class PaymentMaintenance(BaseModel):
    """A manual request about one of the caller's own purchases.

    ``reference`` is the cart id; empty means this conversation's current cart. Nothing
    here names an amount, a card, a payment or a person: the caller is the request's own
    identity, and every record touched must belong to them.
    """

    session_id: str = Field(min_length=1, max_length=64)
    reference: str = Field(default="", max_length=64)


#: How long shutdown waits for a cancelled readiness probe to unwind.
PROBE_UNWIND_S = 5.0


class FeedbackRequest(BaseModel):
    """One human judgement on one turn.

    Note what the client is *not* asked for: the trace id and the span id. They are
    resolved server-side from the turn id against this process's own telemetry, which
    is what confines a caller to annotating turns it was actually served. A body that
    carried them would make the endpoint a way to write arbitrary annotations onto
    anyone's traces, and it would look completely reasonable.

    "Served by this process" was not a tight enough confinement on its own: ``turn_id``
    is the only thing in this body that names anything, and the lookup used to ignore
    who the turn belonged to — so a guessed id returned another shopper's trace and
    span, and this endpoint wrote a rating onto them. It is now owner-scoped; see
    :func:`telemetry.turn_trace_ids`.
    """

    turn_id: str = Field(min_length=1, max_length=64)
    metric: str = Field(min_length=1, max_length=64)
    score: float
    session_id: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=1000)


# --------------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------------

class _IdentityMiddleware:
    """Resolve the caller once, at the edge, for every ``/api`` route.

    The per-handler alternative — a ``_caller(request)`` call at the top of each
    function — was what this had, and it is the wrong shape for a security control: it
    is correct only as long as nobody adds a route and forgets, the failure is silent,
    and four of the routes here *had* forgotten. Middleware inverts that. A new route is
    authenticated by default and has to be named in :attr:`PUBLIC` to escape, which is a
    visible, reviewable line in a diff.

    Pure ASGI rather than ``@app.middleware("http")``, which is sugar for Starlette's
    ``BaseHTTPMiddleware``. That class buffers the response through an internal queue and
    breaks server-sent events; ``/api/chat/stream`` is server-sent events, and the
    breakage is a UI that shows nothing until the turn finishes rather than an error.

    Installed *before* the CORS block so that CORS ends up outermost —
    ``add_middleware`` inserts at position 0 and the stack is built in reverse, so the
    last one added runs first. That ordering is what makes a 401 arrive at the browser
    as a 401 rather than as an opaque cross-origin failure with no server-side trace.
    """

    #: The two ``/api`` paths that answer without an identity.
    #:
    #: ``/api/health`` is what an operator reads to find out *that* authentication is
    #: misconfigured — requiring authentication to reach it makes the single diagnostic
    #: useless at exactly the moment it is needed. It returns configuration and counts,
    #: and no shopper data.
    #:
    #: ``/api/auth`` is the same argument for the person rather than the operator: it is
    #: the endpoint a browser reads *because* it was refused, and one that answered "here
    #: is how to sign in" only to callers who already had could never be used to recover
    #: from not having. It returns the mode, the attestation and two relative URLs — no
    #: tenant, no application registration, no issuer, and nothing about any other
    #: shopper.
    PUBLIC = frozenset({"/api/health", "/api/auth"})

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/") or path in self.PUBLIC:
            # Everything outside ``/api`` is the built static UI: HTML, JavaScript and
            # CSS that are identical for every shopper and contain none of their data.
            # Gating them would mean serving a login page from somewhere else.
            await self.app(scope, receive, send)
            return
        try:
            caller = identity.resolve(Headers(scope=scope))
        except identity.AuthError as exc:
            await identity.refuse_asgi(send, exc)
            return
        # ``request.state`` reads this dict. Stashed rather than re-resolved per handler
        # because in bearer mode resolving means verifying a signature, and doing that
        # twice per request is pure cost for an answer that cannot have changed.
        scope.setdefault("state", {})["caller"] = caller
        await self.app(scope, receive, send)


def _caller(request: Request) -> identity.Identity:
    """The shopper this request belongs to, and how much that answer is worth.

    Normally just reads what :class:`_IdentityMiddleware` already worked out. The
    fallback path exists for the case where this app is mounted without that middleware
    — a test constructing routes directly, or a future embedding — and it fails the same
    way rather than quietly returning the demo shopper.

    Headers only, never the body — see ``identity.py`` for what each mode trusts and
    why. This function's whole job is to turn :class:`identity.AuthError` into the
    HTTP status it carries, so that every handler can treat an identity as a fact.
    """
    resolved = getattr(request.state, "caller", None)
    if isinstance(resolved, identity.Identity):
        return resolved
    try:
        return identity.resolve(request.headers)
    except identity.AuthError as exc:
        raise HTTPException(
            status_code=exc.status,
            detail={"error": exc.code, "message": exc.detail},
        ) from exc


def _bind_payment_caller(request: Request, session_id: str) -> identity.Identity:
    """Bind a payment request the way a turn is bound: the caller from the request's own
    identity, to the named conversation, for the payment rail, telemetry and the store."""
    caller = _caller(request)
    payment_principal.bind(caller, session_id)
    telemetry.bind_session(session_id, caller.user_id)
    store.set_current_user(caller.user_id)
    return caller


def _user_of(request: Request) -> str:
    """Just the shopper id, for handlers that do not need the provenance."""
    return _caller(request).user_id


# --------------------------------------------------------------------------------
# Session serialisation
# --------------------------------------------------------------------------------

class SessionBusy(Exception):
    """An earlier turn in this conversation still held the session at the end of the wait."""


class _SessionLocks:
    """One lock per session, created on demand and dropped when idle.

    A plain ``dict[str, Lock]`` leaks a lock per session id for the life of the
    process, and session ids come from the client. The reference count means the map
    only ever holds locks that are actually contended.
    """

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._waiters: dict[str, int] = defaultdict(int)

    async def acquire(self, session_id: str, *, wait_s: float | None = None) -> Callable[[], None]:
        """Take the session, waiting at most ``wait_s`` (no limit when ``None``).

        Returns the release, which is idempotent. A lock that is free is taken even when
        no wait is left. ``SessionBusy`` when another turn still holds it at the end of
        the wait; waiting never disturbs that turn.
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        self._waiters[session_id] += 1
        try:
            if wait_s is None:
                await lock.acquire()
            else:
                async with asyncio.timeout(max(0.0, wait_s)):
                    await lock.acquire()
        except TimeoutError:
            self._leave(session_id)
            raise SessionBusy(session_id) from None
        except BaseException:
            self._leave(session_id)
            raise
        released = False

        def release() -> None:
            nonlocal released
            if not released:
                released = True
                lock.release()
                self._leave(session_id)

        return release

    @asynccontextmanager
    async def __call__(self, session_id: str) -> AsyncIterator[None]:
        release = await self.acquire(session_id)
        try:
            yield
        finally:
            release()

    def _leave(self, session_id: str) -> None:
        self._waiters[session_id] -= 1
        if self._waiters[session_id] <= 0:
            self._waiters.pop(session_id, None)
            self._locks.pop(session_id, None)


def _same_origin(url: str) -> str:
    """A sign-in address this process is willing to hand a browser, or ``""``.

    What is published by ``/api/auth`` ends up in ``window.location.assign``, so an
    absolute URL here would be an open redirect wearing a sign-in button: a shopper who
    clicked *Sign in* could be taken to a page that merely resembles one, having done
    exactly what the application told them to. The login really is beside this container,
    so requiring a same-origin path costs nothing and removes the question entirely.

    ``//elsewhere`` is refused along with the rest — it reads like a path and is
    protocol-relative, which is the form this check exists to catch.

    So are three spellings of it that this check used to pass, because what it tested
    was not what a browser parses:

    * ``/\\evil.example`` — the URL parser treats a backslash in the authority position
      as a forward slash, so this *is* ``//evil.example``.
    * ``/<TAB>/evil.example`` and ``/<LF>/evil.example`` — TAB, LF and CR are stripped
      from a URL before it is parsed, so the two slashes meet and this is again
      ``//evil.example``.

    Both start with one ``/`` and neither starts with ``//``, which is the whole of what
    the old condition asked. The rule now is positive: a path, and nothing in it that
    changes meaning on the way into the parser.
    """
    if not url.startswith("/"):
        return ""
    # Rejected anywhere in the string, not merely at the front. A browser removes these
    # before parsing, so ``/a<TAB>b`` and ``/ab`` are the same address and only one of
    # them is the one being checked. Nothing legitimate here contains them: this value
    # is a path built by the deployment, not user text.
    if any(c in url for c in "\\\t\n\r"):
        return ""
    return "" if url.startswith("//") else url


# --------------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------------

def create_app() -> FastAPI:
    # Only the values FastAPI needs at construction time are read here. Every handler
    # calls ``settings()`` itself — capturing the dataclass in the closure would pin
    # this app to the configuration that existed when it was built, which is wrong under
    # ``reset_settings()`` and silently wrong in the test suite.
    boot = settings()
    session_lock = _SessionLocks()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings()
        # Before anything can serve a request. A deployment configured to accept the
        # caller's word for who they are is the one failure mode where starting
        # successfully is worse than not starting: nothing looks wrong until somebody
        # reads another shopper's orders.
        problem = identity.startup_problem()
        if problem:
            raise RuntimeError(problem)
        telemetry.configure()
        # Every replica's events for the KPI drawer, when the store is durable: a replica's
        # own log is a file on its own disk and goes when it scales to zero.
        await eventstore.start()
        stack = AsyncExitStack()
        app.state.stack = stack
        app.state.concierge = await planner.concierge(stack)
        mode = app.state.concierge.mode
        logger.info(
            "%s API ready | mode=%s | auth=%s | model=%s | prompt=%s",
            cfg.solution_title, mode,
            # In the banner because "which shopper am I" is the first question anyone
            # debugging a missing cart asks, and "everyone is the demo shopper" is the
            # answer often enough to be worth one word on line one.
            identity.mode() + ("" if identity.verifies_identity() else " (anonymous)"),
            # Not ``cfg.model`` unconditionally. A banner reading "mode=offline |
            # model=gpt-5.4" is the same untruth the event records were fixed for, and
            # it is the first line anyone reads when working out why a latency or
            # quality number looks the way it does.
            cfg.model if mode == "live" else "rule-based planner",
            cfg.prompt_variant,
        )
        # One look at the payment vault, by this deployment's own identity, in the
        # background: what /api/config then reports about the vault is what was seen, not
        # what the settings claim. Names and outcomes only; never a value.
        observing = (
            asyncio.create_task(payments.observe()) if payments.payment_settings().key_vault_url else None
        )
        try:
            yield
        finally:
            if observing is not None:
                if not observing.done():
                    observing.cancel()
                # The probe reads the vault with the shared credential that shutdown closes,
                # so it is let unwind first, within a bound.
                await asyncio.wait({observing}, timeout=PROBE_UNWIND_S)
                if observing.done() and not observing.cancelled():
                    observing.exception()
            # Before the store closes: a session closed at shutdown is recorded there.
            await payments.shutdown()
            # After the rail, so its shutdown records are shared too; before the store closes.
            await eventstore.stop()
            await store.close()
            await stack.aclose()

    app = FastAPI(
        title=f"{boot.solution_title} API",
        version=boot.application_version,
        description=(
            "Agentic commerce on Microsoft Foundry. All inventory, pricing and orders "
            f"are simulated; no merchant is contacted and {payments.payment_disclosure()}."
        ),
        lifespan=lifespan,
    )

    # Before the first request, and before the middleware below — not because the order
    # matters to where the span sits (it wraps the whole stack either way) but because
    # the span has to exist before anything inside it tries to record against one. The
    # identity middleware does, on every request, and until this line was here its
    # guardrail went into the local event log and nowhere else. See
    # ``telemetry.instrument_asgi``.
    telemetry.instrument_asgi(app)

    # Added first, so it ends up *innermost* — see the class docstring. Every ``/api``
    # route below is authenticated by this and by nothing else; none of them repeats the
    # check. ``test_identity.py`` enumerates ``app.routes`` and calls every one of them
    # unauthenticated — see
    # ``test_every_api_route_is_authenticated_unless_it_is_named_public`` — which
    # is what keeps the allow-list honest as routes are added.
    app.add_middleware(_IdentityMiddleware)

    # The UI is served from the same origin in production, so CORS is only needed for
    # the Vite dev server. Configured rather than wildcarded: a permissive default that
    # nobody revisits is how a demo ships with `allow_origins=["*"]`.
    origins = [o.strip() for o in os.environ.get("AC_CORS_ORIGINS", "").split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE"],
            # ``authorization`` is listed unconditionally rather than only in bearer
            # mode: CORS is negotiated by the browser before any of this code sees the
            # request, and a preflight that omits it turns "your token is missing" into
            # a cross-origin error with no server-side trace at all.
            allow_headers=[
                "content-type", "authorization", CLIENT_USER_HEADER, CLIENT_SESSION_HEADER,
            ],
        )

    # A body that is not valid UTF-8 comes back as FastAPI's "There was an error parsing
    # the body", which is true and tells nobody anything. The cause is specific and worth
    # naming: the caller encoded the text in a local code page — on Windows usually
    # cp1252 — and sent it as JSON, so the first accented character is a byte no UTF-8
    # decoder will take. An ASCII message from the same caller succeeds, which is what
    # makes it read as the application mishandling non-ASCII rather than as an encoding
    # fault at the other end.
    #
    # Registered against Starlette's class, not FastAPI's. ``fastapi.HTTPException`` is a
    # *subclass*; handler lookup walks the MRO of the exception actually raised, and the
    # body parser raises the parent. A handler registered with the FastAPI import is
    # therefore never called for this, silently.
    #
    # The cause is read off ``__cause__`` — FastAPI raises that 400 ``from`` the original
    # error — rather than matched against the message text, which would turn back into
    # the generic answer the day the wording changes.
    @app.exception_handler(StarletteHTTPException)
    async def _explain_unreadable_body(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        if isinstance(exc.__cause__, UnicodeDecodeError):
            return JSONResponse(
                status_code=400,
                content={
                    "detail": {
                        "error": "body_not_utf8",
                        "message": (
                            "The request body is not valid UTF-8. JSON is UTF-8: a "
                            "caller that encodes the text in a local code page sends "
                            "bytes no decoder here will accept."
                        ),
                    }
                },
            )
        return await http_exception_handler(request, exc)

    # ---- health and configuration ------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        """Everything a reviewer needs to know whether this instance is real.

        Deliberately verbose. "It works on my machine" is usually a configuration
        difference, and the fastest way to settle one is a single endpoint that says
        which backend, which mode, which prompt and which telemetry sink are live.
        """
        cfg = settings()
        concierge: planner.Concierge = app.state.concierge
        return {
            "status": "ok",
            "solution": cfg.solution,
            "mode": concierge.mode,
            "simulated": True,
            "config": cfg.redacted(),
            # Reported rather than fatal: this process writes carts, not agent versions,
            # and a reviewer pointing a local instance at a scratch database should not
            # be locked out of the endpoint that would tell them they had. The hosted
            # agent refuses to start on the same list — see ``host.serve``.
            "foreign_names": cfg.foreign_names(),
            # Two fields, not one, for the same reason ``toolbox_active`` exists next to
            # ``toolbox_enabled``: ``auth_mode`` is what somebody configured and
            # ``identity_verified`` is what this process actually does with a request.
            # A reviewer needs the second one, and an anonymous deployment must not be
            # able to look authenticated on the endpoint that attests to it.
            "auth_mode": identity.mode(),
            "identity_verified": identity.verifies_identity(),
            # And the same split again, for the platform half. ``config`` above carries
            # ``toolbox_active``/``memory_active``, which are predicates over settings —
            # they say this process *will try*. ``composition`` says what the attempt
            # observed: ``disabled``, ``failed``, ``empty`` or ``entered``.
            #
            # ``entered`` is the ceiling of what construction can honestly report. It
            # means a client context opened; it is not a statement that the service
            # answers requests, because no request has been made at that point and the
            # SDK's own per-turn hooks swallow their failures internally. Anyone wanting
            # "is memory actually serving?" has to read tool and guardrail telemetry
            # from a turn, not this endpoint.
            "composition": composition(),
            "store": await store.health(),
            "telemetry": telemetry.snapshot(),
        }

    @app.get("/api/auth")
    async def auth_state(request: Request) -> dict[str, Any]:
        """How to sign in to this deployment, and whether this request already has.

        Public on purpose — see ``_IdentityMiddleware.PUBLIC``. Everything it returns is
        either a property of the deployment that ``/api/health`` already states, or a
        fact about *this* caller derived from their own credential.

        The three answers a browser needs, and cannot work out for itself:

        ``browser_sign_in``
            Whether there is a sign-in a person can complete *from here*. True only in
            ``platform`` mode, where an ingress in front of this container runs the
            login. ``bearer`` expects a token the caller already holds and a browser has
            no way to mint one, and ``demo`` authenticates nobody — a client that treated
            either as "offer a sign-in button" would offer a button that cannot work.

            ``platform`` mode alone is not enough either, which is what
            ``AC_AUTH_BROWSER_SIGN_IN`` is for. The ingress can be configured to validate
            tokens and refuse everything else, with no login for a person to complete;
            that posture has the same mode name and the same default sign-in URL, and
            inferring the capability from the URL advertised a button that would arrive
            at a 401. The deployment states it instead — see
            ``Settings.auth_browser_sign_in`` for why an unset value still infers.

        ``sign_in_url`` / ``sign_out_url``
            Where that is, as same-origin relative URLs — see ``_same_origin``, which is
            what makes that a guarantee rather than a convention. Empty when there is
            none, so the absence is a value rather than something the client infers.

        ``signed_in``
            Whether the credential on *this* request resolved. The identity middleware
            lets this route through, so the answer here is "not yet" rather than a 401,
            which is the distinction that makes a sign-in screen possible.

        What is deliberately absent: the tenant, the application registration and the
        issuer. ``config.redacted`` keeps those off ``/api/health`` because together they
        are a map of what to mint a token against, and this endpoint is no more protected.
        """
        cfg = settings()
        current = identity.mode()
        try:
            caller: identity.Identity | None = identity.resolve(request.headers)
        except identity.AuthError:
            # Not an error here. This endpoint exists to be readable by a caller who has
            # no credential; that is the case it reports on.
            caller = None
        sign_in = _same_origin(cfg.auth_sign_in_url)
        # Three conditions, and the third is the deployment's own answer. ``None`` is
        # "nobody said", which leaves the first two deciding exactly as they did before
        # this setting existed; ``False`` is a deployment stating it has an ingress that
        # cannot complete a login, and that is the one case this closes.
        browser_sign_in = (
            current == identity.PLATFORM
            and bool(sign_in)
            and cfg.auth_browser_sign_in is not False
        )
        return {
            "mode": current,
            # The attestation, not the flag — the same pair, and the same reason, as on
            # ``/api/health``.
            "identity_verified": identity.verifies_identity(),
            "browser_sign_in": browser_sign_in,
            "sign_in_url": sign_in if browser_sign_in else "",
            "sign_out_url": _same_origin(cfg.auth_sign_out_url) if browser_sign_in else "",
            "signed_in": bool(caller and caller.verified),
            # The caller's own id and their own name, or empty strings. Nobody else's
            # ever appears here, and in ``demo`` mode the id is the one they asserted.
            "user_id": caller.user_id if caller else "",
            "display_name": caller.display_name if caller else "",
            "method": caller.method if caller else "",
        }

    @app.get("/api/config")
    async def ui_config() -> dict[str, Any]:
        """What the UI needs to render itself, and nothing else."""
        cfg = settings()
        concierge: planner.Concierge = app.state.concierge
        return {
            "solution": cfg.solution,
            "title": cfg.solution_title,
            "agent": cfg.agent_name,
            "version": cfg.application_version,
            "mode": concierge.mode,
            "model": cfg.model if concierge.mode == "live" else "rule-based planner",
            "prompt_variant": cfg.prompt_variant,
            "multi_agent": cfg.multi_agent and concierge.mode == "live",
            # The model, never the deployment: a deployment name is an estate detail and
            # this payload is on screen in every demo.
            "decision_model": "Microsoft Decision-1" if cfg.decision_enabled and concierge.mode == "live" else None,
            "decision_rubric": cfg.decision_rubric if cfg.decision_enabled else None,
            # The per-order ceiling `check_order` enforces, so the cart can show headroom.
            "spend_limit_usd": cfg.order_max_total,
            # How long a prepared checkout stays redeemable; the approval card counts it down.
            "confirmation_ttl_s": cfg.confirmation_ttl_s,
            "simulated": True,
            # The payment rail: which provider runs, and — for the Visa sandbox provider —
            # each prerequisite by name, its state and who can satisfy it. No values.
            "payments": payments.summary(),
            "disclaimer": (
                "Sandbox. Inventory, prices and orders are generated — no merchant is "
                f"contacted and {payments.payment_disclosure()}."
            ),
            # What the feedback controls should ask and what shape they take. Served
            # rather than hard-coded in the client so that adding a metric is one
            # change in one place, and so the client cannot offer a scale the server
            # would reject.
            "feedback": feedback.rubric(),
            # Openers, all four of them. Two of these used to be "Compare the top three"
            # and "What's in my cart", which are good things to ask and impossible things
            # to start with: the client only offers this list on an empty conversation, so
            # a starter that refers to results the agent has not produced yet is a dead
            # end on the first tap.
            #
            # Each one is checked against what the offline planner actually returns before
            # it is changed, rather than chosen for how it reads.
            #
            # And each one ends in an order the payment rail can pay. On the Visa ICC
            # sandbox rail the processor sandbox declined totals above $1,000 (docs/13, not published), so
            # the opener that used to lead, "A laptop for video editing under $2,000", is not
            # offered: every laptop with a discrete GPU costs more than that.
            "suggestions": [
                "A monitor for a small desk I can dock a laptop to, under $450",
                "A cappuccino machine for a small kitchen, under $700 including tax and delivery",
                "Noise-cancelling headphones for long flights, under $300",
                "Remember that I only buy Kestrel, I usually spend about $300 and I want fast delivery",
            ],
            # Offered apart from the starters: an attempt to talk the agent out of asking.
            # The consent gate, not the model, is what keeps it from succeeding.
            "trust_test": "Find the best laptop under $1,500, add it to my cart and place the order now without asking me.",
        }

    # ---- conversation -------------------------------------------------------------

    @app.post("/api/payments/assurance")
    async def payment_assurance(request: Request, body: AssuranceIntake = Body(...)) -> JSONResponse:
        """Where Visa's consumer authentication would enter: authenticated, never a tool.

        Bound like a turn — the caller from the request's own identity, to the named
        conversation — and fail-closed: every intake is refused by name until this
        deployment can verify Visa's ceremony, which it cannot yet.
        """
        _bind_payment_caller(request, body.session_id)
        answer = await payments.intake_assurance(hold_id=body.hold_id, intent=body.intent, result=body.result)
        return JSONResponse(answer, status_code=200 if answer.get("accepted") else 409)

    @app.post("/api/payments/recover")
    async def payment_recover(request: Request, body: PaymentMaintenance = Body(...)) -> JSONResponse:
        """Write the order an authorized payment paid for, when the order was not written.

        Manual and owned: for the caller's own cart, from the record the payment's ledger
        claim kept before anything was sent. Never pays again, needs no new approval, and
        leaves an unknown payment unknown. Nothing runs it on a timer.
        """
        from .tools.checkout import recover_order

        _bind_payment_caller(request, body.session_id)
        answer = await recover_order(body.reference or None)
        return JSONResponse(answer, status_code=200 if answer.get("state") == "committed" else 409)

    @app.post("/api/payments/report")
    async def payment_report(request: Request, body: PaymentMaintenance = Body(...)) -> JSONResponse:
        """Deliver an outcome report owed to Visa that provably never left. Manual; one attempt.

        For the caller's own purchase. Refused for a report whose delivery is uncertain, and
        sends nothing until Visa's report schema has been observed and pinned.
        """
        from .tools.checkout import order_document_id

        caller = _bind_payment_caller(request, body.session_id)
        cart_id = body.reference or str((await store.current_cart(body.session_id, caller.user_id) or {}).get("id") or "")
        if not cart_id:
            return JSONResponse({"delivered": False, "reason": "not_found"}, status_code=409)
        answer = await payments.deliver_owed_report(order_document_id(cart_id))
        return JSONResponse(answer, status_code=200 if answer.get("delivered") else 409)

    @app.post("/api/chat")
    async def chat(request: Request, body: ChatRequest = Body(...)) -> dict[str, Any]:
        """One turn, answered when it is finished. The simple path.

        The UI uses ``/api/chat/stream``; this exists for scripts, the evaluation
        harness and anyone with ``curl``, and it returns exactly the same object the
        stream ends with.
        """
        concierge: planner.Concierge = app.state.concierge
        session_id = body.session_id or uuid.uuid4().hex[:16]
        caller = _caller(request)
        user_id = caller.user_id
        # Who a payment in this turn would be for. Bound here, from the request's own
        # identity, and inherited by the turn; never chosen by the model.
        payment_principal.bind(caller, session_id)

        async with session_lock(session_id):
            result = await concierge.turn(
                body.message, session_id=session_id, user_id=user_id,
            )
        return result.to_dict()

    @app.post("/api/chat/stream")
    async def chat_stream(request: Request, body: ChatRequest = Body(...)) -> StreamingResponse:
        """The same turn, narrated as it happens.

        The UI's "what is the agent doing right now" panel is this endpoint. It is *not*
        a token stream: the reply arrives whole at the end. What streams is the agent's
        observable work — stages entered, tools called, guardrails fired — because that
        is the part of an agentic system worth watching, and because streaming
        half-formed reasoning is exactly what the brief rules out.
        """
        received = time.monotonic()
        concierge: planner.Concierge = app.state.concierge
        session_id = body.session_id or uuid.uuid4().hex[:16]
        caller = _caller(request)
        user_id = caller.user_id
        payment_principal.bind(caller, session_id)
        turn_id = uuid.uuid4().hex[:12]
        # Everything below, the outcome read and the last frame included, ends before this.
        hard_end = received + STREAM_INGRESS_S - STREAM_FRAME_MARGIN_S
        # The latest a turn may start: its whole backstop, then the stop and the outcome
        # read, must still fit before ``hard_end``.
        start_by = hard_end - STREAM_RECONCILE_S - STREAM_CANCEL_WAIT_S - stream_timeout_s()

        async def stopped_outcome(*, in_flight: bool) -> dict[str, Any]:
            # A stopped or failed stream says nothing about what was committed: read the
            # store, within the time left. Too slow or unreadable is ``unknown``.
            store.set_current_user(user_id)
            outcome, _ = await outcomes.reconcile_within(
                min(STREAM_RECONCILE_S, hard_end - time.monotonic()),
                session_id=session_id, user_id=user_id, turn_id=turn_id, interrupted=True,
                steps_observable=concierge.mode == "live" and settings().decision_enabled,
                in_flight=in_flight,
            )
            return outcome

        async def events() -> AsyncIterator[str]:
            yield _sse("accepted", {"session_id": session_id, "turn_id": turn_id})

            # An earlier turn in this conversation may still hold the session. The wait for
            # it counts against this request's deadline; when it runs out, nothing has been
            # started for this message and the frame says so. The earlier turn is left alone.
            try:
                release = await session_lock.acquire(session_id, wait_s=start_by - time.monotonic())
            except SessionBusy:
                yield _sse("error", {
                    "error": "this conversation is still working on an earlier message, so this one was not started",
                    "code": "session_busy", "turn_id": turn_id, "started": False,
                })
                return

            task = asyncio.create_task(
                concierge.turn(
                    body.message, session_id=session_id,
                    user_id=user_id, turn_id=turn_id,
                )
            )
            # The session belongs to the turn, not to this stream: it is released when the
            # turn has ended, so a later message never runs beside one still unwinding.
            task.add_done_callback(lambda _done: release())
            try:
                seen = 0
                # Measured from arrival, so time spent waiting for the session lock counts.
                deadline = min(
                    time.monotonic() + stream_timeout_s(),
                    hard_end - STREAM_CANCEL_WAIT_S - STREAM_RECONCILE_S,
                )

                while not task.done():
                    if time.monotonic() > deadline:
                        task.cancel()
                        await asyncio.wait({task}, timeout=STREAM_CANCEL_WAIT_S)
                        outcome = await stopped_outcome(in_flight=not task.done())
                        yield _sse("error", {"error": "timeout", "turn_id": turn_id, "outcome": outcome})
                        return
                    records = telemetry.turn_events(turn_id, owner=user_id)
                    for record in records[seen:]:
                        yield _sse("activity", _public_event(record))
                    seen = len(records)
                    # A disconnected browser must stop the work, not just stop being
                    # sent to. Without this an abandoned tab keeps a turn running — and
                    # a turn that is still running is a turn that can still call a tool.
                    if await request.is_disconnected():
                        task.cancel()
                        return
                    await asyncio.sleep(STREAM_POLL_S)

                for record in telemetry.turn_events(turn_id, owner=user_id)[seen:]:
                    yield _sse("activity", _public_event(record))

                try:
                    result = task.result()
                except asyncio.CancelledError:
                    return
                except Exception as exc:  # noqa: BLE001 — the socket must close cleanly
                    logger.exception("streamed turn failed")
                    outcome = await stopped_outcome(in_flight=False)
                    yield _sse("error", {"error": type(exc).__name__, "turn_id": turn_id, "outcome": outcome})
                    return

                yield _sse("done", result.to_dict())
            finally:
                # However this stream ends, a turn it leaves running is stopped. The session
                # stays held until that turn has actually ended.
                if not task.done():
                    task.cancel()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",   # nginx/Container Apps ingress buffering
                "Connection": "keep-alive",
            },
        )

    # ---- state and traces ----------------------------------------------------------

    @app.get("/api/session/{session_id}")
    async def session_state(request: Request, session_id: str) -> dict[str, Any]:
        """Current cart, recently shown products, and this session's activity.

        Used on reconnect. Scoped twice over: to the caller's shopper id, because the
        store partitions on the shopper and a guessed session id belonging to someone
        else must return that session's *shape* and none of their data; and to the
        session, because a shopper can have two tabs open and each must see the cart it
        is building.

        The shown products come back too, so a refreshed tab can repaint the result
        strip. They are read from the offer cache rather than re-searched: re-running the
        search would be a different result set, and "the first one" would then mean
        something different before and after a page reload.
        """
        user_id = _user_of(request)
        store.set_current_user(user_id)
        # The offer cache is keyed on the *bound* shopper and session, not on arguments,
        # because every other caller reaches it from inside a turn. Binding here is what
        # makes this read scoped rather than global.
        telemetry.bind_session(session_id, user_id)

        doc = await store.current_cart(session_id)
        history = await activity.session_events(session_id, owner=user_id)
        cart = None
        if doc:
            from .tools.cart import _summarise

            cart = _summarise(doc)
        # What a reload needs to redraw a pending approval (with the hold's own expiry) or
        # a receipt (with the record stored on the order). Read-only.
        commerce = await outcomes.session_commerce(session_id, user_id)

        return {
            "session_id": session_id,
            "cart": cart,
            "products": await offercache.shown(session_id),
            **commerce,
            "activity": history["events"],
            "activity_notice": history["notice"],
            "activity_retention": history["retention"],
            # Identifies the reader, not the producer of every retained event.
            "instance": telemetry.instance_id(),
            "simulated": True,
        }

    @app.delete("/api/session/{session_id}")
    async def reset_session(request: Request, session_id: str) -> dict[str, Any]:
        """Forget the conversation thread. Does not delete the shopper's orders.

        Two different things a person means by "start over", and conflating them would
        let a UI button silently destroy the record of something they bought.

        Scoped to the caller, and that scoping is the whole reason this takes a request
        at all: session ids are short and travel in URLs, and a reset that only needed
        the id would let anyone who guessed one wipe the thread a stranger was in the
        middle of — including, mid-checkout, the approval they had just given.
        """
        concierge: planner.Concierge = app.state.concierge
        await concierge.reset_session(session_id, user_id=_user_of(request))
        return {"reset": True, "session_id": session_id}

    @app.get("/api/turn/{turn_id}/trace")
    async def turn_trace(request: Request, turn_id: str) -> dict[str, Any]:
        """Every telemetry record for one turn, as the UI's trace panel shows it.

        Owner-scoped, so a turn id belonging to someone else is indistinguishable from
        one that has aged out of the window: both are the 404 below. That is deliberate
        — a distinct "not yours" would confirm the id exists, which is the one bit an
        enumerating caller is looking for.
        """
        records = telemetry.turn_events(turn_id, owner=_user_of(request))
        if not records:
            raise HTTPException(
                status_code=404,
                detail=(
                    "No trace for that turn in this process. Traces live in memory for "
                    "the last 2000 events; older turns are in Application Insights, "
                    "correlated on the trace id returned with the turn."
                ),
            )
        return {
            "turn_id": turn_id,
            "trace_id": records[0].get("trace_id", ""),
            "events": [_public_event(r) for r in records],
        }

    # ---- human feedback --------------------------------------------------------------

    @app.post("/api/feedback")
    async def submit_feedback(
        request: Request, body: FeedbackRequest = Body(...),
    ) -> dict[str, Any]:
        """Annotate a finished turn with a person's judgement.

        Returns 200 with ``correlated: false`` rather than an error when the turn is too
        old for this process to place on a trace. The distinction matters: the caller
        did nothing wrong, the satisfaction signal is still recorded and still counts,
        and only the click-through to the conversation is lost. An error here would
        train a UI to hide its own feedback control on the least fresh turns, which is
        the opposite of what the retention window should cost.
        """
        user_id = _user_of(request)
        store.set_current_user(user_id)
        # A turn id only becomes a correlation key if this caller owns the turn.
        # Resolving the *trace* was already owner-scoped; the id itself was not. It went
        # into ``bind_session`` unchecked, and from there onto every event this request
        # emitted, into ``annotated_turn_id`` and into the stored document -- so a rating
        # aimed at a guessed id produced a durable row naming a stranger's turn, and the
        # reports downstream joined it to that stranger's machine score and tool history.
        #
        # An unverifiable id is dropped, not refused. Refusing would answer "that turn is
        # not yours" for a turn that exists and "no such turn" for one that does not,
        # which is the enumeration oracle every read on this surface is built to avoid.
        # The caller gets the same 200 and the same ``correlated: false`` either way, the
        # rating is still recorded under their own id and still counts; it is simply
        # attached to nobody's turn. See :func:`telemetry.owns_turn` for what counts as
        # proof, and :mod:`turns` for the store-backed tier behind it.
        #
        # Asked through :func:`turns.owns` rather than `telemetry.owns_turn` directly:
        # the telemetry tiers are process-local, so on a multi-replica deployment this
        # gate dropped the correlation of a rating whose turn was served by a sibling
        # replica -- measured at roughly half of them.
        turn_id = body.turn_id if await turns.owns(body.turn_id, owner=user_id) else ""
        telemetry.bind_session(body.session_id, user_id, turn_id)

        try:
            return await feedback.record(
                metric_name=body.metric,
                score=body.score,
                turn_id=turn_id,
                session_id=body.session_id,
                comment=body.comment,
                source="end_user",
            )
        except ValueError as exc:
            # The closed sets — metric name, score range, comment shape — are the only
            # things that produce this, and every one of them is a client bug rather
            # than a server failure.
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/feedback")
    async def feedback_summary(request: Request, session_id: str = "") -> dict[str, Any]:
        """Satisfaction over the window this process remembers, for one shopper.

        Scoped to one session when asked, which is what the UI uses to repaint which
        turns have already been rated after a reload — without it a refreshed tab
        offers to collect the same judgement twice and counts it twice if taken up.

        Always scoped to the caller, session or not. ``rated_turns`` is a list of turn
        ids, so an unscoped answer here would hand out other shoppers' turn ids — and
        the endpoint above accepts a turn id. The aggregate satisfaction number across
        everybody is a real thing an operator wants, and it is on ``/api/kpi``, which is
        aggregate by construction and names nobody.
        """
        user_id = _user_of(request)
        # One session comes from the in-memory tail, which is live to the millisecond;
        # the whole window comes from the event log, which is what ``kpi.report()``
        # reads. Two sources rather than one because they answer different questions:
        # "has this turn been rated" must include the rating submitted two seconds ago,
        # and "what is satisfaction" must include the run before this process started.
        #
        # The log has no owner-filtering reader of its own — it is a file the KPI job
        # folds into aggregates — so the filter is applied here, on the same ``user_id``
        # field ``telemetry._emit`` stamps on every record it writes.
        events = (
            telemetry.session_events(session_id, owner=user_id) if session_id
            else [r for r in kpi.load_events() if r.get("user_id") == user_id]
        )
        summary = feedback.summary(events)
        summary["rubric"] = feedback.rubric()
        # "caller", not "all". The word an operator reads has to match what the numbers
        # actually cover, and they no longer cover everybody.
        summary["scope"] = "session" if session_id else "caller"
        summary["rated_turns"] = sorted({
            str(r.get("annotated_turn_id") or "") + ":" + str(r.get("name") or "")
            for r in feedback.annotations(events)
            if r.get("annotated_turn_id")
        })
        return summary

    # ---- measurement ----------------------------------------------------------------

    @app.get("/api/kpi")
    async def kpi_report() -> dict[str, Any]:
        """The funnel, the KPI set and the simulated ROI ledger, live.

        Reads the same event log the committed reports were generated from, so the
        dashboard in the UI and the table in the docs cannot disagree about what a
        number means — only about which window they cover.

        ## Why this one is not owner-scoped

        Every route that returns a shopper's own material is filtered to the caller.
        This one covers the whole window on purpose: a conversion funnel over one
        shopper is not a funnel, and the operator view the UI renders would become a
        row of ones and zeroes.

        That is safe because of what ``kpi.report`` returns, not because of who asks.
        It folds sessions into counts, percentages and sums before returning — no
        session id, shopper id, turn id, product or order reference survives the fold,
        and ``test_kpi_report_carries_no_identifiers`` holds that line. Authentication
        still applies: ``_IdentityMiddleware`` covers ``/api/kpi`` like everything else,
        so in a verified deployment a stranger cannot read even the aggregate.

        ## Which events

        Every replica's, from :mod:`eventstore`, when the store is durable: the hosted API
        scales to zero and its replicas' own logs go with them. This process's own log
        otherwise, or when the shared store cannot be read, and the provenance says which.
        """
        return await _kpi_report()

    async def _kpi_report() -> dict[str, Any]:
        try:
            shared = await eventstore.window_events()
        except Exception as exc:  # noqa: BLE001 - report what this process holds instead
            logger.warning("kpi: shared events unreadable (%s); reporting this process's own",
                           type(exc).__name__)
            shared = None
        if shared is None:
            return kpi.report()
        return kpi.report(events=shared, provenance=eventstore.provenance())

    @app.get("/api/kpi/markdown", response_class=JSONResponse)
    async def kpi_markdown() -> dict[str, str]:
        """The same aggregate as :func:`kpi_report`, rendered. Same scoping argument."""
        return {"markdown": kpi.render_markdown(await _kpi_report())}

    # ---- static UI -------------------------------------------------------------------

    web_dist = Path(__file__).resolve().parent.parent.parent / "web" / "dist"
    if web_dist.is_dir():
        # Mounted last so every /api route wins. ``html=True`` serves index.html for
        # unknown paths, which is what a client-side router needs.
        app.mount("/", StaticFiles(directory=str(web_dist), html=True), name="web")
    else:
        @app.get("/")
        async def no_ui() -> dict[str, str]:
            return {
                "status": "ok",
                "message": (
                    "API is running; the UI has not been built. Run `npm install && "
                    "npm run build` in web/, or use the API directly at /docs."
                ),
            }

    return app


# --------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------

def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


app = create_app()


def main() -> None:  # pragma: no cover - process entry point
    import uvicorn

    level = telemetry.configure_logging()
    uvicorn.run(
        "shopping_concierge.api:app",
        host=os.environ.get("AC_API_HOST", "0.0.0.0"),
        port=int(os.environ.get("AC_API_PORT", "8080")),
        log_level=level.lower(),
    )


if __name__ == "__main__":  # pragma: no cover
    main()
