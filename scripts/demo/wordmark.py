"""The `jira-issue` wordmark as outlined SVG paths, and the width of a text in a font.

The outlines come from JetBrains Mono ExtraBold (OFL, in docs/demo/fonts), so the wordmark looks the same in
every browser, with no font on the reader's machine. The hyphen is a one-cell block, in its own colour.

    uv run --no-project --with fonttools python3 scripts/demo/wordmark.py > wordmark.svg
"""

from __future__ import annotations

import sys
from functools import cache
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

FONT = Path(__file__).resolve().parents[2] / "docs" / "demo" / "fonts" / "JetBrainsMono-ExtraBold.ttf"
TEXT = "jira-issue"
HYPHEN_HEIGHT = 0.18  # em


@cache
def _font(path: str) -> TTFont:
    return TTFont(path)


def text_width(font_path: str | Path, text: str, size: float) -> float:
    """The advance width of `text` in px at `size`, without kerning."""
    font = _font(str(font_path))
    cmap, hmtx = font.getBestCmap(), font["hmtx"]
    return sum(hmtx[cmap[ord(char)]][0] for char in text) * size / font["head"].unitsPerEm


def wordmark(size: float, x: float, baseline: float, fill: str, hyphen: str) -> tuple[str, float]:
    """The SVG of the wordmark with its left edge at x and its baseline at `baseline`, and its width in px."""
    font = _font(str(FONT))
    cmap, glyphs, hmtx = font.getBestCmap(), font.getGlyphSet(), font["hmtx"]
    em = font["head"].unitsPerEm
    scale = size / em
    pen = SVGPathPen(glyphs, ntos=lambda value: f"{value:g}")
    cursor, block = 0, None
    for char in TEXT:
        name = cmap[ord(char)]
        advance = hmtx[name][0]
        if char == "-":
            bounds = BoundsPen(glyphs)
            glyphs[name].draw(bounds)
            block = (cursor, (bounds.bounds[1] + bounds.bounds[3]) / 2, advance)
        else:
            glyphs[name].draw(TransformPen(pen, (1, 0, 0, 1, cursor, 0)))
        cursor += advance
    left, middle, advance = block
    top = baseline - (middle + HYPHEN_HEIGHT * em / 2) * scale
    svg = (f'<path transform="translate({x:g} {baseline:g}) scale({scale:g} {-scale:g})" fill="{fill}" '
           f'd="{pen.getCommands()}"/>'
           f'<rect x="{x + left * scale:g}" y="{top:.2f}" width="{advance * scale:g}" '
           f'height="{HYPHEN_HEIGHT * size:g}" fill="{hyphen}"/>')
    return svg, cursor * scale


if __name__ == "__main__":
    body, width = wordmark(96, 0, 96, "#E6EDF3", "#579DFF")
    sys.stdout.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" height="130" '
                     f'viewBox="0 0 {width:g} 130" role="img" aria-label="jira-issue">{body}</svg>\n')
