#!/usr/bin/env python
"""Print the distinct human-readable labels in a .drawio -- a quick contents check."""

from __future__ import annotations

import re
import sys
from pathlib import Path

VALUE = re.compile(r'value="([^"]*)"')


def plain(v: str) -> str:
    v = (
        v.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        .replace("&#39;", "'").replace("&amp;", "&")
    )
    v = v.replace("<br>", " / ")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", v)).strip()


def main() -> int:
    for arg in sys.argv[1:]:
        p = Path(arg)
        seen: list[str] = []
        for raw in VALUE.findall(p.read_text(encoding="utf-8")):
            v = plain(raw)
            if v and v not in seen:
                seen.append(v)
        print(f"=== {p.name}: {len(seen)} distinct labels ===")
        for v in seen:
            print(f"  {v[:100]}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
