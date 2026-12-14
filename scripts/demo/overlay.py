"""Draw a picture over the Kitty placeholder cells of a Rich SVG. Rich exports those cells as private-use text, so
the image of a pull request does not show in the SVG: this puts the fictional screenshot where the terminal would."""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import NamedTuple

import kitty

CELL_W, CELL_H = 12.2, 24.4  # A cell of a Rich SVG, at its 20 px font.
TEXT_RE = re.compile(r'<text class="([^"]+)" x="([\d.]+)" y="[\d.]+" textLength="[\d.]+" '
                     r'clip-path="url\(#[^"]*-line-(\d+)\)">([^<]*)</text>')
FILL_RE = re.compile(r"\.(terminal-\d+-r\d+) \{ fill: #([0-9a-f]{6}) \}")


class Picture(NamedTuple):
    png: Path
    cols: int
    rows: int


def overlay(svg: str, pictures: dict[int, Picture]) -> str:
    """`pictures` maps the id of a Kitty image (the colour of its cells) to its PNG and its size in cells. A page that
    scrolls shows only some rows of an image, so each row says which row of the image it is, and the picture is
    clipped to the rows on screen."""
    fills = {name: int(rgb, 16) for name, rgb in FILL_RE.findall(svg)}
    seen: dict[int, list[tuple[int, int, float]]] = {}

    def take(found: re.Match) -> str:
        name, x, line, text = found.groups()
        if not text.startswith(kitty.PLACEHOLDER) or fills.get(name) not in pictures:
            return found.group()
        seen.setdefault(fills[name], []).append((int(line), kitty.DIACRITICS.index(text[1]), float(x)))
        return ""

    svg = TEXT_RE.sub(take, svg)
    shapes = []
    for ident, rows in seen.items():
        picture = pictures[ident]
        first, row, x = min(rows)
        top, last = (first - row) * CELL_H, max(rows)[0]
        data = base64.b64encode(picture.png.read_bytes()).decode()
        shapes.append(f'<clipPath id="shot{ident}"><rect x="{x}" y="{first * CELL_H:.1f}" '
                      f'width="{picture.cols * CELL_W:.1f}" height="{(last - first + 1) * CELL_H:.1f}"/></clipPath>'
                      f'<g clip-path="url(#shot{ident})"><image x="{x}" y="{top:.1f}" width="{picture.cols * CELL_W:.1f}" '
                      f'height="{picture.rows * CELL_H:.1f}" preserveAspectRatio="xMidYMid meet" '
                      f'href="data:image/png;base64,{data}"/></g>')
    head, middle, tail = svg.rsplit("</g>", 2)
    return f"{head}{''.join(shapes)}</g>{middle}</g>{tail}"
