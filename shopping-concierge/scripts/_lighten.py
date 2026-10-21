"""One-shot palette lift for both concierge stylesheets. Temporary; delete after use.

Surfaces, hairlines, wells and shadows only. Ink, the accent band and the four status
hues are left alone: the point is to raise the floor the UI sits on, not to restate what
anything means. ``--accent-ink`` and the dark-on-bright button texts stay dark for the
same reason.

Single-pass: every literal is matched once by one alternation and rewritten from the
map, so a value that lifts *onto* another value already in the file cannot then be
lifted a second time. Sequential ``str.replace`` calls get that wrong, and the failure
is silent — two surfaces that were a step apart quietly collapse into one.

Usage:  python scripts/_lighten.py shopping | travel
"""
from __future__ import annotations

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent.parent

# Shopping, second step. Violet.
SHOPPING = {
    "#1b1733": "#272146",   # --bg
    "#262046": "#332c5c",   # --bg-raised
    "#141029": "#1e1a40",   # --bg-sunken
    "#2a2352": "#363073",   # --panel
    "#322a63": "#403a82",   # --panel-2
    "#473c78": "#574a8c",   # --line
    "#382f66": "#453c7d",   # --line-soft
    "#a79fd4": "#b3abdc",   # --ink-3
    "#272156": "#332c68",   # money cells
    "#1e1940": "#2a2358",   # budget track
    "#362d6a": "#443a7e",   # fact pills
    "#403673": "#4e4388",   # rank badge
    "#4a3f7d": "#5a4e92",   # scrollbar thumb
    "#5f5199": "#7263ad",   # scrollbar thumb hover
    "#6f64a6": "#8478b8",   # idle dot
    "#8d81bf": "#9d92cc",   # placeholder ink
    "#4a3c7a": "#5a4b8e",   # offline chip border
    "#3e2c80": "#4c3796",   # ambient wash, left
    "#652c74": "#7a3789",   # ambient wash, right
    "#6d4bc4": "#7c5bd2",   # shopper bubble, from
    "#9048b4": "#9e56c2",   # shopper bubble, to
    "#8f6ada": "#9d7ce4",   # shopper bubble border
    "#7357c4": "#8368d2",   # winner rule
    "rgba(20, 16, 41, 0.35)": "rgba(30, 26, 64, 0.35)",
    "rgba(20, 16, 41, 0.36)": "rgba(30, 26, 64, 0.36)",
    "rgba(20, 16, 41, 0.4)": "rgba(30, 26, 64, 0.4)",
    "rgba(20, 16, 41, 0.48)": "rgba(30, 26, 64, 0.48)",
    "rgba(20, 16, 41, 0.5)": "rgba(30, 26, 64, 0.5)",
    "rgba(20, 16, 41, 0.62)": "rgba(30, 26, 64, 0.62)",
    "rgba(42, 35, 82, 0.72)": "rgba(54, 48, 115, 0.72)",
    "rgba(50, 42, 99, 0.94)": "rgba(64, 58, 130, 0.94)",
    "rgba(38, 32, 70, 0.94)": "rgba(51, 44, 92, 0.94)",
    "rgba(45, 38, 88, 0.9)": "rgba(58, 50, 110, 0.9)",
    # Hairlines gain alpha as well as lightness: the same alpha over a lighter
    # surface is a fainter line, and these are what keep panels reading as panels.
    "rgba(56, 47, 102, 0.72)": "rgba(69, 60, 125, 0.8)",
    "rgba(56, 47, 102, 0.78)": "rgba(69, 60, 125, 0.86)",
    "rgba(10, 7, 24, 0.58)": "rgba(16, 12, 36, 0.55)",
    "rgba(0, 0, 0, 0.34)": "rgba(0, 0, 0, 0.26)",
    "rgba(0, 0, 0, 0.24)": "rgba(0, 0, 0, 0.18)",
    "rgba(0, 0, 0, 0.38)": "rgba(0, 0, 0, 0.3)",
}

# Travel, one step, landing at the same brightness. Blue-violet.
TRAVEL = {
    "#0b1020": "#1c2545",   # --bg
    "#111834": "#28325a",   # --bg-raised
    "#080c1a": "#151c38",   # --bg-sunken
    "#141c38": "#2b3663",   # --panel
    "#192246": "#333f78",   # --panel-2
    "#24305a": "#45538c",   # --line
    "#1b2444": "#36427a",   # --line-soft
    "#8592bd": "#a3aed6",   # --ink-3
    "#0c122b": "#1e2649",
    "#121a36": "#2a3460",
    "#1a2244": "#333e72",
    "#1b2a5c": "#34457f",
    "#232d54": "#3d4a82",
    "#27325c": "#414f8b",
    "#2a1b55": "#43357a",
    "#35457c": "#4d5d9c",
    "#3c4a80": "#55669f",
    "#46528a": "#5f6ea8",
    "#6b77a8": "#8894c0",
    "#2b57a8": "#3f6fc4",
    "#33409c": "#4a58b8",
    "#3e62bd": "#5478d2",
    "rgba(8, 12, 26, 0.3)": "rgba(21, 28, 56, 0.36)",
    "rgba(8, 12, 26, 0.35)": "rgba(21, 28, 56, 0.4)",
    "rgba(8, 12, 26, 0.7)": "rgba(21, 28, 56, 0.62)",
    "rgba(10, 15, 32, 0.5)": "rgba(24, 31, 60, 0.5)",
    "rgba(17, 24, 52, 0.94)": "rgba(40, 50, 90, 0.94)",
    "rgba(20, 28, 56, 0.72)": "rgba(43, 54, 99, 0.72)",
    "rgba(20, 28, 56, 0.9)": "rgba(43, 54, 99, 0.9)",
    "rgba(25, 34, 68, 0.94)": "rgba(51, 63, 120, 0.94)",
    "rgba(27, 36, 68, 0.55)": "rgba(54, 66, 122, 0.72)",
    "rgba(27, 36, 68, 0.6)": "rgba(54, 66, 122, 0.78)",
    "rgba(3, 6, 16, 0.66)": "rgba(14, 18, 38, 0.55)",
    "rgba(0, 0, 0, 0.42)": "rgba(0, 0, 0, 0.26)",
    "rgba(0, 0, 0, 0.3)": "rgba(0, 0, 0, 0.18)",
    "rgba(0, 0, 0, 0.5)": "rgba(0, 0, 0, 0.3)",
}

TARGETS = {
    "shopping": (HERE / "shopping-concierge" / "web" / "src" / "styles.css", SHOPPING),
    "travel": (HERE / "travel-concierge" / "web" / "src" / "styles.css", TRAVEL),
}


def main(which: str) -> int:
    path, lift = TARGETS[which]
    text = path.read_text(encoding="utf-8")

    missed = [old for old in lift if old not in text]
    if missed:
        print(f"{which}: NOT FOUND (stale mapping) -> " + ", ".join(missed))
        return 1

    pattern = re.compile("|".join(re.escape(k) for k in sorted(lift, key=len, reverse=True)))
    hits = 0

    def swap(m: re.Match[str]) -> str:
        nonlocal hits
        hits += 1
        return lift[m.group(0)]

    path.write_text(pattern.sub(swap, text), encoding="utf-8")
    print(f"{which}: {len(lift)} values, {hits} occurrences lifted -> {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "shopping"))
