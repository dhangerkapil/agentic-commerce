"""Prompt variants, loaded from Markdown rather than embedded in Python.

Two reasons this is a directory of files and not a string constant:

* **The optimization loop needs to swap them.** ``AC_PROMPT_VARIANT`` selects one;
  the A/B harness runs the same evaluation dataset against ``baseline`` and
  ``optimized`` and reports the delta. That only works if the variants are data.
* **Prompts want review.** A change to instructions is a behavioural change with the
  blast radius of a code change, and a Markdown diff is legible to the people best
  placed to catch a regression in it — who are not always the people who read Python.

``baseline.md`` is a genuine first attempt, not a strawman. It is what a competent
engineer writes before any evaluation has been run: correct, friendly, and missing
every constraint that turned out to matter. The measured gap between it and
``optimized.md`` is the subject of ``docs/05-optimization.md``.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: Appended to whichever variant is loaded. Today's date is genuinely unavailable to
#: the model otherwise, and every date the traveller gives is relative to it —
#: "next April" is unresolvable without it, and a model that guesses will pick the
#: year its training ended.
_RUNTIME_CONTEXT = """

---

Today's date is {today}. Resolve relative dates such as "next spring" or "in three
weeks" against it, and state the resolved date back to the traveller so they can
correct you.

All inventory, pricing and bookings in this system are simulated. No supplier is
contacted. {payment}.{payment_note}
"""

#: Added when the payment rail really authorizes in a sandbox: there, "no payment is
#: taken" is not true, and the traveller approving needs to hear what happens instead.
_PAID_RAIL_NOTE = " Say this when asking for approval; never say that no payment is taken."


def variants() -> list[str]:
    return sorted(p.stem for p in HERE.glob("*.md"))


@lru_cache(maxsize=8)
def _read(name: str) -> str:
    path = HERE / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(
            f"No prompt variant {name!r}. Available: {', '.join(variants())}"
        )
    return path.read_text(encoding="utf-8").strip()


def load(variant: str | None = None, *, today: date | None = None) -> str:
    """The system instructions for a variant, with runtime context appended."""
    from ..config import settings
    from ..payments import NO_PAYMENT, payment_disclosure

    name = variant or settings().prompt_variant
    disclosure = payment_disclosure()
    return _read(name) + _RUNTIME_CONTEXT.format(
        today=(today or date.today()).isoformat(),
        payment=disclosure[:1].upper() + disclosure[1:],
        payment_note="" if disclosure == NO_PAYMENT else _PAID_RAIL_NOTE,
    )
