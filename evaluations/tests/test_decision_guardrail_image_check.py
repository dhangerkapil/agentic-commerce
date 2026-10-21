"""Exercise the production-image guardrail checker without claiming image validation."""

import pytest

from ..check_decision_guardrails import check_guardrails
from .test_decision1 import app as app


@pytest.mark.parametrize("kind", ["api", "agent"])
async def test_image_guardrail_checker_locally(app, kind):
    result = await check_guardrails(app.prefix, kind, require_image=False)
    assert result["status"] == "passed"
    assert result["count"] == 24
    assert result["live_model_requests"] == 0
    assert result["image_source_verified"] is False
