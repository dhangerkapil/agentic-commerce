"""The two ``main()`` functions, which nothing else in the suite ever calls.

Every other test imports a module and exercises a function inside it. ``main()`` is the
only code path that is never reached that way and the only one that always runs in
production — so it is, structurally, the least-tested and most load-bearing function in
the package.

That is not theoretical. A one-line addition to ``api.main`` referenced ``sys`` without
importing it. The whole suite passed; the server died on the first line of startup with
``NameError``; and the health check still answered, because a stale process from an
earlier run was holding the port. Three independent things had to be true for that to
look like success, and they were.

These tests do almost nothing except *call the function* with the blocking call
replaced. The assertions on the arguments are secondary — the value is that a typo in
an entry point now fails the suite instead of a deployment.
"""

from __future__ import annotations

import logging

import pytest

from shopping_concierge import api, host, telemetry


class _Recorder:
    """Stands in for the call that would never return."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args, **kwargs):
        # ``asyncio.run`` is handed a coroutine. Dropping it unawaited raises a
        # RuntimeWarning that ``filterwarnings = error`` would turn into a failure of
        # a test that is otherwise passing — a confusing way to learn nothing.
        for arg in args:
            if hasattr(arg, "close") and hasattr(arg, "send"):
                arg.close()
        self.calls.append((args, kwargs))


# --------------------------------------------------------------------------------
# api.main
# --------------------------------------------------------------------------------

def test_api_main_runs(monkeypatch):
    """The regression for the unimported name. Calling it is the whole test."""
    run = _Recorder()
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setenv("AC_API_HOST", "127.0.0.1")
    monkeypatch.setenv("AC_API_PORT", "8123")

    api.main()

    assert len(run.calls) == 1
    args, kwargs = run.calls[0]
    # The import string, not the app object: uvicorn needs the former to reload and to
    # spawn workers, and passing a constructed app silently disables both.
    assert args[0] == "shopping_concierge.api:app"
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8123


def test_api_main_defaults_to_a_port_that_is_a_number(monkeypatch):
    """``AC_API_PORT`` arrives as a string from the environment and uvicorn wants an
    int. The default path is the one no deployment sets, so it is the one nobody
    notices is broken."""
    run = _Recorder()
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.delenv("AC_API_HOST", raising=False)
    monkeypatch.delenv("AC_API_PORT", raising=False)

    api.main()

    _, kwargs = run.calls[0]
    assert isinstance(kwargs["port"], int)
    # Binds on all interfaces: in a container, localhost is unreachable from outside.
    assert kwargs["host"] == "0.0.0.0"


# --------------------------------------------------------------------------------
# host.main
# --------------------------------------------------------------------------------

def test_host_main_runs(monkeypatch):
    run = _Recorder()
    monkeypatch.setattr("asyncio.run", run)

    host.main()

    assert len(run.calls) == 1


# --------------------------------------------------------------------------------
# Shared logging setup
# --------------------------------------------------------------------------------

@pytest.fixture
def restore_noisy_levels():
    """``configure_logging`` mutates process-global logger state."""
    before = {n: logging.getLogger(n).level for n in telemetry._NOISY_LOGGERS}
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


def test_logging_setup_damps_the_loggers_that_would_bury_the_signal(
    monkeypatch, restore_noisy_levels
):
    """Raising the root logger to INFO also switches on the Azure SDK's per-request
    HTTP dump — every header of every telemetry upload, which this process generates
    itself. Several screens a minute, burying the ``logger.exception`` the level was
    raised to reveal."""
    monkeypatch.setenv("AC_LOG_LEVEL", "info")

    assert telemetry.configure_logging() == "INFO"

    for name in telemetry._NOISY_LOGGERS:
        assert logging.getLogger(name).level == logging.WARNING, name


def test_logging_level_comes_from_the_environment(monkeypatch, restore_noisy_levels):
    monkeypatch.setenv("AC_LOG_LEVEL", "debug")
    assert telemetry.configure_logging() == "DEBUG"

    monkeypatch.delenv("AC_LOG_LEVEL")
    assert telemetry.configure_logging() == "INFO"

    # An explicit argument outranks the environment, for callers that know better.
    assert telemetry.configure_logging("warning") == "WARNING"


@pytest.fixture
def restore_every_logger_level():
    """Wider than ``restore_noisy_levels``, for the tests that discover names.

    The fixture above restores exactly the names in ``_NOISY_LOGGERS``, which is the
    right scope for a test that only touches those — and the wrong scope for one whose
    whole purpose is to find loggers that list does not contain. The control below also
    moves the root level, and a leaked root level does not fail the test that leaked it;
    it fails a later one, somewhere else, for no visible reason.
    """
    root = logging.getLogger()
    before = {n: lg.level for n, lg in logging.Logger.manager.loggerDict.items()
              if isinstance(lg, logging.Logger)}
    root_before = root.level
    yield
    root.setLevel(root_before)
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)
    # Loggers created during the test have no recorded level; NOTSET is what they were
    # before they existed, which is what inheriting means.
    for name, lg in logging.Logger.manager.loggerDict.items():
        if isinstance(lg, logging.Logger) and name not in before:
            lg.setLevel(logging.NOTSET)


def _http_loggers_the_sdks_actually_register() -> set[str]:
    """Logger names the real client libraries create, found rather than listed.

    Constructing a ``CosmosClient`` is what registers its policy logger; importing the
    package is not enough, which is part of why the gap below went unnoticed. The
    credential is a dummy and no request is made — construction is lazy.
    """
    from azure.cosmos.aio import CosmosClient

    CosmosClient("https://example.documents.azure.com:443/", credential="0" * 64)
    import httpx  # noqa: F401 — imported for the side effect of registering its logger

    try:
        import httpx2  # noqa: F401 — a second vendored copy, under its own logger
    except ImportError:  # pragma: no cover — absent in a minimal install
        pass

    return {
        name for name in logging.Logger.manager.loggerDict
        if name.endswith("http_logging_policy") or name.split(".")[0] in {"httpx", "httpx2"}
    }


def test_every_http_logger_the_sdks_register_is_damped(monkeypatch, restore_every_logger_level):
    """The damping list, checked against the SDKs instead of against itself.

    The test above asserts that every name in ``_NOISY_LOGGERS`` ends at WARNING. That is
    true by construction and stays true no matter what the list omits — and it did omit
    something. The Cosmos SDK does not use ``azure.core``'s HTTP logging policy; it ships
    its own ``azure.cosmos._cosmos_http_logging_policy``, a sibling name nobody had
    thought of, so the hosted container printed every Cosmos request and response header
    at INFO. Among them ``x-ms-documentdb-partitionkey``, which in this schema is the
    shopper id: a user identifier in platform logs, from an ordinary read.

    This one enumerates what the installed libraries register and requires all of it to be
    quiet, so the next SDK that arrives with its own policy logger fails here rather than
    in a log nobody reads.
    """
    monkeypatch.setenv("AC_LOG_LEVEL", "info")
    # Raise the root level by hand, because ``configure_logging`` cannot do it here.
    # It uses ``logging.basicConfig``, which returns silently without changing anything
    # once the root logger has handlers — and under pytest it always has. In production
    # it runs first thing in a fresh process, so the INFO takes; in this process it does
    # not, and a version of this test that left the root at its default WARNING would
    # find every logger inheriting WARNING and report all clear no matter what the
    # damping list said. That is the precondition for the leak, so it has to be real.
    logging.getLogger().setLevel(logging.INFO)
    telemetry.configure_logging()
    # Discovery *after* configuration, which is also the production order: the client is
    # constructed per request, long after startup. It makes the check stricter, since
    # the loggers it finds mostly did not exist when the damping was applied and are
    # quiet only because a namespace above them is.
    discovered = _http_loggers_the_sdks_actually_register()

    assert any(name.startswith("azure.cosmos") for name in discovered), (
        "the walk found no Cosmos policy logger, so it is not measuring the thing that "
        f"leaked; it found {sorted(discovered)}"
    )
    loud = sorted(
        name for name in discovered
        if logging.getLogger(name).getEffectiveLevel() < logging.WARNING
    )
    assert not loud, (
        f"{loud} still log at INFO, which is one record per HTTP call with every header "
        "in it. Add the namespace to _NOISY_LOGGERS."
    )


def test_the_sdk_logger_walk_can_actually_fail(restore_every_logger_level):
    """The control. Damp only what the old list named and the walk must object.

    Without this, the test above passes whether it is reading the process or a hard-coded
    set, and the assertion it makes — that nothing is loud — is also what an empty walk
    reports. This reproduces the exact previous configuration and requires the Cosmos
    logger to be the thing it catches.
    """
    discovered = _http_loggers_the_sdks_actually_register()
    # Clear every level first, then apply only the names the list carried before the
    # fix. Clearing the discovered loggers alone is not enough and the first draft of
    # this test proved it: ``azure.cosmos._cosmos_http_logging_policy`` at NOTSET
    # inherits from ``azure.cosmos``, which the fix damps, so the control reported the
    # leak already contained and failed — correct about the code, wrong about the
    # question. The pre-fix world is one where no ancestor of it was ever named.
    #
    # ``setLevel`` rather than ``basicConfig``: the latter does nothing at all once the
    # root logger has handlers, which under pytest it does, so the control would set up
    # none of the condition it is here to reproduce.
    for _name, _logger in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(_logger, logging.Logger):
            _logger.setLevel(logging.NOTSET)
    logging.getLogger().setLevel(logging.INFO)
    for name in ("azure.core.pipeline.policies.http_logging_policy", "httpx"):
        logging.getLogger(name).setLevel(logging.WARNING)

    loud = {
        name for name in discovered
        if logging.getLogger(name).getEffectiveLevel() < logging.WARNING
    }
    assert any(name.startswith("azure.cosmos") for name in loud), (
        f"the pre-fix configuration should leave the Cosmos policy logger loud; loud={sorted(loud)}"
    )


def test_this_packages_own_loggers_are_not_damped(monkeypatch, restore_noisy_levels):
    """The point of the exercise. Whatever else is quietened, the planner's
    ``logger.exception("turn failed")`` has to reach the log."""
    monkeypatch.setenv("AC_LOG_LEVEL", "info")
    telemetry.configure_logging()

    planner_logger = logging.getLogger("shopping_concierge.planner")

    assert not any(
        planner_logger.name.startswith(n) for n in telemetry._NOISY_LOGGERS
    )
    assert planner_logger.isEnabledFor(logging.ERROR)
