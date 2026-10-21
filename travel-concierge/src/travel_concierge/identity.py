"""Who the caller is, and how much that answer is worth.

Every itinerary, confirmation, booking and stored preference in this system is
partitioned on a traveller id. Until this module existed, that id came from a request
header the caller chose — ``x-client-user-id`` — which meant anyone who could reach the
endpoint could read and spend anyone else's account by typing a different value. The
header was never authentication and ``agent.py`` said so in its own docstring; saying so
is not a control.

## Three modes, and only one of them is a claim

``demo``
    Nobody is authenticated. The id comes from the caller, exactly as before, and the
    ``verified`` flag on the resulting :class:`Identity` is ``False``. This is correct on
    a laptop and is what the bundled UI needs, because the UI mints a ``demo-…`` id per
    browser profile and has no sign-in. It is refused in a deployed environment unless
    somebody deliberately turns it back on, and then it is reported on ``/api/health``
    rather than hidden.

``platform``
    Azure Container Apps' built-in authentication ran in a sidecar in front of this
    process, validated the token, and injected ``x-ms-client-principal-id``. The platform
    strips those headers from inbound requests, so their presence means the sidecar put
    them there. This is the mode a deployment should use: the validation is the
    platform's, there is no secret in the application, and there is no token-handling
    code here to get wrong.

    Its one precondition is stated in Microsoft's own guidance and is worth repeating
    because it is invisible from inside the app: the headers are only trustworthy if
    callers cannot bypass the ingress and reach the container directly. An app reachable
    on its internal address with ``platform`` configured is *less* safe than one in
    ``demo``, because the id now looks verified.

``bearer``
    This process validates an ``Authorization: Bearer`` token itself — signature against
    the issuer's published keys, then issuer, audience, expiry and not-before. For
    callers that have a token but no sidecar: another service, a CI probe, a native
    client.

## What the id is taken from, and what it is never taken from

The subject is ``oid`` if the token has one, else ``sub``. Both are opaque and stable.
``email``, ``upn`` and ``preferred_username`` are *not* used at any point, in any mode:
they are mutable, they are re-assignable to a different person after an account is
deleted, and in a multi-tenant token they are not unique. A travel history keyed on a
mutable claim hands one person another person's trips the first time somebody changes
their name.

## The rule that makes the modes mean anything

Outside ``demo``, ``x-client-user-id`` cannot change who you are. It is not preferred,
not merged, not used as a fallback when the verified identity is missing — a missing
verified identity is a 401. A caller that sends one anyway gets a guardrail event and is
served as themselves, because silently honouring it is the whole defect and rejecting the
request outright would break the UI's habit of always sending it.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import threading
from dataclasses import dataclass
from typing import Any, Mapping

from .config import AUTH_MODES as MODES
from .config import BEARER_AUTH as BEARER
from .config import DEMO_AUTH as DEMO
from .config import PLATFORM_AUTH as PLATFORM
from .config import settings

logger = logging.getLogger(__name__)

#: What the browser UI asserts. Unauthenticated by construction, honoured in ``demo``
#: mode and in no other.
CLIENT_USER_HEADER = "x-client-user-id"

#: The portal Playground's per-caller identity. For an app backend this is the
#: *backend's* managed identity — the same value for every traveller it serves — so it is
#: the right key for someone in the Playground and the wrong key for someone using the
#: app. Also unverified from this side.
PLATFORM_USER_HEADER = "x-agent-user-id"

#: Injected by Container Apps / App Service built-in authentication after the platform
#: has validated the token. Inbound copies are stripped at the ingress.
PRINCIPAL_ID_HEADER = "x-ms-client-principal-id"
PRINCIPAL_NAME_HEADER = "x-ms-client-principal-name"
PRINCIPAL_IDP_HEADER = "x-ms-client-principal-idp"
PRINCIPAL_BLOB_HEADER = "x-ms-client-principal"

#: Claims that may be used as the subject, best first. See the module docstring for why
#: this list is short and why no name-shaped claim is on it.
_SUBJECT_CLAIMS = ("oid", "sub")

#: The Entra claim URIs the platform uses in the base64 principal blob. Same two claims,
#: spelled the way the claims-mapping process spells them.
_PRINCIPAL_SUBJECT_TYPES = (
    "http://schemas.microsoft.com/identity/claims/objectidentifier",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier",
    "oid",
    "sub",
)


class AuthError(Exception):
    """The caller could not be identified. Carries the status the API should return.

    ``code`` is stable and machine-readable; ``detail`` is for a human reading a log or
    a failed curl. Neither ever contains the token, a claim value or a header value —
    an authentication failure is exactly the moment when an error message is most likely
    to be written somewhere less protected than the credential it quotes.
    """

    def __init__(self, code: str, detail: str, status: int = 401) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status


async def refuse_asgi(send: Any, exc: AuthError) -> None:
    """Answer a refusal at the ASGI layer rather than raising into a route handler.

    Lives here rather than in either middleware because both of them need it and it is
    the rendering of an :class:`AuthError` — the one thing in this module the HTTP edge
    has to agree on. An exception at middleware depth becomes a 500 and a stack trace,
    which reads as a broken server rather than a missing credential and tells the caller
    nothing they can act on.

    The body carries the code and the sentence and nothing else — no header value, no
    claim, no token fragment. ``content-length`` is explicit because some ASGI servers
    will otherwise chunk a response this small, and a chunked 401 is the kind of thing
    an intermediary rewrites.
    """
    body = json.dumps({"error": exc.code, "message": exc.detail}).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": exc.status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


@dataclass(frozen=True)
class Identity:
    """One caller, and the provenance of that answer.

    ``verified`` is the field that matters and it is deliberately not derivable from
    ``method`` by the reader's memory: anything that consumes an identity should be able
    to ask "was this authenticated" without first knowing which of three mode names
    count. Nothing sets ``verified=True`` except a platform principal or a signature
    check that passed.
    """

    user_id: str
    method: str
    verified: bool
    display_name: str = ""
    issuer: str = ""

    @property
    def anonymous(self) -> bool:
        return not self.verified


# --------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------

def mode() -> str:
    """The configured mode, validated. An unknown value fails closed, not open.

    A typo in ``AC_AUTH_MODE`` must not silently become "no authentication". It becomes
    ``platform``, which refuses every request that has no verified principal — loud,
    immediate and safe, where the other direction is quiet and serves strangers.

    That fallback is a backstop and not the answer. Degrading ``beare`` to ``platform``
    still *changes the trust method*: the process stops checking signatures and starts
    believing a header, which is only safe behind an ingress that strips it. So the
    unrecognised value is refused twice over — at startup by :func:`startup_problem`, and
    at request resolution by :func:`resolve`, which consults :func:`unknown_mode` before
    it consults this function. A substituted trust method must not be reachable by either
    route.

    This function itself stays total rather than raising, because it is read by health
    reporting and by callers that only want to know what the process would do. The
    refusal belongs at the two places that act on the answer, not in the accessor.
    """
    raw = (settings().auth_mode or "").strip().lower()
    if raw in MODES:
        return raw
    if raw:
        logger.error(
            "identity: AC_AUTH_MODE=%r is not one of %s; failing closed to %s",
            raw, ", ".join(MODES), PLATFORM,
        )
        return PLATFORM
    return DEMO


def unknown_mode() -> str:
    """``AC_AUTH_MODE`` if it is set to something that is not a mode, otherwise ``""``.

    One expression with two callers, and that is the whole reason it exists: a process
    that :func:`startup_problem` would refuse to start must not answer requests if it is
    reached by some other route — an embedded server, a test harness, a future entry
    point nobody has written yet. Splitting the two checks is how the startup guard ends
    up protecting only the paths somebody remembered to put it on.
    """
    raw = (settings().auth_mode or "").strip().lower()
    return "" if not raw or raw in MODES else raw


def demo_permitted() -> bool:
    """Whether anonymous operation is allowed to be what this process is doing.

    ``local`` is a laptop and needs no argument. Anything else is deployed, and there
    the answer is no unless somebody set ``AC_AUTH_ALLOW_DEMO`` on purpose — a published
    demo is a real use, but it must be a decision that appears in the configuration and
    on the health endpoint rather than a default nobody noticed.
    """
    cfg = settings()
    return cfg.environment.strip().lower() == "local" or cfg.auth_allow_demo


def _trusted_ingress() -> bool:
    """Whether somebody has stated that the platform headers cannot be forged.

    Same shape as :func:`demo_permitted`: ``local`` is a laptop and needs no argument,
    anything else is deployed and has to say so out loud. The two are separate flags
    because they permit different things — one to serve anonymous callers, the other to
    believe a header — and a deployment can reasonably want exactly one of them.
    """
    cfg = settings()
    return cfg.environment.strip().lower() == "local" or cfg.auth_trusted_ingress


def verifies_identity() -> bool:
    """Does this process actually authenticate anyone? The attestation, not the flag.

    ``/api/health`` publishes this rather than ``auth_mode`` alone, following the same
    rule the platform half follows: the flag is what someone asked for, this is what
    the running system does.

    The analogue there is ``agent.composition()``, not ``config.toolbox_active`` —
    ``toolbox_active`` is itself a settings predicate, one level short of an outcome.
    This function is not: it is computed from the mode the process resolved to, so it
    cannot say "verified" about a deployment that verifies nothing.
    """
    return mode() != DEMO


def startup_problem() -> str:
    """A configuration that cannot do what it says, as one sentence. Empty if fine.

    Checked at startup rather than on the first request, because the failure this
    catches — ``bearer`` with no audience, so every token would be accepted for any
    application — is one where the first request succeeding is the bad outcome.
    """
    cfg = settings()
    raw = unknown_mode()
    if raw:
        # Before anything else, because every check below reads ``mode()`` and ``mode()``
        # has already turned this value into something it is not. A misspelled ``bearer``
        # becomes ``platform``, and a process that was meant to verify signatures comes up
        # believing a header instead — quietly, with a healthy-looking health endpoint.
        # Failing closed at request time is the right backstop and the wrong resting
        # state: the operator asked for a mode that does not exist and has to be told.
        return (
            f"AC_AUTH_MODE={raw!r} is not a mode. Valid values are "
            + ", ".join(sorted(MODES))
            + ". Refusing to start rather than silently substituting one, because the "
            "substitute would change how this process decides who a caller is."
        )
    current = mode()
    if current == DEMO and not demo_permitted():
        return (
            f"AC_AUTH_MODE=demo is not permitted with AC_ENV={cfg.environment!r}: "
            "requests would be served to unauthenticated callers under whatever "
            "traveller id they asked for. Set AC_AUTH_MODE=platform, or set "
            "AC_AUTH_ALLOW_DEMO=1 to state that this deployment is deliberately "
            "anonymous."
        )
    if current == PLATFORM and not _trusted_ingress():
        return (
            f"AC_AUTH_MODE=platform with AC_ENV={cfg.environment!r} needs "
            "AC_AUTH_TRUSTED_INGRESS=1. This mode believes x-ms-client-principal-id, "
            "which is a header any client can send; it means anything only when the "
            "ingress in front of this process strips it from inbound requests and "
            "re-injects it after validating a sign-in — Container Apps authentication "
            "with unauthenticatedClientAction=Return401, or an equivalent gateway. Set "
            "the flag to state that boundary exists, or use AC_AUTH_MODE=bearer, which "
            "validates the token here and needs no such assumption."
        )
    if current == BEARER:
        missing = [
            name for name, value in (
                ("AC_AUTH_AUDIENCE", cfg.auth_audience),
                ("AC_AUTH_JWKS_URL or AC_AUTH_TENANT_ID", _jwks_url()),
                ("AC_AUTH_ISSUER or AC_AUTH_TENANT_ID", _issuer()),
            ) if not value
        ]
        if missing:
            return (
                "AC_AUTH_MODE=bearer is missing " + ", ".join(missing) + ". Without an "
                "audience and an issuer, signature validation alone would accept a token "
                "minted for a different application."
            )
        # The import is lazy so that the other two modes carry no dependency on it, which
        # means a missing wheel would otherwise surface as a 503 on the first real
        # request rather than here. Checked for the algorithm, not just the package:
        # PyJWT without its `crypto` extra imports perfectly and then cannot verify a
        # single RS256 signature.
        try:
            from jwt.algorithms import has_crypto
        except ImportError:
            return (
                "AC_AUTH_MODE=bearer needs PyJWT, which is not importable in this "
                "environment. Install the `PyJWT[crypto]` dependency from pyproject.toml."
            )
        asymmetric = {a for a in cfg.auth_algorithms if not a.upper().startswith("HS")}
        if asymmetric and not has_crypto:
            return (
                "AC_AUTH_MODE=bearer is configured for " + ", ".join(sorted(asymmetric))
                + " but PyJWT was installed without its `crypto` extra, so it can only "
                "verify HMAC signatures. Install `PyJWT[crypto]`."
            )
    return ""


def _issuer() -> str:
    cfg = settings()
    if cfg.auth_issuer:
        return cfg.auth_issuer
    if cfg.auth_tenant_id:
        return f"https://login.microsoftonline.com/{cfg.auth_tenant_id}/v2.0"
    return ""


def _jwks_url() -> str:
    cfg = settings()
    if cfg.auth_jwks_url:
        return cfg.auth_jwks_url
    if cfg.auth_tenant_id:
        return f"https://login.microsoftonline.com/{cfg.auth_tenant_id}/discovery/v2.0/keys"
    return ""


# --------------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------------

def resolve(headers: Mapping[str, str]) -> Identity:
    """The caller, or :class:`AuthError`. Headers only — never a body, never an argument.

    Header names are matched case-insensitively because ASGI lowercases them and
    Starlette does not, and the two callers of this function come from opposite sides of
    that line.
    """
    misconfigured = unknown_mode()
    if misconfigured:
        # Before the headers are even looked at. ``mode()`` would hand back ``platform``
        # here, and answering the request under a trust method nobody configured is the
        # defect, not the fallback: somebody who typed ``beare`` asked for signature
        # validation and would get a process that validates nothing and believes
        # ``x-ms-client-principal-id`` instead. :func:`startup_problem` stops the normal
        # entry points coming up at all; this stops the same substitution being reachable
        # from anywhere that did not run that check.
        #
        # 503 rather than 401, because nothing is wrong with the caller and there is no
        # credential they could present that would help. Retrying after somebody fixes
        # the configuration is the correct client behaviour, and it is the one 503 asks
        # for.
        logger.error(
            "identity: refusing to resolve a caller with AC_AUTH_MODE=%r", misconfigured
        )
        raise AuthError(
            "auth_misconfigured",
            "This service is not configured to identify callers.",
            status=503,
        )

    lower = {str(k).lower(): v for k, v in headers.items()}
    current = mode()

    if current == PLATFORM:
        return _from_platform(lower)
    if current == BEARER:
        return _from_bearer(lower)
    return _from_demo(lower)


def _asserted(lower: Mapping[str, str]) -> str:
    return str(
        lower.get(CLIENT_USER_HEADER) or lower.get(PLATFORM_USER_HEADER) or ""
    ).strip()


def _note_ignored_assertion(lower: Mapping[str, str], resolved: str) -> None:
    """Record that a caller asked to be somebody and was not.

    Served rather than refused: the bundled UI always sends the header, and a deployment
    that turned on authentication would otherwise break every existing client at once
    for a request that is about to be answered correctly anyway. What must not happen is
    the request being answered *as the asserted id*, and that is what the caller sees
    when this fires — their own data, under their own verified id.

    Reported only when the two disagree. A client that sends its own verified id back is
    doing nothing interesting and would bury the case that is.
    """
    asserted = _asserted(lower)
    if not asserted or asserted == resolved:
        return
    from . import telemetry

    telemetry.guardrail_event(
        "client_identity_ignored",
        action="ignored",
        detail="caller asserted an identity while authentication is enabled",
        # No values. Which traveller somebody tried to impersonate is not a thing to
        # write into a log that is less protected than the account itself; that the
        # attempt happened, on which turn, is.
        auth_method=mode(),
        # Whose request this was, stated rather than inferred. This runs in middleware,
        # before anything has bound a session — and ``telemetry.current_context`` invents
        # one for an unbound caller, falling back to the configured demo traveller. So
        # the single record that says an impersonation was attempted used to name a
        # traveller with no connection to the request, which is worse than naming nobody:
        # an operator following it up reads the wrong account. The verified principal is
        # already in hand here.
        user_id=resolved,
    )


def _from_platform(lower: Mapping[str, str]) -> Identity:
    principal = str(lower.get(PRINCIPAL_ID_HEADER) or "").strip()
    name = str(lower.get(PRINCIPAL_NAME_HEADER) or "").strip()
    if not principal:
        principal, name = _from_principal_blob(lower.get(PRINCIPAL_BLOB_HEADER, ""), name)
    if not principal:
        raise AuthError(
            "unauthenticated",
            "No verified principal on this request. The platform's authentication "
            "sidecar sets it; if you are calling the container directly, you are "
            "bypassing the thing that does the checking.",
        )
    _note_ignored_assertion(lower, principal)
    return Identity(
        user_id=principal,
        method=PLATFORM,
        verified=True,
        display_name=name,
        issuer=str(lower.get(PRINCIPAL_IDP_HEADER) or "").strip(),
    )


def _from_principal_blob(raw: str, fallback_name: str) -> tuple[str, str]:
    """Second source for the same answer: the base64 claims blob.

    Present because the dedicated ``-id`` header is documented as *an example* of what
    the platform injects rather than as a guarantee, and a deployment that ends up with
    the blob and not the scalar should authenticate rather than 401. Malformed input
    returns empty and is not an error — the caller then gets the ordinary "no verified
    principal" refusal, which is the same outcome with a clearer message.
    """
    raw = (raw or "").strip()
    if not raw:
        return "", fallback_name
    try:
        padded = raw + "=" * (-len(raw) % 4)
        payload = json.loads(base64.b64decode(padded).decode("utf-8"))
        claims = payload.get("claims") or []
        by_type = {str(c.get("typ") or ""): str(c.get("val") or "") for c in claims}
    except (ValueError, binascii.Error, TypeError, UnicodeDecodeError):
        logger.warning("identity: the platform principal blob did not decode")
        return "", fallback_name
    subject = next((by_type[t] for t in _PRINCIPAL_SUBJECT_TYPES if by_type.get(t)), "")
    return subject, fallback_name


def _from_bearer(lower: Mapping[str, str]) -> Identity:
    header = str(lower.get("authorization") or "").strip()
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(
            "unauthenticated",
            "This endpoint requires an Authorization: Bearer token.",
        )
    claims = _validated_claims(token.strip())
    subject = next((str(claims[c]) for c in _SUBJECT_CLAIMS if claims.get(c)), "")
    if not subject:
        raise AuthError(
            "no_subject",
            "The token validated but carries neither an oid nor a sub claim, so there "
            "is nothing stable to key an account on.",
        )
    _note_ignored_assertion(lower, subject)
    return Identity(
        user_id=subject,
        method=BEARER,
        verified=True,
        display_name="",
        issuer=str(claims.get("iss") or ""),
    )


def _from_demo(lower: Mapping[str, str]) -> Identity:
    """Unauthenticated, and the returned object says so.

    Kept honest by :func:`startup_problem`: this branch is unreachable in a deployed
    environment unless somebody configured it deliberately.
    """
    return Identity(
        user_id=_asserted(lower) or settings().demo_user_id,
        method=DEMO,
        verified=False,
    )


# --------------------------------------------------------------------------------
# Token validation
# --------------------------------------------------------------------------------

_jwk_client: Any = None
_jwk_lock = threading.Lock()


def _signing_key(token: str) -> Any:
    """The public key for this token's ``kid``, fetched from the issuer and cached.

    A module-level client because it holds the key cache: building one per request would
    fetch the JWKS document on every call, which is a self-inflicted rate limit on the
    identity provider and adds a network round trip to the authentication path.
    """
    global _jwk_client
    from jwt import PyJWKClient

    with _jwk_lock:
        if _jwk_client is None:
            _jwk_client = PyJWKClient(_jwks_url(), cache_keys=True)
        client = _jwk_client
    return client.get_signing_key_from_jwt(token).key


def reset_key_cache() -> None:
    """Drop the cached JWKS client. For tests and for a configuration reload."""
    global _jwk_client
    with _jwk_lock:
        _jwk_client = None


def _validated_claims(token: str) -> dict[str, Any]:
    """Signature, issuer, audience, expiry, not-before. All four, or an ``AuthError``.

    Spelled out rather than left to defaults because the defaults are the dangerous
    part: ``jwt.decode`` will happily skip audience verification if no audience is
    passed, and a token minted for a different application in the same tenant is
    perfectly well-signed by the same keys. ``require`` makes the absence of a claim a
    failure rather than a claim that trivially passes.
    """
    import jwt

    try:
        return jwt.decode(
            token,
            _signing_key(token),
            algorithms=list(settings().auth_algorithms),
            audience=settings().auth_audience,
            issuer=_issuer(),
            options={"require": ["exp", "iss", "aud"], "verify_signature": True},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("token_expired", "That token has expired.") from exc
    except jwt.InvalidAudienceError as exc:
        raise AuthError(
            "wrong_audience",
            "That token was issued for a different application.",
        ) from exc
    except jwt.InvalidIssuerError as exc:
        raise AuthError("wrong_issuer", "That token came from a different issuer.") from exc
    except (jwt.PyJWKClientConnectionError, jwt.PyJWKSetError) as exc:
        # BEFORE ``PyJWTError``, and that ordering is the whole point. Both of these are
        # ``PyJWTError`` subclasses in the installed library, so the broad handler below
        # would otherwise answer an unreachable key endpoint with 401 "that token did not
        # validate" — telling every caller in the estate to go and re-authenticate
        # against a provider that is working fine, and hiding our own outage inside a
        # metric that reads as credential failures.
        #
        # ``PyJWKClientConnectionError`` is the transport; ``PyJWKSetError`` is a key set
        # that arrived and contained nothing usable. Neither says anything about the
        # token. ``PyJWKClientError`` on its own is NOT here on purpose: its remaining
        # case is a ``kid`` the provider does not publish, which comes from the token and
        # belongs in the 401 below.
        raise _key_lookup_failure(exc) from exc
    except jwt.PyJWTError as exc:
        # Deliberately one message for every remaining shape — bad signature, malformed
        # segment, unknown key id, disallowed algorithm. Distinguishing them for the
        # caller is an oracle that helps exactly one kind of caller.
        logger.warning("identity: token rejected (%s)", type(exc).__name__)
        raise AuthError("invalid_token", "That token did not validate.") from exc
    except Exception as exc:  # noqa: BLE001 - key fetch failures are not auth failures
        # Anything the library let through raw: a socket timeout, a TLS failure, a proxy
        # returning HTML. Same reasoning as the JWKS branch above.
        raise _key_lookup_failure(exc) from exc


def _key_lookup_failure(exc: BaseException) -> AuthError:
    """One place, so the two paths that reach it cannot drift into different answers."""
    logger.error(
        "identity: could not fetch signing keys (%s)", type(exc).__name__, exc_info=True
    )
    return AuthError(
        "key_lookup_failed",
        "Could not reach the identity provider's signing keys.",
        status=503,
    )
