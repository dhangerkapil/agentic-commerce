"""Who the caller is, and what that answer is worth.

Every itinerary, booking, preference, trace and satisfaction score in this system is
partitioned on a traveller id. Until recently that id arrived in a header the client
chose, which meant the partition was a suggestion: anyone who could reach the API could
read anyone's trips by typing their id. These tests are the boundary that stops being
true.

They are organised the way the risk is:

1. **Each mode is worth what it claims.** ``demo`` is anonymous and says so; ``platform``
   trusts only what the authentication sidecar injected; ``bearer`` trusts only a
   signature it checked itself, against an issuer and an audience it was told to expect.
2. **A bad token fails for the right reason and says the wrong thing.** Expired, wrong
   audience, wrong issuer, tampered and unsigned all get refused; the caller is told
   "that token did not validate" and not which of the five it was.
3. **Nothing reaches a route unauthenticated**, except the one route whose job is to
   tell an unauthenticated browser how to stop being one. The check is middleware, so
   the test for it enumerates the routes rather than trusting that every handler
   remembered, and the public route is tested for what it withholds as much as for what
   it answers.
4. **Two travellers on one process cannot see each other**, including when they present
   the same session id at the same moment.

Nothing here reaches the network. The bearer tests mint their own RS256 tokens against
a keypair generated in the fixture and substitute the signing-key lookup, so they test
this module's validation rules rather than an identity provider's availability.
"""

from __future__ import annotations

import base64
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travel_concierge import api, config, feedback, identity, kpi, store, telemetry
from travel_concierge.identity import (
    CLIENT_USER_HEADER,
    PLATFORM_USER_HEADER,
    PRINCIPAL_BLOB_HEADER,
    PRINCIPAL_ID_HEADER,
    PRINCIPAL_NAME_HEADER,
)

AUDIENCE = "api://ac-travel-test"
ISSUER = "https://login.microsoftonline.com/00000000-0000-0000-0000-000000000000/v2.0"

#: A trip-intent message that reliably produces telemetry to be scoped.
DISCOVER = "Somewhere warm in March with good food, around $3,000 for two"


# --------------------------------------------------------------------------------
# Fixtures and helpers
# --------------------------------------------------------------------------------

def _configure(monkeypatch, **env: str) -> None:
    """Set auth configuration and make it take effect.

    ``settings()`` is cached, so a ``monkeypatch.setenv`` on its own changes the
    environment and nothing else — a test that forgot the reset would pass while
    exercising the previous mode, which is the failure that looks most like success.
    """
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    config.reset_settings()
    identity.reset_key_cache()


@pytest.fixture
def signing_key():
    """A throwaway RSA keypair, one per test that needs one.

    Generated rather than committed. A private key in a repository is a finding even
    when it only ever signs test tokens, and the cost here is a few hundred
    milliseconds in the handful of tests that ask for it.
    """
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def bearer(monkeypatch, signing_key):
    """``bearer`` mode wired to the fixture keypair, with no network in the path.

    Returns a function that mints a token. Overriding any claim is how the negative
    cases are written, so that each one differs from the accepted token by exactly the
    thing under test and nothing else.
    """
    import jwt

    _configure(
        monkeypatch,
        AC_AUTH_MODE="bearer",
        AC_AUTH_AUDIENCE=AUDIENCE,
        AC_AUTH_ISSUER=ISSUER,
        AC_AUTH_JWKS_URL="https://example.invalid/keys",
    )
    monkeypatch.setattr(identity, "_signing_key", lambda token: signing_key.public_key())

    def mint(**overrides) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "nbf": now - 5,
            "exp": now + 600,
            "oid": "traveller-oid-1",
            "sub": "traveller-sub-1",
        }
        claims.update(overrides)
        for key in [k for k, v in claims.items() if v is None]:
            del claims[key]
        return jwt.encode(claims, signing_key, algorithm="RS256")

    return mint


def _principal_blob(**claims: str) -> str:
    """The base64 claims document Container Apps injects alongside the scalar headers."""
    payload = {"claims": [{"typ": typ, "val": val} for typ, val in claims.items()]}
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def _api_paths(app) -> list[tuple[str, str]]:
    """Every ``(method, concrete path)`` under ``/api`` this app serves."""
    out: list[tuple[str, str]] = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api"):
            continue
        concrete = re.sub(r"\{[^}]+\}", "guessed-id", path)
        for method in sorted(getattr(route, "methods", None) or []):
            if method in ("HEAD", "OPTIONS"):
                continue
            out.append((method, concrete))
    return out


# --------------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------------

def test_demo_mode_honours_the_header_and_admits_it_is_not_authentication():
    """The laptop case. The header is taken, and the answer says it was not checked.

    ``verified`` is the field that matters. Code downstream must be able to ask "was
    this authenticated" without first memorising which of three mode names count.
    """
    who = identity.resolve({CLIENT_USER_HEADER: "traveller-a"})
    assert who.user_id == "traveller-a"
    assert who.method == "demo"
    assert who.verified is False
    assert who.anonymous is True


def test_demo_mode_falls_back_to_the_configured_traveller():
    """No header at all is the ``curl`` case, and it must not be an empty traveller id.

    An empty id would put every header-less caller into one shared partition, which is
    one shared itinerary.
    """
    who = identity.resolve({})
    assert who.user_id == config.settings().demo_user_id
    assert who.verified is False


def test_platform_mode_refuses_a_request_with_no_principal(monkeypatch):
    _configure(monkeypatch, AC_AUTH_MODE="platform")
    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({})
    assert caught.value.code == "unauthenticated"
    assert caught.value.status == 401


