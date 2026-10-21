"""The hosted container's refusal to start badly.

These are the cheapest tests in the suite and they guard the most expensive failure:
a deployment that goes green while serving something other than the agent. There is
no test here that the Responses protocol works — that needs the platform, and
``FINAL_VALIDATION_REPORT.md`` records it as validated by deployment rather than by
pytest. What is testable here is every decision made *before* the server starts.
"""

from __future__ import annotations

import pytest

from shopping_concierge import host, telemetry


async def test_refuses_to_serve_the_offline_planner(monkeypatch):
    """The headline failure mode: a hosted agent answering without a model.

    It would register a version, pass its health probe and return plausible text,
    while every evaluation measured against it measured a rule-based planner.
    """
    monkeypatch.setenv("AC_OFFLINE", "1")

    with pytest.raises(SystemExit) as exit_info:
        await host.serve()

    message = str(exit_info.value)
    assert "AC_OFFLINE" in message
    assert "development and testing mode" in message


async def test_refuses_to_start_with_missing_configuration(monkeypatch):
    """No fallback here, unlike the API. The message must name what to set."""
    monkeypatch.setenv("AC_OFFLINE", "0")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "")
    monkeypatch.setenv("PROJECT_ENDPOINT", "")
    monkeypatch.setenv("AZURE_AI_PROJECT_ENDPOINT", "")

    from shopping_concierge import config

    config.reset_settings()

    with pytest.raises(SystemExit) as exit_info:
        await host.serve()

    message = str(exit_info.value)
    assert "Refusing to start" in message
    assert ".env.example" in message


def test_the_reserved_variable_check_does_not_fail_the_container(monkeypatch, caplog):
    """Finding it set is normal — the platform injects it. Saying nothing is not.

    The deploy-time 400 names the variable but not the file, so the one sentence that
    saves the next half hour is "it must not appear in azure.yaml".
    """
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=xxx")

    with caplog.at_level("INFO"):
        host._assert_not_reserved()

    assert "azure.yaml" in caplog.text
    # And the value itself never reaches the log.
    assert "InstrumentationKey=xxx" not in caplog.text


def test_protocol_version_is_pinned():
    """1.0.0 and 2.0.0 are incompatible and the mismatch deploys cleanly.

    Asserted as a literal so that changing it is a deliberate edit to a test, not a
    one-character change nobody reviews.
    """
    assert host.PROTOCOL_VERSION == "2.0.0"


def test_flush_is_safe_without_an_exporter():
    """SIGTERM arrives whether or not tracing was ever configured."""
    assert telemetry.flush(timeout_ms=100) in (True, False)
