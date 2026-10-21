#!/usr/bin/env python
"""Pull the official Azure icon SVGs out of a draw.io file into a reusable library.

The icons Microsoft publishes for architecture diagrams are embedded in a `.drawio` as
`image=data:image/svg+xml,<base64>` on a `shape=image` cell. This walks a source file,
decodes each one, and writes it out under a stable content hash.

Icons are keyed by a hash of the *decoded* SVG, not by a prefix of the base64 -- every
one of these payloads begins with the same XML declaration, so a prefix comparison
silently folds a dozen distinct pictures into one.

Names do not come from the source file's labels. A label in someone else's diagram is
that application's component name ("C4 - Foundry Toolbox"), which is exactly the kind
of thing that must not cross over. So each icon is written as `icon-<sha8>.svg`, every
label that used it is recorded in the index as a hint, and the naming is done by hand
after looking at the contact sheet.

What is being taken here is the icon set, not the architecture: the layout, the
groupings and the component choices of the source are ignored. Only the pictures come
across, and only so our own diagrams can use the vocabulary a reader recognises.

    python architectures/_extract_icons.py <source.drawio>

Writes `architectures/icons/icon-<sha8>.svg` plus an `index.json` of hash -> labels.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "icons"

CELL = re.compile(r"<(?:mxCell|object|UserObject)\b[^>]*?>", re.S)
ATTR = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"', re.S)


def unescape(s: str) -> str:
    return (
        s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        .replace("&#39;", "'").replace("&#183;", "-").replace("&amp;", "&")
    )


def plain(text: str) -> str:
    """Strip the HTML draw.io allows inside a label down to readable text."""
    text = unescape(text).replace("<br>", " - ")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    xml = Path(sys.argv[1]).read_text(encoding="utf-8")

    OUT.mkdir(exist_ok=True)
    labels: dict[str, list[str]] = {}
    cells = 0

    for cell in CELL.findall(xml):
        attrs = {k: v for k, v in ATTR.findall(cell)}
        style = unescape(attrs.get("style", ""))
        m = re.search(r"image=(data:image/svg\+xml,[^;\"]+)", style)
        if not m:
            continue
        cells += 1
        payload = m.group(1).split(",", 1)[1]
        try:
            svg = base64.b64decode(payload).decode("utf-8")
        except Exception:
            svg = urllib.parse.unquote(payload)

        key = "icon-" + hashlib.sha256(svg.encode("utf-8")).hexdigest()[:8]
        path = OUT / f"{key}.svg"
        if not path.exists():
            path.write_text(svg, encoding="utf-8")
        label = plain(attrs.get("value", ""))
        if label and label not in labels.setdefault(key, []):
            labels[key].append(label)
        labels.setdefault(key, [])

    (OUT / "index.json").write_text(
        json.dumps(labels, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(f"{cells} icon cells -> {len(labels)} distinct icons in {OUT}")
    for key in sorted(labels):
        hint = "; ".join(labels[key])[:70] or "(no label)"
        print(f"  {key}  {hint}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