def test_platform_mode_ignores_the_identity_the_caller_asserts(monkeypatch):
    """The header the UI still sends is dropped, not honoured and not refused.

    Served rather than refused because the request is about to be answered correctly
    anyway, as the verified traveller. What must never happen is it being answered *as
    the asserted id*.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platform")
    who = identity.resolve({
        PRINCIPAL_ID_HEADER: "verified-oid",
        PRINCIPAL_NAME_HEADER: "Someone",
        CLIENT_USER_HEADER: "somebody-else",
        PLATFORM_USER_HEADER: "somebody-else-again",
    })
    assert who.user_id == "verified-oid"
    assert who.verified is True
    assert who.display_name == "Someone"


def test_the_ignored_assertion_is_recorded_without_naming_anyone(monkeypatch):
    """The guardrail says an attempt happened. It does not say who was impersonated.

    Writing the asserted id into a log puts a traveller id in front of the one reader
    who must not have it — whoever just tried to use it.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platform")
    telemetry.bind_session("s-guard", "verified-oid", "t-guard")
    identity.resolve({
        PRINCIPAL_ID_HEADER: "verified-oid",
        CLIENT_USER_HEADER: "victim-traveller-id",
    })

    fired = [
        r for r in telemetry.turn_events("t-guard")
        if r.get("name") == "client_identity_ignored"
    ]
    assert len(fired) == 1, "an ignored assertion must leave evidence"
    assert "victim-traveller-id" not in json.dumps(fired[0])


def test_a_client_echoing_its_own_verified_id_is_not_reported(monkeypatch):
    """Otherwise every request from a well-behaved UI is a guardrail event, and the one
    case worth reading is buried under them."""
    _configure(monkeypatch, AC_AUTH_MODE="platform")
    telemetry.bind_session("s-quiet", "verified-oid", "t-quiet")
    identity.resolve({
        PRINCIPAL_ID_HEADER: "verified-oid",
        CLIENT_USER_HEADER: "verified-oid",
    })
    assert not [
        r for r in telemetry.turn_events("t-quiet")
        if r.get("name") == "client_identity_ignored"
    ]


def test_platform_mode_reads_the_base64_principal_blob(monkeypatch):
    """The scalar header is documented as an example of what the platform injects, not
    as a guarantee. A deployment that gets the blob and not the scalar must
    authenticate rather than 401."""
    _configure(monkeypatch, AC_AUTH_MODE="platform")
    who = identity.resolve({
        PRINCIPAL_BLOB_HEADER: _principal_blob(**{
            "http://schemas.microsoft.com/identity/claims/objectidentifier": "blob-oid",
            "preferred_username": "someone@example.invalid",
        }),
    })
    assert who.user_id == "blob-oid"
    assert who.verified is True


def test_a_malformed_principal_blob_is_a_refusal_and_not_a_crash(monkeypatch):
    """Garbage in that header is either a misconfigured ingress or somebody probing.
    Both deserve the ordinary "no verified principal" answer."""
    _configure(monkeypatch, AC_AUTH_MODE="platform")
    for blob in ("not-base64-at-all!!", base64.b64encode(b"{not json").decode(), ""):
        with pytest.raises(identity.AuthError) as caught:
            identity.resolve({PRINCIPAL_BLOB_HEADER: blob})
        assert caught.value.code == "unauthenticated"


def test_an_unknown_mode_refuses_to_start(monkeypatch):
    """A misspelled mode is a startup failure, not a substitution.

    ``mode()`` degrades an unrecognised value to ``platform``, which is the right
    backstop for a request already in flight and the wrong thing to run on. Someone who
    typed ``beare`` meant "verify the signature"; what they would get is a process that
    verifies nothing and believes ``x-ms-client-principal-id`` instead. That is a
    *change of trust method*, and it happens silently, with a health endpoint that reads
    as authenticated.
    """
    _configure(monkeypatch, AC_AUTH_MODE="beare")
    problem = identity.startup_problem()
    assert "beare" in problem
    assert "bearer" in problem, "the message must name the valid modes"

    with pytest.raises(RuntimeError, match="beare"):
        with TestClient(api.create_app()):
            pass


def test_an_unknown_mode_refuses_the_request_instead_of_substituting_one(monkeypatch):
    """The other half of the startup guard, for a process that came up some other way.

    "Fails closed at request time" was the old claim here and it was too weak: the typo
    degraded to ``platform``, so the request was answered — under a trust method nobody
    configured. The header that makes this dangerous is the platform principal, because
    that is exactly what the substituted mode believes; a fabricated
    ``x-ms-client-principal-id`` came back as a *verified* traveller. Every shape is now
    refused before the headers are read.

    503 rather than 401 on purpose. Nothing is wrong with the caller and no credential
    they could present would help, so "come back when this is fixed" is the honest
    answer and the one a client can act on.

    ``mode()`` and ``verifies_identity()`` stay total and still report the fallback —
    they answer "what would this process do", they are read by health output, and the
    refusal belongs where the answer is acted on rather than in the accessor.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platfrom")
    assert identity.unknown_mode() == "platfrom"
    assert identity.mode() == "platform", "the accessor still reports the fallback"
    assert identity.verifies_identity() is True

    for headers in (
        {CLIENT_USER_HEADER: "traveller-a"},
        {PRINCIPAL_ID_HEADER: "forged-oid", PRINCIPAL_NAME_HEADER: "Someone"},
        {},
    ):
        with pytest.raises(identity.AuthError) as caught:
            identity.resolve(headers)
        assert caught.value.code == "auth_misconfigured"
        assert caught.value.status == 503

    # A correctly spelled mode is untouched: the same fabricated principal is still
    # refused, but as an ordinary unauthenticated request rather than as our own fault.
    _configure(
        monkeypatch,
        AC_AUTH_MODE="bearer", AC_AUTH_AUDIENCE=AUDIENCE, AC_AUTH_ISSUER=ISSUER,
        AC_AUTH_JWKS_URL="https://example.invalid/keys",
    )
    assert identity.unknown_mode() == ""
    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({PRINCIPAL_ID_HEADER: "forged-oid"})
    assert caught.value.code == "unauthenticated"


def test_platform_mode_will_not_start_without_an_attested_ingress(monkeypatch):
    """The mode name is a claim about the network. This is where it has to be true.

    ``platform`` trusts ``x-ms-client-principal-id``, which any client can type. It is
    worth something only if the ingress in front of this process strips that header and
    re-injects it after a sign-in. Setting the mode asserts that boundary exists;
    without this flag, nobody has actually said they built it, and a container with
    external ingress and no authentication configuration would serve every forged
    header as a verified traveller.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platform", AC_ENV="prod")
    problem = identity.startup_problem()
    assert "AC_AUTH_TRUSTED_INGRESS" in problem
    assert "x-ms-client-principal-id" in problem, "the message must say what is trusted"
    assert "bearer" in problem, "the message must offer the mode that needs no assumption"

    _configure(monkeypatch, AC_AUTH_TRUSTED_INGRESS="1")
    assert identity.startup_problem() == ""


