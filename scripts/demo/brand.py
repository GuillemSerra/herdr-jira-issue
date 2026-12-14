"""The brand files of docs/brand: the two banners and the social preview. The mark is the hand-made file mark.svg,
and the wordmark is outlined by wordmark.py."""

from __future__ import annotations

import base64
import re
import subprocess
from pathlib import Path

from wordmark import text_width, wordmark

TAGLINE = "Your Jira issue and its pull requests, beside your agent."
CHIP = "A Herdr app mod"
SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

# The palette of the brand kit. Dark and light name the ink of the text, not the page.
INK, SNOW, JIRA_BLUE, SKY = "#0B1020", "#E6EDF3", "#1868DB", "#579DFF"
FOG, STEEL, SLATE = "#8C9BAB", "#5B667E", "#2A3350"
FONTS = Path(__file__).resolve().parents[2] / "docs" / "demo" / "fonts"
COLORS = {"dark": {"word": SNOW, "hyphen": SKY, "tagline": FOG, "chip": SKY},
          "light": {"word": INK, "hyphen": JIRA_BLUE, "tagline": STEEL, "chip": JIRA_BLUE}}


def mark_body(path: Path) -> str:
    """The shapes of mark.svg, without its <svg> element."""
    return re.search(r"<svg[^>]*>(.*)</svg>", path.read_text(), re.DOTALL).group(1).strip()


def banner(theme: str, mark: str) -> str:
    """The banner of the spec, with its content centred: the text is at most as wide as the tagline in Inter, and
    the reader's system font is close to it."""
    ink = COLORS[theme]
    word, word_w = wordmark(96, 288, 196, ink["word"], ink["hyphen"])
    content = 288 + max(word_w, text_width(FONTS / "Inter-Regular.ttf", TAGLINE, 30)) - 48
    shift = round((1600 - content) / 2 - 48)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="800" height="180" viewBox="0 0 1600 360" role="img" aria-label="jira-issue, a Herdr app mod">
  <title>jira-issue, a Herdr app mod</title>
  <g transform="translate({shift} 0)">
  <g transform="translate(48 84) scale(3)">{mark}</g>
  {word}
  <text x="288" y="252" font-family="{SANS}" font-size="30" fill="{ink['tagline']}">{TAGLINE}</text>
  <text x="288" y="300" font-family="{SANS}" font-size="22" font-weight="600" fill="{ink['chip']}">{CHIP}</text>
  </g>
</svg>
"""


def social(mark: str, pane_svg: Path) -> str:
    """The 1280 x 640 card: the brand at the left, and the pane in a window that bleeds off the right edge."""
    word, _ = wordmark(72, 80, 300, SNOW, SKY)
    full_w, full_h = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', pane_svg.read_text()).groups()
    data = base64.b64encode(pane_svg.read_bytes()).decode()
    cell_w, cell_h, cols, rows = 12.2, 24.4, 72, 34
    win_x, win_y, win_w, bar = 600, 96, 720, 36
    scale = win_w / (cols * cell_w)
    crop_w, crop_h = cols * cell_w, rows * cell_h
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="640" viewBox="0 0 1280 640" role="img" aria-label="jira-issue, a Herdr app mod">
  <title>jira-issue, a Herdr app mod</title>
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{INK}"/><stop offset="1" stop-color="#12306B"/></linearGradient>
    <filter id="shadow" x="-10%" y="-10%" width="120%" height="130%"><feDropShadow dx="0" dy="18" stdDeviation="22" flood-color="#000" flood-opacity="0.55"/></filter>
    <clipPath id="win"><rect x="{win_x}" y="{win_y}" width="{win_w}" height="800" rx="14"/></clipPath>
  </defs>
  <rect width="1280" height="640" fill="url(#bg)"/>
  <g transform="translate(80 96) scale({112 / 64:g})">{mark}</g>
  {word}
  <text x="80" y="352" font-family="Inter" font-size="30" fill="{FOG}">Your Jira issue and its</text>
  <text x="80" y="394" font-family="Inter" font-size="30" fill="{FOG}">pull requests, beside your agent.</text>
  <rect x="80" y="430" width="222" height="44" rx="22" fill="#151B2E" stroke="{SKY}" stroke-width="2"/>
  <text x="191" y="459" text-anchor="middle" font-family="Inter" font-size="22" font-weight="bold" fill="{SKY}">{CHIP}</text>
  <rect x="{win_x}" y="{win_y}" width="{win_w}" height="800" rx="14" fill="{INK}" stroke="{SLATE}" stroke-width="2" filter="url(#shadow)"/>
  <g clip-path="url(#win)">
    <circle cx="{win_x + 20}" cy="{win_y + 18}" r="5.5" fill="#FF5F57"/><circle cx="{win_x + 38}" cy="{win_y + 18}" r="5.5" fill="#FEBC2E"/>
    <circle cx="{win_x + 56}" cy="{win_y + 18}" r="5.5" fill="#28C840"/>
    <line x1="{win_x}" y1="{win_y + bar}" x2="{win_x + win_w}" y2="{win_y + bar}" stroke="{SLATE}" stroke-width="2"/>
    <svg x="{win_x}" y="{win_y + bar}" width="{crop_w * scale:.1f}" height="{crop_h * scale:.1f}" viewBox="9 41 {crop_w} {crop_h}">
      <image href="data:image/svg+xml;base64,{data}" width="{full_w}" height="{full_h}"/>
    </svg>
  </g>
</svg>
"""


MARK = Path(__file__).resolve().parents[2] / "docs" / "brand" / "mark.svg"


def build(out: Path, pane_svg: Path) -> None:
    brand = out / "brand"
    mark = mark_body(MARK)
    for theme in COLORS:
        (brand / f"banner-{theme}.svg").write_text(banner(theme, mark))
    (brand / "social-preview.svg").write_text(social(mark, pane_svg))
    subprocess.run(["rsvg-convert", "--width", "1280", "-o", str(brand / "social-preview.png"),
                    str(brand / "social-preview.svg")], check=True)
