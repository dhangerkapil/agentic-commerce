"""Replace names the diagrams use for things that exist under a different name.

`check_diagrams.py` reports 132 identifiers that name nothing in the implementation.
They fall into three classes (see the independent review, F11)
and only two of them can be fixed by substitution:

* **class 2, renamed but never propagated** -- the concept is real and the drawing is
  right about it; the name went stale. `booking_tokens` is `confirmations`.
* **class 3, telemetry keys designed and never emitted** -- the span or attribute exists
  but under the name `telemetry.py` actually sets. `ac.conversation_id` is
  `gen_ai.conversation.id`.

Class 1 -- the MCP toolbox, Foundry Skills, knowledge bases, AI Search retrieval, the
agent gateway, four sub-agents, the Agent Optimizer -- has no correct name, because the
object has no code. Those are structural edits and are not in this file.

Every right-hand side below was read out of the source, not guessed: tool names from
`tools.tool_list()`, containers from `store.CONTAINERS`, span and attribute names from
`telemetry.py`, guardrail names and actions from the `guardrail_event(...)` call sites.

    python _fix_stale_names.py            # dry run, prints what would change
    python _fix_stale_names.py --apply
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: stale -> real. Ordered longest-first at apply time so `request_booking_token` is not
#: half-rewritten by the `request_booking` rule.
RENAMES: dict[str, str] = {
    # --- class 2: containers -----------------------------------------------------
    # `store.CONTAINERS` has six: itineraries/carts, bookings/orders, profiles,
    # sessions, confirmations, annotations. There is no token container and no
    # transcript container; the consent record and the turn history live in
    # `confirmations` and `sessions`.
    "booking_tokens": "confirmations",
    "checkout_tokens": "confirmations",
    "transcripts": "sessions",
    # --- class 2: tools ----------------------------------------------------------
    # The gate does not mint a token through a separate tool. `request_booking` writes
    # the confirmation document and returns its reference; `confirm_booking` consumes it.
    "request_booking_token": "request_booking",
    "request_checkout_token": "request_checkout",
    "get_order_summary": "get_order",
    "get_itinerary": "get_trip_state",
    "update_itinerary": "add_to_itinerary",
    "update_cart_item": "update_cart_quantity",
    "set_trip_constraints": "remember_preference",
    "set_shopping_constraints": "remember_preference",
    "activity_search": "search_activities",
    # --- class 3: telemetry ------------------------------------------------------
    # `telemetry.py` follows the OpenTelemetry gen_ai semantic conventions for anything
    # the conventions name, and only prefixes `ac.` where they do not.
    "ac.conversation_id": "gen_ai.conversation.id",
    "ac.tool.surface": "ac.tool.status",
    "ac.gate.outcome": "ac.guardrail.action",
    # The gate's real vocabulary: a guardrail *name* plus an *action*. There is no
    # single `outcome` field, and the two refusal reasons are distinct events.
    "refused_expired": "confirmation_rejected",
    "refused_changed": "confirmation_double_spend",
    # --- class 2: files ----------------------------------------------------------
    # The hosted container's entry point is `host.py`. There is no `main.py`.
    "main.py": "host.py",
}

#: Names that belong to someone else's API and are correctly spelled. The checker cannot
#: tell these from fabrications, so they are declared rather than renamed.
EXTERNAL = {
    "max_completion_tokens",  # Azure OpenAI request parameter
    "max_tokens",
}


def apply(text: str) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    for stale in sorted(RENAMES, key=len, reverse=True):
        pattern = re.compile(rf"(?<![\w.-]){re.escape(stale)}(?![\w-])")
        text, n = pattern.subn(RENAMES[stale], text)
        if n:
            counts[stale] = n
    return text, counts


def main(argv: list[str]) -> int:
    write = "--apply" in argv
    total = 0
    for path in sorted(HERE.glob("*.drawio")):
        original = path.read_text(encoding="utf-8")
        fixed, counts = apply(original)
        if not counts:
            continue
        total += sum(counts.values())
        print(f"{path.name}")
        for stale, n in sorted(counts.items()):
            print(f"    {stale:26s} -> {RENAMES[stale]:26s} x{n}")
        if write:
            path.write_text(fixed, encoding="utf-8")
    print(f"\n{total} substitution(s) across the views"
          + ("" if write else "  (dry run -- pass --apply)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