def test_a_laptop_needs_no_attestation(monkeypatch):
    """``AC_ENV=local`` is a developer's machine, where the only client is them."""
    _configure(
        monkeypatch, AC_AUTH_MODE="platform", AC_ENV="local", AC_AUTH_TRUSTED_INGRESS="0",
    )
    assert identity.startup_problem() == ""


# --------------------------------------------------------------------------------
# Bearer tokens
# --------------------------------------------------------------------------------

def test_bearer_mode_accepts_a_correctly_signed_token(bearer):
    who = identity.resolve({"authorization": "Bearer " + bearer()})
    assert who.user_id == "traveller-oid-1", "oid is preferred over sub"
    assert who.method == "bearer"
    assert who.verified is True
    assert who.issuer == ISSUER


def test_bearer_mode_falls_back_to_sub_when_there_is_no_oid(bearer):
    who = identity.resolve({"authorization": "Bearer " + bearer(oid=None)})
    assert who.user_id == "traveller-sub-1"


def test_bearer_mode_requires_the_scheme(bearer):
    for header in ("", "Basic abc", "Bearer", "Bearer    "):
        with pytest.raises(identity.AuthError) as caught:
            identity.resolve({"authorization": header})
        assert caught.value.code == "unauthenticated"


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"exp": int(time.time()) - 60}, "token_expired"),
        ({"aud": "api://some-other-app"}, "wrong_audience"),
        ({"iss": "https://login.microsoftonline.com/other/v2.0"}, "wrong_issuer"),
        ({"exp": None}, "invalid_token"),
        ({"aud": None}, "invalid_token"),
        ({"iss": None}, "invalid_token"),
    ],
    ids=["expired", "wrong-audience", "wrong-issuer", "no-exp", "no-aud", "no-iss"],
)
def test_bearer_mode_rejects_a_token_that_is_not_for_us(bearer, overrides, expected):
    """A well-signed token is not the same thing as a token meant for this application.

    The same tenant signs every application's tokens with the same keys, so signature
    alone would accept a token minted for anything else in the directory. The three
    ``None`` cases cover the other half of that: a claim that is simply absent must be
    a failure rather than a check that trivially passes.
    """
    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({"authorization": "Bearer " + bearer(**overrides)})
    assert caught.value.code == expected
    assert caught.value.status == 401


def test_bearer_mode_rejects_a_tampered_token(bearer):
    """Editing a claim after signing must not survive. This is the whole point."""
    head, payload, signature = bearer().split(".")
    decoded = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    decoded["oid"] = "somebody-elses-oid"
    forged = base64.urlsafe_b64encode(
        json.dumps(decoded).encode("utf-8")
    ).decode("ascii").rstrip("=")

    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({"authorization": f"Bearer {head}.{forged}.{signature}"})
    assert caught.value.code == "invalid_token"


def test_bearer_mode_rejects_an_unsigned_token(bearer):
    """``alg: none`` is the oldest attack on this and it is still worth a test.

    It passes only if the verifier takes the algorithm from the token instead of from
    its own configuration, which is exactly what ``algorithms=`` prevents.
    """
    import jwt

    now = int(time.time())
    unsigned = jwt.encode(
        {"iss": ISSUER, "aud": AUDIENCE, "exp": now + 600, "oid": "forged"},
        key=None,
        algorithm="none",
    )
    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({"authorization": "Bearer " + unsigned})
    assert caught.value.code == "invalid_token"


def test_every_rejection_says_the_same_thing_to_the_caller(bearer):
    """Distinguishing "bad signature" from "unknown key" for the caller is an oracle
    that helps exactly one kind of caller."""
    messages = set()
    for token in (
        bearer()[:-4] + "AAAA",                       # signature does not verify
        "not.a.token",                                # not even three segments
    ):
        with pytest.raises(identity.AuthError) as caught:
            identity.resolve({"authorization": "Bearer " + token})
        messages.add(caught.value.detail)
    assert len(messages) == 1


@pytest.mark.parametrize(
    "raise_it",
    [
        # The one that actually happens, and the one this test used to miss. PyJWT
        # raises it from ``fetch_data`` when the JWKS URL will not answer — and it is a
        # ``PyJWTError`` subclass, so a handler ordered on readability rather than on the
        # library's real hierarchy swallows it into "that token did not validate".
        pytest.param(
            lambda jwt: jwt.PyJWKClientConnectionError("connection refused"),
            id="jwks-unreachable",
        ),
        # The endpoint answered and the answer was useless. Also the provider's problem.
        pytest.param(
            lambda jwt: jwt.PyJWKSetError("The JWK Set did not contain any usable keys"),
            id="empty-key-set",
        ),
        # Anything the library did not wrap: a socket timeout, a TLS failure, a proxy
        # returning a login page. The backstop, kept because it is the case nobody can
        # enumerate in advance.
        pytest.param(lambda jwt: RuntimeError("connection refused"), id="unwrapped"),
    ],
)
def test_an_unreachable_provider_is_503_and_not_401(monkeypatch, bearer, raise_it):
    """A JWKS endpoint that is down is our outage, not a bad credential.

    401 would tell every caller in the world to go and re-authenticate against an
    identity provider that is working perfectly — and it would file our own outage
    under a metric that reads as credential failures, which is where it would sit
    unnoticed.

    The exception *types* here are the point. This test used to raise ``RuntimeError``,
    which reaches the same branch by a different route and so passed while the real
    failure returned 401.
    """
    import jwt

    def explode(token):
        raise raise_it(jwt)

    monkeypatch.setattr(identity, "_signing_key", explode)
    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({"authorization": "Bearer " + bearer()})
    assert caught.value.code == "key_lookup_failed"
    assert caught.value.status == 503


