#!/usr/bin/env python
"""Lay every extracted icon out in a grid so they can be identified by eye.

The icons arrive content-hashed and, deliberately, without trustworthy names: the only
labels available come from another application's diagram and describe that
application's components. So the way to find out what each picture actually depicts is
to look at it. This emits a `.drawio` grid of every icon over its hash, which the
normal export path turns into a PNG.

    python architectures/_contact_sheet.py
    drawio -x -f png -s 2 -b 16 -o img/_icons.png drawio/_icons.drawio
"""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
ICONS = HERE / "icons"
DEST = HERE / "drawio" / "_icons.drawio"

CELL_W, CELL_H, ICON = 220, 190, 96
COLS = 7


def main() -> int:
    index = json.loads((ICONS / "index.json").read_text(encoding="utf-8"))
    keys = sorted(index)
    rows = math.ceil(len(keys) / COLS)

    cells: list[str] = []
    for i, key in enumerate(keys):
        col, row = i % COLS, i // COLS
        x, y = 40 + col * CELL_W, 40 + row * CELL_H
        svg = (ICONS / f"{key}.svg").read_text(encoding="utf-8")
        data = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        cells.append(
            f'<mxCell id="i{i}" value="" '
            f'style="shape=image;verticalLabelPosition=bottom;labelBackgroundColor=none;'
            f'verticalAlign=top;aspect=fixed;imageAspect=0;'
            f'image=data:image/svg+xml,{data};" vertex="1" parent="1">'
            f'<mxGeometry x="{x + (CELL_W - ICON) // 2}" y="{y}" '
            f'width="{ICON}" height="{ICON}" as="geometry"/></mxCell>'
        )
        cells.append(
            f'<mxCell id="t{i}" value="{key}" '
            f'style="text;html=1;align=center;verticalAlign=top;fontSize=13;'
            f'fontFamily=Consolas;fontColor=#323130;" vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y + ICON + 8}" width="{CELL_W}" height="24" '
            f'as="geometry"/></mxCell>'
        )

    body = "\n        ".join(cells)
    DEST.write_text(
        '<mxfile host="app.diagrams.net">\n'
        '  <diagram name="icons">\n'
        f'    <mxGraphModel dx="1400" dy="900" grid="0" page="0" background="#FFFFFF" '
        f'math="0" shadow="0">\n'
        "      <root>\n"
        '        <mxCell id="0"/><mxCell id="1" parent="0"/>\n'
        f"        {body}\n"
        "      </root>\n"
        "    </mxGraphModel>\n"
        "  </diagram>\n"
        "</mxfile>\n",
        encoding="utf-8",
    )
    print(f"{len(keys)} icons, {rows} rows -> {DEST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
