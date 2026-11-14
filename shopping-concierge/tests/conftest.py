"""Shared fixtures.

Two things every test in this suite needs and neither of which it should have to ask
for: the package on the path, and an environment that cannot reach Azure. The second
matters more than it sounds — a test that silently picks up a developer's live ``.env``
will pass on that laptop and fail in CI, or worse, write to a real Cosmos container
while claiming to be a unit test.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Every test runs offline, in-memory, with its own telemetry directory.

    Autouse, because opting in is the wrong default: a new test that forgets the
    fixture is exactly the test that will reach the network.
    """
    monkeypatch.setenv("AC_OFFLINE", "1")
    monkeypatch.setenv("AC_FORCE_MEMORY_STORE", "1")
    monkeypatch.setenv("AC_TELEMETRY_DIR", str(tmp_path / "telemetry"))
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    monkeypatch.setenv("COSMOS_ENDPOINT", "")
    monkeypatch.setenv("SEARCH_ENDPOINT", "")
    monkeypatch.setenv("AC_ENV", "test")
    monkeypatch.setenv("AC_BUILD", "pytest")
    # ``identity.startup_problem`` refuses to start an app in ``demo`` auth mode unless
    # the environment is ``local`` or this flag is set, and it is deliberately fatal
    # rather than a warning. ``AC_ENV=test`` is not ``local``, so the suite has to opt in
    # explicitly — which is the right shape: the default for an unrecognised environment
    # stays "refuse", and the one place that wants anonymous callers says so out loud.
    # Tests that exercise the verified modes override ``AC_AUTH_MODE`` themselves.
    monkeypatch.setenv("AC_AUTH_ALLOW_DEMO", "1")

    from shopping_concierge import config, eventstore, payments, planner, telemetry
    from shopping_concierge.payments import jwks as payment_jwks, principal as payment_principal

    # The payment rail's process singletons — the provider and its settings, the bound
    # caller, Visa's cached key — reset like the rest: a provider one test chose must not
    # pay for the next one.
    monkeypatch.setenv("AC_PAYMENT_PROVIDER", "simulated")
    payments.reset_provider()
    payment_principal.reset()
    payment_jwks.reset_cache()

    config.reset_settings()
    # The concierge is a process-wide singleton holding per-session agent threads.
    # Left in place between tests it carries one test's conversation history into the
    # next, which turns "add that one" in an isolated test into a reference to
    # something an earlier test found.
    planner.reset_concierge()
    telemetry._event_log = None
    telemetry._recent.clear()
    eventstore.reset()
    telemetry._sinks.clear()
    telemetry.set_execution_mode("unknown")
    yield
    payments.reset_provider()
    payment_principal.reset()
    payment_jwks.reset_cache()
    config.reset_settings()
    planner.reset_concierge()
    telemetry._event_log = None
    telemetry._recent.clear()
    eventstore.reset()
    telemetry._sinks.clear()


@pytest.fixture
def clean_store():
    """A fresh in-memory store, offer cache and conversation pointer set per test."""
    from shopping_concierge import conversation, offercache, store

    store.reset_backend()
    offercache.reset()
    # Both caches are write-through views of the store that was just emptied. Left
    # populated they would answer from memory for documents that no longer exist, which
    # reads as a passing test for a resume path that is in fact resolving stale state.
    conversation.reset()
    yield
    store.reset_backend()
    offercache.reset()
    conversation.reset()


def pytest_configure(config):
    # Windows consoles default to cp1252 and the concierge's replies contain en
    # dashes, arrows and currency symbols. A UnicodeEncodeError inside pytest's
    # reporting turns a passing test into a confusing crash.
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