def test_a_key_id_the_provider_does_not_publish_is_still_401(monkeypatch, bearer):
    """The control that stops the fix above from being too wide.

    ``PyJWKClientError`` is the parent of the connection error, and PyJWT also raises
    the bare parent for *"Unable to find a signing key that matches"* — a ``kid`` the
    provider does not publish. That comes out of the token's own header, so it is a
    statement about the credential and belongs in 401. Catching the parent would be the
    obvious way to fix the branch above and would quietly turn every forged or stale
    token into "we are having an outage", which is both wrong to the caller and a
    graph that hides real attacks under a green service.
    """
    import jwt

    def explode(token):
        raise jwt.PyJWKClientError('Unable to find a signing key that matches: "abc"')

    monkeypatch.setattr(identity, "_signing_key", explode)
    with pytest.raises(identity.AuthError) as caught:
        identity.resolve({"authorization": "Bearer " + bearer()})
    assert caught.value.code == "invalid_token"
    assert caught.value.status == 401


# --------------------------------------------------------------------------------
# Startup
# --------------------------------------------------------------------------------

def test_startup_refuses_anonymous_mode_in_a_deployed_environment(monkeypatch):
    """The one failure where starting successfully is worse than not starting.

    Nothing looks wrong until somebody reads another traveller's bookings.
    """
    _configure(monkeypatch, AC_AUTH_MODE="demo", AC_ENV="prod", AC_AUTH_ALLOW_DEMO="0")
    problem = identity.startup_problem()
    assert "AC_AUTH_MODE=demo" in problem
    assert "AC_AUTH_ALLOW_DEMO" in problem, "the message must say how to opt in on purpose"

    # ...and a deliberate anonymous deployment is allowed to say so.
    _configure(monkeypatch, AC_AUTH_ALLOW_DEMO="1")
    assert identity.startup_problem() == ""


def test_startup_refuses_bearer_mode_with_no_audience(monkeypatch):
    """Signature validation without an audience accepts a token minted for any other
    application in the same directory, and the first request succeeding is the bad
    outcome."""
    _configure(
        monkeypatch,
        AC_AUTH_MODE="bearer", AC_AUTH_AUDIENCE="",
        AC_AUTH_ISSUER=ISSUER, AC_AUTH_JWKS_URL="https://example.invalid/keys",
    )
    assert "AC_AUTH_AUDIENCE" in identity.startup_problem()


def test_startup_refuses_bearer_mode_with_no_issuer_or_tenant(monkeypatch):
    _configure(
        monkeypatch,
        AC_AUTH_MODE="bearer", AC_AUTH_AUDIENCE=AUDIENCE,
        AC_AUTH_ISSUER="", AC_AUTH_JWKS_URL="", AC_AUTH_TENANT_ID="",
        AZURE_TENANT_ID="",
    )
    problem = identity.startup_problem()
    assert "AC_AUTH_JWKS_URL" in problem and "AC_AUTH_ISSUER" in problem


def test_a_tenant_id_is_enough_on_its_own(monkeypatch):
    """Naming the tenant derives both endpoints, so the common deployment needs two
    variables rather than four."""
    _configure(
        monkeypatch,
        AC_AUTH_MODE="bearer", AC_AUTH_AUDIENCE=AUDIENCE,
        AC_AUTH_ISSUER="", AC_AUTH_JWKS_URL="",
        AC_AUTH_TENANT_ID="00000000-0000-0000-0000-000000000000",
    )
    assert identity.startup_problem() == ""


def test_the_api_refuses_to_start_when_the_configuration_cannot_do_what_it_says(monkeypatch):
    _configure(monkeypatch, AC_AUTH_MODE="demo", AC_ENV="prod", AC_AUTH_ALLOW_DEMO="0")
    with pytest.raises(RuntimeError, match="AC_AUTH_MODE=demo"):
        with TestClient(api.create_app()):
            pass


# --------------------------------------------------------------------------------
# The HTTP boundary
# --------------------------------------------------------------------------------

