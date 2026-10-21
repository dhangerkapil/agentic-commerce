"""
Capture the documentation screenshots of both concierge UIs.

    python scripts/shoot_ui.py                 # both, against the local dev servers
    python scripts/shoot_ui.py --only travel
    python scripts/shoot_ui.py --travel-url http://127.0.0.1:8099

Every image under `docs/img/ui-*.png` is produced by this script, and none is produced by
hand. That matters more than it sounds: a screenshot is the one artefact in a repository
that keeps looking authoritative long after it stopped being true, and the only defence
is being able to regenerate the whole set in one command whenever the UI changes.

The shots drive the real application against a real running API — a turn is planned,
tools run, a person's rating is recorded and annotated onto that turn's trace. Nothing is
mocked and no state is injected, so what the images show is what the system does.

The concierges are pointed at their offline planners here, so the conversations are
deterministic and two runs produce comparable images. All inventory, pricing and
transactions in the shots are simulated, which the UI says on screen in every one of them.
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cdp import Browser, find_browser  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "docs", "img")

# Wide enough to clear the widest breakpoint at which either app drops its activity
# column — 1420px for Travel's three columns, 1740px for Shopping's four — so every shot
# shows the agent's work alongside its output rather than the output on its own. A
# narrower capture silently hides the panel these images exist to show.
#
# 16:9, because these land in a deck and a slide will not letterbox them.
WIDTH, HEIGHT, SCALE = 1840, 1035, 2

# --- page helpers, injected once per shot ------------------------------------------
#
# Written as expressions returning promises because that is what `Runtime.evaluate` with
# `awaitPromise` understands. Keep them dependency-free: this runs inside the app's page,
# not beside it.

PRELUDE = """
window.__ac = window.__ac || {
  waitFor(test, ms = 45000) {
    return new Promise((resolve, reject) => {
      const t0 = Date.now();
      const tick = () => {
        let value = false;
        try { value = test(); } catch (_) { value = false; }
        if (value) return resolve(value);
        if (Date.now() - t0 > ms) return reject(new Error('timed out: ' + test));
        setTimeout(tick, 100);
      };
      tick();
    });
  },
  text(selector, needle) {
    return Array.from(document.querySelectorAll(selector))
      .find((el) => el.textContent.trim().includes(needle));
  },
  // Re-queried on every call rather than held in a variable: React replaces these nodes
  // as the turn settles, and a reference captured before a click is a reference to a
  // node that is no longer in the document by the time the next line runs.
  last(selector) {
    const all = document.querySelectorAll(selector);
    return all[all.length - 1];
  },
  type(value) {
    const box = document.querySelector('textarea');
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(box, value);
    box.dispatchEvent(new Event('input', { bubbles: true }));
  },
  settle(ms = 400) { return new Promise((r) => setTimeout(r, ms)); },
};
true
"""


def ask(prompt: str) -> str:
    """
    Send one message and wait for that turn — not merely *a* turn — to finish.

    The completion signal is a new feedback bar plus a re-enabled composer. Waiting on
    the mere presence of `.feedback` would return immediately from the second message
    onwards, which is how a multi-turn script ends up photographing the previous turn.

    A turn that fails renders no feedback bar, so this times out rather than continuing
    against a conversation that did not go the way the shot list assumes.
    """
    return f"""
    (async () => {{
      const before = document.querySelectorAll('.feedback').length;
      window.__ac.type({prompt!r});
      await window.__ac.settle(150);
      window.__ac.text('button', 'Send').click();
      await window.__ac.waitFor(() =>
        document.querySelectorAll('.feedback').length > before &&
        !document.querySelector('textarea').disabled);
      await window.__ac.settle(700);
      return true;
    }})()
    """


# Rating the most recent turn, then escalating to the session-scoped metric. The
# escalation button's label differs per solution ("Rate the trip plan" / "Rate these
# picks"), so it is found by class rather than by text — the class is the contract, the
# wording is copy.
RATE = """
(async () => {
  const bar = () => window.__ac.last('.feedback');
  bar().querySelector('.feedback-btn[aria-label^="Yes"]').click();
  await window.__ac.waitFor(() => bar().querySelector('.chip'));
  await window.__ac.settle(300);
  if (bar().querySelector('.feedback-more')) {
    bar().querySelector('.feedback-more').click();
    await window.__ac.waitFor(() => bar().querySelector('.star'));
    const stars = bar().querySelectorAll('.star');
    stars[stars.length - 1].click();
    await window.__ac.waitFor(() => bar().querySelector('.feedback-note'));
  }
  await window.__ac.waitFor(() => document.querySelectorAll('.feed-row-feedback').length >= 1);
  // The annotation rows land at the end of a feed that has been scrolling all turn.
  const feed = document.querySelector('.feed');
  if (feed) {
    const box = feed.closest('.panel-body') || feed.parentElement;
    if (box) box.scrollTop = box.scrollHeight;
  }
  await window.__ac.settle(500);
  return document.querySelectorAll('.feed-row-feedback').length;
})()
"""

# Open the KPI drawer and bring the human-feedback block into view. That section is the
# point of the drawer for these docs: it is where the machine's account of itself is put
# next to what people actually said about it.
KPIS = """
(async () => {
  window.__ac.text('button', 'KPIs').click();
  await window.__ac.waitFor(() => document.querySelector('.kpi-card'));
  await window.__ac.settle(700);
  const head = Array.from(document.querySelectorAll('h3'))
    .find((h) => h.textContent.startsWith('Human feedback'));
  if (head) head.scrollIntoView({ block: 'start' });
  await window.__ac.settle(400);
  return Boolean(head);
})()
"""


class Shot:
    def __init__(self, name: str, script: str | None, caption: str) -> None:
        self.name = name
        self.script = script
        self.caption = caption


# Both shot lists run a transaction to completion rather than stopping at a good-looking
# recommendation. Two reasons. The confirmation gate is the most important thing either
# UI does and it only exists on screen for one turn, between the priced summary and the
# reply that accepts it. And the ROI panel aggregates completed transactions — shooting a
# session that never buys anything produces a KPI drawer of honest, useless zeroes.


def travel_shots() -> list[Shot]:
    return [
        Shot("01-start", None, "the opening state, with the sandbox notice and worked examples"),
        Shot(
            "02-itinerary",
            ask("Plan a week in Barcelona from Lisbon in April for two, budget $4,500"),
            "one planning turn: flights, hotels and activities costed into an itinerary",
        ),
        Shot(
            "03-booking-gate",
            ask("Book it"),
            "the trip priced in full and held, waiting for an explicit yes",
        ),
        Shot(
            "04-booked",
            ask("Go ahead"),
            "the confirmed sandbox booking and its reference",
        ),
        Shot("05-feedback", RATE, "a traveller's rating, annotated onto that turn's trace"),
        Shot("06-kpis", KPIS, "business KPIs beside the human feedback that corroborates them"),
    ]


def shopping_shots() -> list[Shot]:
    return [
        Shot("01-start", None, "the opening state, with the sandbox notice and worked examples"),
        Shot(
            "02-recommendation",
            ask("I need headphones for long flights, budget $300"),
            "one discovery turn: search, comparison and an explained recommendation",
        ),
        Shot(
            "03-cart",
            ask("Add the Meridian Pulse Plus to my cart"),
            "the basket priced line by line, not just quoted in the reply",
        ),
        Shot(
            "04-checkout-gate",
            ask("Check out"),
            "the order totalled and held, waiting for an explicit yes",
        ),
        Shot(
            "05-ordered",
            ask("Go ahead, place the order"),
            "the confirmed sandbox order and its reference",
        ),
        Shot("06-feedback", RATE, "a shopper's rating, annotated onto that turn's trace"),
        Shot("07-kpis", KPIS, "business KPIs beside the human feedback that corroborates them"),
    ]


SOLUTIONS = {
    "travel": ("http://127.0.0.1:8099", travel_shots),
    "shopping": ("http://127.0.0.1:8098", shopping_shots),
}


def png_size(path: str) -> tuple[int, int]:
    with open(path, "rb") as handle:
        head = handle.read(24)
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def shoot(solution: str, url: str, shots: list[Shot], browser_path: str) -> list[str]:
    written: list[str] = []
    with Browser(browser_path, width=WIDTH, height=HEIGHT, scale=SCALE) as browser:
        browser.goto(url, ready="document.querySelector('textarea')")
        browser.js(PRELUDE)

        for shot in shots:
            if shot.script:
                browser.js(shot.script, timeout=90)
            path = os.path.join(OUT, f"ui-{solution}-{shot.name}.png")
            size = browser.screenshot(path)
            width, height = png_size(path)
            print(f"  {os.path.basename(path):<36} {width}x{height}  {size / 1024:6.0f} KB  — {shot.caption}")
            written.append(path)
    return written


def sweep(solution: str, written: list[str]) -> None:
    """
    Drop images this solution's shot list no longer produces.

    Renaming or removing a shot otherwise strands the old file in `docs/img`, where it
    keeps being a perfectly valid-looking screenshot of a screen that no longer exists —
    and a reader has no way to tell an orphan from a current one. Scoped to this
    solution's own prefix, and never silent about what it removed.
    """
    kept = {os.path.abspath(p) for p in written}
    for name in sorted(os.listdir(OUT)):
        if not (name.startswith(f"ui-{solution}-") and name.endswith(".png")):
            continue
        path = os.path.join(OUT, name)
        if os.path.abspath(path) not in kept:
            os.remove(path)
            print(f"  removed {name} — no longer in the shot list")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=sorted(SOLUTIONS), help="capture one solution")
    parser.add_argument("--travel-url", default=SOLUTIONS["travel"][0])
    parser.add_argument("--shopping-url", default=SOLUTIONS["shopping"][0])
    args = parser.parse_args()

    urls = {"travel": args.travel_url, "shopping": args.shopping_url}
    wanted = [args.only] if args.only else sorted(SOLUTIONS)

    browser_path = find_browser()
    print(f"browser  {browser_path}")
    print(f"output   {OUT}")
    print(f"viewport {WIDTH}x{HEIGHT} at {SCALE}x\n")

    failures: list[str] = []
    for solution in wanted:
        _, builder = SOLUTIONS[solution]
        print(f"{solution} — {urls[solution]}")
        started = time.monotonic()
        try:
            written = shoot(solution, urls[solution], builder(), browser_path)
        except Exception as exc:  # noqa: BLE001 — the message is the deliverable here
            print(f"  FAILED: {type(exc).__name__}: {exc}")
            failures.append(solution)
        else:
            # Only after a clean run. A partial set is not grounds for deleting the
            # images that are still, for the moment, the best ones available.
            sweep(solution, written)
            print(f"  done in {time.monotonic() - started:.1f}s\n")

    if failures:
        print(f"\n{len(failures)} solution(s) failed: {', '.join(failures)}")
        print("Is the dev API running? See each solution's README for the start command.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
