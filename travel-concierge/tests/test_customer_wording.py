"""A reply names the two totals; it never shows the traveller a field name.

The 2026-10-22 API run of the deployed build quoted ``booked_total_usd`` and
``estimated_total_usd`` to the traveller. The instructions now ask for the names, and the
reply is checked on its way out. The fields themselves, the arithmetic, and what Decision-1
and the tools read are unchanged: only the text the traveller reads is.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from travel_concierge import config, instructions, planner, pricing, telemetry

pytestmark = pytest.mark.usefixtures("clean_store")

#: Verbatim from the saved API run (session 8f34cd6dd098444e): the planning and booking replies.
SAVED = (
    "It comes in at `estimated_total_usd` $1640.84 including typical daily spend, or "
    "`booked_total_usd` $650.84 for the selected flight, hotel and two activities.",
    "The `booked_total_usd` is $650.84, and the confirmation ID is `cnf-GCFUZUjrcfzLloEvTEJkhg`.",
)


def test_the_saved_reply_reads_with_the_names_of_the_totals():
    assert pricing.customer_wording(SAVED[0]) == (
        "It comes in at estimated trip total $1640.84 including typical daily spend, or "
        "booking total $650.84 for the selected flight, hotel and two activities."
    )
    assert pricing.customer_wording(SAVED[1]) == (
        "The booking total is $650.84, and the confirmation ID is `cnf-GCFUZUjrcfzLloEvTEJkhg`."
    )
    assert pricing.customer_wording("booked_total_usd: 10") == "booking total: 10"
    # Only those two whole names; other identifiers and longer names are left as written.
    untouched = "`price_usd`, rebooked_total_usd_x and the booking total"
    assert pricing.customer_wording(untouched) == untouched


class _Agent:
    """A framework agent whose reply quotes the fields, as the deployed one did."""

    def __init__(self, reply: str) -> None:
        self.reply = reply

    def create_session(self, *, session_id: str | None = None) -> Any:
        return SimpleNamespace(session_id=session_id, service_session_id=None)

    def get_session(self, *, service_session_id: str, session_id: str | None = None) -> Any:
        return SimpleNamespace(session_id=session_id, service_session_id=service_session_id)

    async def run(self, messages: Any = None, *, session: Any = None, **_: Any) -> Any:
        session.service_session_id = "conv_wording"
        return SimpleNamespace(text=self.reply)


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("AC_OFFLINE", "0")
    config.reset_settings()
    yield
    config.reset_settings()


async def test_a_live_reply_reaches_the_traveller_with_names_not_fields(live):
    ctx = telemetry.bind_session("trip-wording", "traveller-a", "turn-1")
    reply = await planner.Concierge(agent=_Agent(" ".join(SAVED)))._live_turn("plan it", ctx)
    assert "booked_total_usd" not in reply and "estimated_total_usd" not in reply
    assert "estimated trip total $1640.84" in reply and "The booking total is $650.84" in reply


def test_the_instructions_name_the_totals_and_keep_the_fields_for_reading_results():
    money = " ".join(instructions.load("optimized").split("## Money", 1)[1].split("\n## ", 1)[0].split())
    assert "booking total" in money and "estimated trip total" in money
    assert "Never write a field name" in money
    # Tool results still use the fields, so the model is still told which is which.
    assert "`booked_total_usd`" in money and "`estimated_total_usd`" in money
