"""Throwaway: drive sessions of varying depth, then render the KPI report.

Exists to prove the funnel actually has drop-off in it. A single happy-path session
makes every stage 100% and every denominator 1, which validates nothing — the bugs in
a funnel live in the sessions that stop halfway.

Deleted once ``tests/test_kpi.py`` covers the same ground with assertions.
"""

from __future__ import annotations

import asyncio
import os

os.environ.setdefault("AC_FORCE_MEMORY_STORE", "1")
os.environ.setdefault("AC_OFFLINE", "1")

from shopping_concierge import kpi, offercache, planner, store  # noqa: E402

#: (session suffix, messages). Depth varies on purpose:
#: two sessions never get past a question, two browse and stop, two build a cart and
#: abandon it, two order.
SESSIONS: list[tuple[str, list[str]]] = [
    ("ask-1", ["hi", "what do you sell?"]),
    ("ask-2", ["do you know anything about me?"]),
    ("browse-1", ["I need headphones for long flights, budget $300", "compare the top three"]),
    ("browse-2", ["show me laptops under $1200"]),
    ("abandon-1", ["find running shoes under $150", "add it", "what's in my cart?"]),
    ("abandon-2", ["I want a coffee machine under $400", "add it", "check out"]),
    ("order-1", ["find a monitor under $500", "add it", "check out", "yes, go ahead"]),
    ("order-2", [
        "I need headphones for long flights, budget $300",
        "add it",
        "try WELCOME10",
        "check out",
        "yes please",
    ]),
]


async def main() -> None:
    planner.reset_concierge()
    c = await planner.concierge()

    for suffix, messages in SESSIONS:
        # A fresh shopper per session, and a cleared offer cache: these are meant to be
        # eight independent conversations, and a shared cart across them would make the
        # funnel read as one enormous session that ordered four times.
        offercache.reset()
        user = f"kpi-{suffix}"
        store.set_current_user(user)
        # ``user_id`` is not optional here in practice: conversation threads are filed
        # under (shopper, session) now, so a reset without it targets the demo shopper's
        # thread and silently leaves this one in place.
        await c.reset_session(f"kpi-{suffix}", user_id=user)
        for message in messages:
            result = await c.turn(message, session_id=f"kpi-{suffix}", user_id=user)
            if result.error:
                print(f"  !! {suffix}: {message!r} -> {result.error}")
        print(f"{suffix:<12} {len(messages)} turn(s)")

    print()
    data = kpi.report()
    print(kpi.render_markdown(data))


if __name__ == "__main__":
    asyncio.run(main())