def test_every_api_route_is_authenticated_unless_it_is_named_public(monkeypatch, clean_store):
    """Enumerated rather than asserted route by route.

    Four handlers had forgotten the check before it moved into middleware, which is the
    failure mode a per-handler control has: it is correct only while nobody adds a route
    and forgets, and the failure is silent. A new route added tomorrow fails here until
    somebody either authenticates it or names it in ``PUBLIC``.

    Naming it there is the deliberate act this test exists to require, not a hole in it:
    two routes are public, and both had to be written down to get that way.
    """
    # ``AC_ENV=test`` is a deployed environment as far as the startup check is concerned,
    # so platform mode has to say the ingress boundary exists before the app will come up.
    _configure(monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1")
    app = api.create_app()
    paths = _api_paths(app)
    assert len(paths) >= 8, "the route scan found almost nothing; it is probably broken"

    with TestClient(app) as client:
        for method, path in paths:
            response = client.request(method, path, json={"message": "hello"})
            if path in api._IdentityMiddleware.PUBLIC:
                assert response.status_code == 200, f"{method} {path} should be public"
                continue
            assert response.status_code == 401, f"{method} {path} answered unauthenticated"
            assert response.json()["error"] == "unauthenticated"


def test_health_reports_what_this_process_actually_does(monkeypatch, clean_store):
    """Two fields, not one. ``auth_mode`` is what somebody configured; the other is
    what the running system does with a request, and an anonymous deployment must not
    be able to look authenticated on the endpoint that attests to it."""
    _configure(monkeypatch, AC_AUTH_MODE="demo", AC_AUTH_ALLOW_DEMO="1")
    with TestClient(api.create_app()) as client:
        body = client.get("/api/health").json()
    assert body["auth_mode"] == "demo"
    assert body["identity_verified"] is False


def test_health_publishes_no_directory_or_application_addresses(monkeypatch, clean_store):
    """None of the ``auth_*`` values is secret, and together on an unauthenticated
    endpoint they are a map of exactly what to mint a token against."""
    _configure(
        monkeypatch,
        AC_AUTH_MODE="bearer", AC_AUTH_AUDIENCE=AUDIENCE, AC_AUTH_ISSUER=ISSUER,
        AC_AUTH_JWKS_URL="https://example.invalid/keys",
        AC_AUTH_TENANT_ID="11111111-2222-3333-4444-555555555555",
    )
    with TestClient(api.create_app()) as client:
        published = json.dumps(client.get("/api/health").json())
    for secret_ish in (AUDIENCE, ISSUER, "11111111-2222-3333-4444-555555555555",
                       "https://example.invalid/keys"):
        assert secret_ish not in published
    assert '"auth_mode": "bearer"' in published


def test_a_refusal_still_carries_cors_headers(monkeypatch, clean_store):
    """Ordering, and it is load-bearing.

    ``add_middleware`` inserts at position 0 and the stack is built in reverse, so the
    identity check has to be added *first* for CORS to end up outside it. Get that
    backwards and a browser sees an opaque cross-origin failure instead of a 401 — no
    status, no body, nothing in the console that names the cause.
    """
    _configure(
        monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1",
        AC_CORS_ORIGINS="http://localhost:5173",
    )
    with TestClient(api.create_app()) as client:
        response = client.get("/api/kpi", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 401
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


# --------------------------------------------------------------------------------
# What an unauthenticated browser is told
# --------------------------------------------------------------------------------

def test_the_discovery_endpoint_answers_a_caller_who_has_no_credential(monkeypatch, clean_store):
    """The one question that cannot be asked from behind the check it is about.

    A browser arriving with no principal is refused everywhere else, correctly. If the
    endpoint that says *how to sign in* were refused along with the rest, the only
    recovery this application offers would be reachable only by somebody who had
    already recovered.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1")
    with TestClient(api.create_app()) as client:
        response = client.get("/api/auth")

    assert response.status_code == 200, "the sign-in route answered the signed-out case with a refusal"
    body = response.json()
    assert body["signed_in"] is False
    assert body["browser_sign_in"] is True
    assert body["sign_in_url"].startswith("/.auth/login/")
    assert body["sign_out_url"].startswith("/.auth/logout")
    assert body["user_id"] == ""
    assert body["display_name"] == ""


def test_a_verified_principal_is_reported_as_signed_in(monkeypatch, clean_store):
    """Same endpoint, same caller, after the hop it just described.

    The client polls this to find out whether the round trip through the ingress
    actually worked. Reporting ``signed_in`` from the mode rather than from the
    credential on *this* request would make the answer identical before and after the
    login, and a sign-in button that never goes away is indistinguishable from one that
    does not work.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1")
    with TestClient(api.create_app()) as client:
        body = client.get("/api/auth", headers={
            PRINCIPAL_ID_HEADER: "verified-oid",
            PRINCIPAL_NAME_HEADER: "Someone",
        }).json()

    assert body["signed_in"] is True
    assert body["user_id"] == "verified-oid"
    assert body["display_name"] == "Someone"
    assert body["method"] == "platform"


@pytest.mark.parametrize("env", [
    pytest.param({"AC_AUTH_MODE": "demo", "AC_AUTH_ALLOW_DEMO": "1"}, id="demo"),
    pytest.param(
        {"AC_AUTH_MODE": "bearer", "AC_AUTH_AUDIENCE": AUDIENCE, "AC_AUTH_ISSUER": ISSUER,
         "AC_AUTH_JWKS_URL": "https://example.invalid/keys"},
        id="bearer",
    ),
])
def test_no_sign_in_is_offered_where_a_browser_could_not_complete_one(monkeypatch, clean_store, env):
    """Offering a button that cannot work is worse than offering none.

    ``demo`` authenticates nobody, so there is nothing to complete; ``bearer`` expects a
    token the caller already holds, and a browser has no way to mint one. In both the
    honest answer is that this deployment has no sign-in a person can perform from here,
    which is what lets the client say so instead of looping through a redirect that
    returns them unchanged.
    """
    _configure(monkeypatch, **env)
    with TestClient(api.create_app()) as client:
        body = client.get("/api/auth").json()

    assert body["browser_sign_in"] is False
    assert body["sign_in_url"] == ""
    assert body["sign_out_url"] == ""


@pytest.mark.parametrize("stated, offered", [
    pytest.param(None, True, id="unset-keeps-inferring"),
    pytest.param("", True, id="blank-is-nobody-saying-either"),
    pytest.param("1", True, id="stated-yes"),
    pytest.param("true", True, id="stated-yes-in-words"),
    pytest.param("0", False, id="stated-no"),
    pytest.param("false", False, id="stated-no-in-words"),
    pytest.param("maybe", False, id="anything-that-is-not-a-yes"),
])
def test_a_platform_ingress_with_no_login_behind_it_can_say_so(
    monkeypatch, clean_store, stated, offered,
):
    """``platform`` is two postures wearing one mode name, and only one has a login.

    Given a client secret, the ingress runs the authorization-code exchange and
    ``/.auth/login/aad`` is a sign-in a person completes. Without one it validates tokens
    that arrive and answers everyone else 401 — same mode, same default sign-in URL, no
    login anywhere. Inferring the capability from the URL therefore advertised a button
    whose first hop is a refusal, and the deployment is the only party that knows which of
    the two it built.

    Unset keeps inferring rather than defaulting to "no", and that is the point of the
    third state: the revisions running today predate this variable, so reading silence as
    a refusal would withdraw a working sign-in from every deployment that never answered
    the question. A value set to nothing is the same silence. Anything that is not a yes
    is a no, because the only reason to set this at all is to say no.
    """
    # Explicitly, rather than trusting the ambient environment: the "unset" case is the
    # one this test exists for, and a developer whose shell exports the variable would
    # otherwise see it pass while testing something else.
    monkeypatch.delenv("AC_AUTH_BROWSER_SIGN_IN", raising=False)
    env = {"AC_AUTH_MODE": "platform", "AC_AUTH_TRUSTED_INGRESS": "1"}
    if stated is not None:
        env["AC_AUTH_BROWSER_SIGN_IN"] = stated
    _configure(monkeypatch, **env)
    with TestClient(api.create_app()) as client:
        body = client.get("/api/auth").json()

    assert body["browser_sign_in"] is offered
    # Both addresses follow the capability. Publishing a URL for a login that cannot be
    # completed is the same defect in a different field, and the client reads these.
    assert bool(body["sign_in_url"]) is offered
    assert bool(body["sign_out_url"]) is offered
    # What this does *not* say. The mode is unchanged and the identity attestation with
    # it: an ingress with no login still injects a verified principal for the callers who
    # do arrive with a token, and a client must not read "no sign-in" as a downgrade.
    assert body["mode"] == "platform"
    assert body["identity_verified"] is True


@pytest.mark.parametrize("elsewhere", [
    pytest.param("https://login.example.invalid/authorize?redirect_uri=%2F", id="absolute"),
    pytest.param("//login.example.invalid/.auth/login/aad", id="protocol-relative"),
    pytest.param("http://127.0.0.1:5173/.auth/login/aad", id="other-port"),
    # Three spellings of the protocol-relative case that this endpoint used to publish,
    # because the old check asked whether the string began with one "/" and not two —
    # which is not what a browser asks. A backslash in the authority position is read as
    # a forward slash, and TAB, LF and CR are removed from a URL before it is parsed, so
    # each of these is "//login.example.invalid" by the time it is navigated to.
    pytest.param("/\\login.example.invalid/.auth/login/aad", id="backslash-authority"),
    pytest.param("/\t/login.example.invalid/.auth/login/aad", id="tab-then-slash"),
    pytest.param("/\n/login.example.invalid/.auth/login/aad", id="newline-then-slash"),
    pytest.param("/\r/login.example.invalid/.auth/login/aad", id="carriage-return-then-slash"),
])
def test_a_sign_in_address_that_leaves_this_origin_is_not_published(monkeypatch, clean_store, elsewhere):
    """What this endpoint publishes is what the client navigates to.

    The URL arrives from configuration and ends up in ``window.location.assign``, so an
    absolute value here is an open redirect wearing a sign-in button: the person clicked
    *Sign in* and did exactly what the application told them to. Refused at the point of
    publication rather than trusted to be right, because the deployment that gets this
    wrong is the one nobody is looking at.
    """
    _configure(
        monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1",
        AC_AUTH_SIGN_IN_URL=elsewhere,
    )
    with TestClient(api.create_app()) as client:
        body = client.get("/api/auth").json()

    assert body["sign_in_url"] == ""
    assert body["browser_sign_in"] is False, "an unusable address still offered as a sign-in"
    assert "example.invalid" not in json.dumps(body)
    assert "127.0.0.1" not in json.dumps(body)


@pytest.mark.parametrize("elsewhere", [
    pytest.param("https://login.example.invalid/logout", id="absolute"),
    pytest.param("//login.example.invalid/.auth/logout", id="protocol-relative"),
    pytest.param("/\\login.example.invalid/.auth/logout", id="backslash-authority"),
    pytest.param("/\t/login.example.invalid/.auth/logout", id="tab-then-slash"),
    pytest.param("/\n/login.example.invalid/.auth/logout", id="newline-then-slash"),
    pytest.param("/\r/login.example.invalid/.auth/logout", id="carriage-return-then-slash"),
])
def test_a_sign_out_address_that_leaves_this_origin_is_not_published(
    monkeypatch, clean_store, elsewhere,
):
    """The same guard, on the button people press when they want to be safe.

    *Sign out* is navigated to exactly as *Sign in* is, and is pressed in the moments
    when somebody is most inclined to trust what the page tells them — on a shared
    machine, or after something looked wrong. A sign-out that leaves this origin is an
    open redirect with the most reassuring label in the application on it.
    """
    _configure(
        monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1",
        AC_AUTH_SIGN_OUT_URL=elsewhere,
    )
    with TestClient(api.create_app()) as client:
        body = client.get("/api/auth").json()

    # Non-vacuous: a deployment with no browser sign-in publishes an empty sign-out too,
    # so without this the test would pass whether or not the guard ran at all.
    assert body["browser_sign_in"] is True, "sign-out guard never reached"
    assert body["sign_out_url"] == ""
    assert "example.invalid" not in json.dumps(body)


def test_the_discovery_endpoint_publishes_no_directory_or_application_addresses(monkeypatch, clean_store):
    """Public, so it is held to ``/api/health``'s rule and not to a weaker one.

    The temptation on an endpoint named ``/api/auth`` is to return the tenant, the
    application registration and the issuer, since a client *could* use them to build a
    login. It does not need them — the ingress beside it runs the login — and together
    on an unauthenticated endpoint they are a map of what to mint a token against.
    """
    _configure(
        monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1",
        AC_AUTH_AUDIENCE=AUDIENCE, AC_AUTH_ISSUER=ISSUER,
        AC_AUTH_TENANT_ID="11111111-2222-3333-4444-555555555555",
        AC_AUTH_JWKS_URL="https://example.invalid/keys",
    )
    with TestClient(api.create_app()) as client:
        published = json.dumps(client.get("/api/auth").json())

    for secret_ish in (AUDIENCE, ISSUER, "11111111-2222-3333-4444-555555555555",
                       "https://example.invalid/keys"):
        assert secret_ish not in published
    assert '"mode": "platform"' in published


def test_the_discovery_endpoint_is_not_a_way_to_assert_an_identity(monkeypatch, clean_store):
    """Public and reflective, which is the combination worth a test of its own.

    It echoes ``user_id`` back, and the client-asserted header is still on the wire in
    demo deployments. If this route read that header in platform mode, an anonymous
    caller could name themselves on the one endpoint that does not check, and a client
    that believed the echo would render somebody else's name over an empty session.
    """
    _configure(monkeypatch, AC_AUTH_MODE="platform", AC_AUTH_TRUSTED_INGRESS="1")
    with TestClient(api.create_app()) as client:
        body = client.get("/api/auth", headers={
            CLIENT_USER_HEADER: "somebody-else",
            PLATFORM_USER_HEADER: "somebody-else-again",
        }).json()

    assert body["signed_in"] is False
    assert body["user_id"] == ""
    assert "somebody-else" not in json.dumps(body)


# --------------------------------------------------------------------------------
# Ownership
# --------------------------------------------------------------------------------

@pytest.fixture
def demo_client(monkeypatch, clean_store):
    """Anonymous mode, so each request's traveller is whatever header it carries.

    That is the harder case to get right, not the easier one: the ids are attacker-
    chosen by construction, so every ownership check has to hold on its own rather than
    because an identity provider happened to hand out different subjects.
    """
    _configure(monkeypatch, AC_AUTH_MODE="demo", AC_AUTH_ALLOW_DEMO="1")
    with TestClient(api.create_app()) as client:
        yield client


def _turn(client, user: str, session: str, message: str = DISCOVER) -> dict:
    response = client.post(
        "/api/chat",
        json={"message": message, "session_id": session},
        headers={CLIENT_USER_HEADER: user},
    )
    assert response.status_code == 200
    return response.json()


def test_a_guessed_turn_id_is_a_404_for_everyone_but_its_owner(demo_client):
    """Indistinguishable from a turn that aged out of the window, on purpose. A
    distinct "not yours" would confirm the id exists, which is the one bit an
    enumerating caller is looking for."""
    turn = _turn(demo_client, "traveller-a", "sess-trace")["turn_id"]

    mine = demo_client.get(
        f"/api/turn/{turn}/trace", headers={CLIENT_USER_HEADER: "traveller-a"},
    )
    assert mine.status_code == 200
    assert mine.json()["events"]

    theirs = demo_client.get(
        f"/api/turn/{turn}/trace", headers={CLIENT_USER_HEADER: "traveller-b"},
    )
    assert theirs.status_code == 404


def test_a_guessed_session_id_returns_its_shape_and_none_of_the_data(demo_client):
    """The docstring on ``session_state`` has promised this for a while. Until the
    activity feed was scoped it was only true of the itinerary."""
    _turn(demo_client, "traveller-a", "sess-shape")

    mine = demo_client.get(
        "/api/session/sess-shape", headers={CLIENT_USER_HEADER: "traveller-a"},
    ).json()
    theirs = demo_client.get(
        "/api/session/sess-shape", headers={CLIENT_USER_HEADER: "traveller-b"},
    ).json()

    assert mine["activity"], "the owner must still see their own turn"
    assert theirs["activity"] == []
    assert theirs["itinerary"] is None
    assert theirs["session_id"] == "sess-shape", "the shape is the same; the contents are not"


def test_feedback_is_summarised_per_caller(demo_client):
    """``rated_turns`` is a list of turn ids and the endpoint above accepts a turn id,
    so an unscoped summary here would be an enumeration source with a reader attached."""
    turn = _turn(demo_client, "traveller-a", "sess-fb")["turn_id"]
    posted = demo_client.post(
        "/api/feedback",
        json={"turn_id": turn, "metric": "task_completion", "score": 1,
              "session_id": "sess-fb"},
        headers={CLIENT_USER_HEADER: "traveller-a"},
    )
    assert posted.status_code == 200

    for scope in ("", "?session_id=sess-fb"):
        mine = demo_client.get(
            "/api/feedback" + scope, headers={CLIENT_USER_HEADER: "traveller-a"},
        ).json()
        theirs = demo_client.get(
            "/api/feedback" + scope, headers={CLIENT_USER_HEADER: "traveller-b"},
        ).json()
        assert any(turn in entry for entry in mine["rated_turns"]), scope
        assert theirs["rated_turns"] == [], scope

    # And the word an operator reads matches what the numbers cover.
    assert demo_client.get(
        "/api/feedback", headers={CLIENT_USER_HEADER: "traveller-a"},
    ).json()["scope"] == "caller"


def test_rating_someone_elses_turn_over_http_attaches_it_to_nothing(demo_client):
    """The same property as the annotation test below, through the route rather than
    around it.

    ``POST /api/feedback`` bound the caller-supplied turn id before anything had
    checked it, so it reached every event the request emitted and the document that
    request stored. Downstream that was enough on its own: ``summary`` counted the
    other traveller's turn as annotated, ``regressions`` exported their tool sequence under
    this comment, and ``agreement`` paired this verdict with the judge's score of a
    conversation the rater never had.

    Still a 200, and still recorded. A refusal would answer "that turn is not yours"
    for a turn that exists and "no such turn" for one that does not, which is the
    enumeration oracle ``/api/turn/{turn_id}/trace`` goes out of its way not to be.
    """
    turn = _turn(demo_client, "traveller-a", "sess-foreign")["turn_id"]

    posted = demo_client.post(
        "/api/feedback",
        json={"turn_id": turn, "metric": "task_completion", "score": 0,
              "session_id": "sess-foreign", "comment": "not mine to rate"},
        headers={CLIENT_USER_HEADER: "traveller-b"},
    )
    assert posted.status_code == 200
    assert posted.json()["turn_id"] == "", "the body's turn id came back as a join key"

    events = telemetry.event_log().read()
    theirs = [r for r in feedback.annotations(events) if r.get("user_id") == "traveller-b"]
    assert len(theirs) == 1, "the rating is recorded; that was never in question"
    assert theirs[0]["annotated_turn_id"] == "", "it is recorded against no turn"

    # And nothing downstream picks the turn up on their behalf.
    assert feedback.summary(events)["annotated_turns"] == 0, (
        "somebody else's rating made this turn count as annotated"
    )
    assert all(row["tools_called"] == [] for row in feedback.regressions(events)), (
        "the regression export carried one traveller's tools under another's judgement"
    )


def test_two_travellers_on_one_session_id_at_the_same_time_stay_apart(demo_client):
    """Concurrent, same session id, one process.

    Session ids come from the client and nothing stops two people presenting the same
    one. The isolation has to come from the traveller id being carried per request — a
    context variable copied into each task — and not from the ids happening to differ.
    """
    session = "sess-collide"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_turn, demo_client, "traveller-a", session),
            pool.submit(_turn, demo_client, "traveller-b", session,
                        "Plan 5 days in Kyoto from Lisbon in November"),
        ]
        results = [f.result() for f in futures]
    assert all(r["reply"] for r in results)

    everything = telemetry.session_events(session)
    a = demo_client.get(
        f"/api/session/{session}", headers={CLIENT_USER_HEADER: "traveller-a"},
    ).json()
    b = demo_client.get(
        f"/api/session/{session}", headers={CLIENT_USER_HEADER: "traveller-b"},
    ).json()

    assert a["activity"] and b["activity"]
    assert len(a["activity"]) < len(everything), "traveller-a saw more than their own turn"
    assert len(b["activity"]) < len(everything), "traveller-b saw more than their own turn"
    assert len(a["activity"]) + len(b["activity"]) == len(everything), (
        "every event in the session must belong to exactly one of the two travellers"
    )


