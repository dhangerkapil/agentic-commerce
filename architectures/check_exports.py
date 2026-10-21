"""Fail if any rendered diagram is older than the `.drawio` it was rendered from.

## Why this file exists

`check_diagrams.py` reads the `.drawio` sources and answers "is every identifier drawn
here named by code, and is every denial still true". It never opens `img/`. That is the
right scope for it, and it leaves one gap wide open: a source can be corrected, the gate
can pass, and every consumer can still be showing the render taken *before* the
correction.

That gap is not hypothetical. The banner across the top of view 04 read "There is no
toolbox, no tool protocol and no plugin host" for a full working day after the toolboxes
were published and after the `.drawio` had been rewritten to say the opposite -- because
nothing re-ran the export. The stale PNG was then embedded into the slide deck, where it
sat directly under a caption that contradicted it. Only rendering the deck and looking at
it found that, which is exactly the kind of check that does not survive being manual.

So: one mtime comparison per view, per format. It is a crude test. The failure it catches
is also crude, and it is the one that actually happened.

## What a failure means

`PNG stale` does not mean the picture is wrong. It means nobody can tell whether it is,
because the file on disk was produced from a version of the source that no longer exists.
Re-export the listed views before publishing anything that embeds them:

    "C:\\Program Files (x86)\\draw.io\\draw.io.exe" -x -f png -s 2.6 -b 16 \\
        -o img/<name>.png drawio/<name>.drawio

Roughly three to four minutes per file per format, and draw.io will not run two exports
at once -- check that `tasklist` shows no `draw.io.exe` before starting.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "drawio"
OUT = HERE / "img"

#: Generator scratch files and style pools are prefixed with an underscore and are not
#: views. `_rebuild_solution_view.py` reads its styles from `_01-...styles.drawio`; an
#: earlier revision read them from its own output and destroyed its own input on the
#: second run, which is why the pool is a separate file and why it is excluded here.
def views() -> list[Path]:
    return sorted(p for p in SRC.glob("*.drawio") if not p.name.startswith("_"))


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "MISSING"


def main(argv: list[str]) -> int:
    only = argv[1] if len(argv) > 1 else ""
    rows, stale = [], []

    for src in views():
        if only and only not in src.stem:
            continue
        src_m = src.stat().st_mtime
        bad = []
        outs = {}
        for ext in ("png", "svg"):
            rendered = OUT / f"{src.stem}.{ext}"
            m = rendered.stat().st_mtime if rendered.exists() else 0.0
            outs[ext] = m
            # An export that started before the source was last written cannot contain
            # the edit, whether it finished before or after. Compare against the start,
            # not the finish -- but the start is not recorded, so compare against the
            # finish and accept that a render begun and completed inside the same minute
            # as an edit is reported clean. That window is smaller than a single export.
            if m < src_m:
                bad.append(ext.upper())
        rows.append((src.stem, src_m, outs, bad))
        if bad:
            stale.append((src.stem, bad))

    if not rows:
        print(f"no view matches {only!r}", file=sys.stderr)
        return 2

    width = max(len(r[0]) for r in rows)
    for name, src_m, outs, bad in rows:
        note = (" ".join(f"{e} stale" for e in bad)) if bad else "ok"
        print(
            f"{name:<{width}}  source {stamp(src_m)}"
            f"   png {stamp(outs['png'])}   svg {stamp(outs['svg'])}   {note}"
        )

    print()
    if stale:
        print(f"STALE: {len(stale)} view(s) render older than their source:")
        for name, bad in stale:
            print(f"  {name}  ({', '.join(bad)})")
        print("re-export these before embedding them in the deck, the blog or the films")
        return 1

    print(f"clean: all {len(rows)} views have renders at least as new as their source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