@pytest.fixture
def traced():
    """A real SDK tracer provider, so turns have trace and span ids to fight over.

    The rest of this suite runs with no provider at all, which is the honest offline
    default and also the reason the defect below survived: with no ids to resolve,
    every annotation is uncorrelated and an unscoped lookup looks identical to a scoped
    one. The ownership of a trace id cannot be tested without a trace id.

    ``telemetry.tracer`` is swapped rather than the global provider. That name is bound
    once at import and the proxy behind it caches a real tracer the first time anything
    opens a span, so in a full-suite run this fixture used to hand back spans belonging
    to whichever provider an earlier test installed — already shut down, exporting
    nothing, and still issuing perfectly valid ids. These tests only read the ids, so
    they passed either way; the sibling test in ``test_feedback.py`` that reads the
    exporter did not, and this is the same defect seen from the end that noticed.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous = telemetry.tracer
    telemetry.tracer = provider.get_tracer("test.identity_traces")
    try:
        yield
    finally:
        telemetry.tracer = previous
        provider.shutdown()


def _served_turn(turn_id: str, user: str, session: str) -> tuple[str, str]:
    """One finished turn belonging to ``user``, as the planner leaves it behind."""
    telemetry.bind_session(session, user, turn_id)
    with telemetry.stage("orchestration", mode="offline") as span:
        telemetry.bind_trace(span)
        telemetry.business_event("turn_completed", mode="offline")
    return telemetry.turn_trace_ids(turn_id, owner=user)


@pytest.mark.asyncio
async def test_one_traveller_cannot_annotate_another_travellers_turn(traced, clean_store):
    """The read routes above already hide this turn from traveller-b. The feedback
    endpoint still resolved it.

    ``turn_id`` is the only thing in a feedback body that names anything, and the
    lookup behind it used to ignore who the turn belonged to. So a guessed id came back
    with traveller-a's trace and span, and traveller-b's rating was then written onto
    them: invisible and writable at the same time, which is the worst combination of
    the two.

    What a foreign turn gets now is exactly what an aged-out turn gets — no ids,
    ``correlated: false``, the rating recorded against the caller's own id. The same
    answer on purpose: a distinct refusal would confirm that the guessed id exists,
    which is the one bit an enumerating caller is looking for.
    """
    trace_id, span_id = _served_turn("t-owned", "traveller-a", "sess-annot")
    assert trace_id and span_id, "no trace to own; the rest of this test would be vacuous"

    assert telemetry.turn_trace_ids("t-owned", owner="traveller-b") == ("", "")
    assert telemetry.turn_trace_ids("t-owned", owner="") == ("", ""), (
        "an unbound caller must not be a wildcard"
    )

    async def rate(user: str, turn: str) -> dict:
        store.set_current_user(user)
        telemetry.bind_session("sess-annot", user, turn)
        return await feedback.record(
            metric_name="task_completion", score=1.0, turn_id=turn,
            session_id="sess-annot", source="end_user",
        )

    mine = await rate("traveller-a", "t-owned")
    assert mine["correlated"] is True
    assert mine["trace_id"] == trace_id

    theirs = await rate("traveller-b", "t-owned")
    assert theirs["correlated"] is False
    assert theirs["trace_id"] == "", "a guessed turn id handed back somebody else's trace"
    assert theirs["turn_id"] == "", (
        "scoping the trace lookup kept the annotation off this turn's span, but the "
        "turn id itself travelled on regardless — onto annotated_turn_id, into turnId "
        "on the stored document, and from there into every report that joins on it"
    )

    aged_out = await rate("traveller-b", "t-never-served")
    assert (theirs["correlated"], theirs["trace_id"], theirs["turn_id"]) == (
        aged_out["correlated"], aged_out["trace_id"], aged_out["turn_id"]
    ), "a foreign turn must be indistinguishable from one this process never saw"

    # And the write itself: exactly one annotation sits on traveller-a's span, theirs.
    onto_the_span = [
        row for row in feedback.annotations(telemetry.event_log().read())
        if row.get("annotated_span_id") == span_id
    ]
    assert len(onto_the_span) == 1, "somebody else's rating landed on this turn's span"
    assert onto_the_span[0].get("user_id") == "traveller-a"


def test_an_unbound_read_returns_nothing_rather_than_everything(demo_client):
    """A caller who supplies no header at all becomes the configured demo traveller —
    not a wildcard. The distinction is the whole difference between a fallback and a
    hole."""
    _turn(demo_client, "traveller-a", "sess-unbound")
    anonymous = demo_client.get("/api/session/sess-unbound").json()
    assert anonymous["activity"] == []
    assert anonymous["itinerary"] is None


# --------------------------------------------------------------------------------
# The reads themselves
# --------------------------------------------------------------------------------

def test_api_telemetry_reads_are_owner_scoped():
    """Enumerated from the source, for the same reason the route test is.

    ``turn_events`` and ``session_events`` take ``owner`` as an optional keyword,
    because the in-process callers already run inside the turn they are asking about.
    That default is right for them and wrong for anything reachable from a request, and
    nothing in the type system says which is which — so this does.

    The session history now reaches the API through ``activity.session_events``, so the
    scan covers that module's reads as well as the telemetry ones; five reads in all.
    """
    source = (Path(api.__file__)).read_text(encoding="utf-8")
    calls = re.findall(r"\b(telemetry|activity)\.(turn_events|session_events)\(([^)]*)\)", source)
    assert len(calls) >= 5, "the scan found almost nothing; it is probably broken"
    for module, name, arguments in calls:
        assert "owner=" in arguments, (
            f"{module}.{name}({arguments}) in api.py is not scoped to the caller"
        )


def test_kpi_report_carries_no_identifiers(demo_client):
    """Why ``/api/kpi`` is allowed to stay aggregate.

    It is safe because of what the report contains, not because of who asks for it —
    so this checks the contents. A funnel over one traveller is not a funnel, which is
    why the alternative was not simply to scope it like everything else.
    """
    _turn(demo_client, "traveller-zzz", "sess-zzz")
    published = json.dumps(demo_client.get(
        "/api/kpi", headers={CLIENT_USER_HEADER: "traveller-zzz"},
    ).json())

    for identifier in ("traveller-zzz", "sess-zzz"):
        assert identifier not in published

    # And the underlying fold is where that property lives, not the endpoint.
    assert "traveller-zzz" not in json.dumps(kpi.report())
