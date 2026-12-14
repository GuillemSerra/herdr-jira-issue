"""The fictional screenshots and the video frames of a pull request: a cart page of a shop that does not exist.

Each picture is an SVG that rsvg-convert makes into a PNG, at 3 times its size, so the pane overlay stays sharp.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

# The pane draws a shot in COLS x ROWS cells. The cells of the SVG export are 12.2 x 24.4 px, so H fills them.
COLS, ROWS = 60, 11
W, SCALE = 480, 3
H = round(W * ROWS * 24.4 / (COLS * 12.2))
SANS = "Inter, sans-serif"
INK, MUTED, LINE, GREEN, BLUE = "#1B2236", "#667085", "#E4E7EC", "#127A4B", "#1868DB"


def row(y: int, name: str, price: str, tint: str, color: str = INK) -> str:
    return (f'<rect x="24" y="{y - 11}" width="22" height="22" rx="6" fill="{tint}"/>'
            f'<text x="62" y="{y + 4}" font-size="13" fill="{color}">{name}</text>'
            f'<text x="262" y="{y + 4}" font-size="13" text-anchor="end" fill="{color}">{price}</text>')


def cart(after: bool, *, currency_open: bool = False) -> str:
    """The cart in GBP. Before the fix the gift card line is gone, and after it the line and the total are right."""
    total = "£38.50" if after else "£60.00"
    gift = row(144, "Gift card ACME-GIFT-25", "-£21.50", "#C7F0DD", GREEN) if after else ""
    summary_gift = (f'<text x="300" y="104" font-size="12" fill="{GREEN}">Gift card</text>'
                    f'<text x="456" y="104" font-size="12" text-anchor="end" fill="{GREEN}">-£21.50</text>'
                    if after else "")
    menu = (f'<g><rect x="372" y="34" width="84" height="54" rx="8" fill="#fff" stroke="{LINE}"/>'
            f'<text x="384" y="55" font-size="12" fill="{MUTED}">EUR €</text>'
            f'<rect x="376" y="62" width="76" height="20" rx="5" fill="#E8F1FF"/>'
            f'<text x="384" y="76" font-size="12" font-weight="bold" fill="{BLUE}">GBP £</text></g>'
            if currency_open else "")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{SANS}">
<rect width="{W}" height="{H}" fill="#F4F6FA"/>
<rect width="{W}" height="32" fill="#fff"/><line x1="0" y1="32" x2="{W}" y2="32" stroke="{LINE}"/>
<text x="24" y="21" font-size="13" font-weight="bold" fill="{INK}" letter-spacing="1.5">ACME SHOP</text>
<rect x="392" y="8" width="64" height="18" rx="9" fill="#F2F4F7" stroke="{LINE}"/>
<text x="424" y="21" font-size="11" text-anchor="middle" fill="{INK}">GBP £  ▾</text>
<text x="24" y="58" font-size="15" font-weight="bold" fill="{INK}">Your cart</text>
<rect x="14" y="68" width="262" height="{104 if after else 76}" rx="10" fill="#fff" stroke="{LINE}"/>
{row(88, "Linen shirt", "£41.00", "#DCE6FF")}
{row(116, "Canvas tote", "£19.00", "#FBE7C6")}
{gift}
<rect x="290" y="46" width="176" height="{128 if after else 112}" rx="10" fill="#fff" stroke="{LINE}"/>
<text x="300" y="68" font-size="13" font-weight="bold" fill="{INK}">Summary</text>
<text x="300" y="88" font-size="12" fill="{MUTED}">Subtotal</text>
<text x="456" y="88" font-size="12" text-anchor="end" fill="{MUTED}">£60.00</text>
{summary_gift}
<line x1="300" y1="{116 if after else 100}" x2="456" y2="{116 if after else 100}" stroke="{LINE}"/>
<text x="300" y="{136 if after else 120}" font-size="14" font-weight="bold" fill="{INK}">Total</text>
<text x="456" y="{136 if after else 120}" font-size="14" font-weight="bold" text-anchor="end" fill="{INK}">{total}</text>
<rect x="300" y="{144 if after else 128}" width="156" height="22" rx="11" fill="{BLUE}"/>
<text x="378" y="{159 if after else 143}" font-size="12" font-weight="bold" text-anchor="middle" fill="#fff">Checkout</text>
{menu}
</svg>"""


def video_frame(label: str, after: bool, elapsed: int, *, menu: bool = False, poster: bool = False) -> str:
    """A frame of the screen recording: the cart, a progress bar and a clock, and a play button on the poster."""
    base = cart(after, currency_open=menu).replace("</svg>", "")
    done = 480 * elapsed / 9
    play = ('<circle cx="240" cy="100" r="30" fill="#0B1020" fill-opacity="0.72"/>'
            '<path d="M230 84L256 100L230 116Z" fill="#fff"/>' if poster else "")
    return (f'{base}{play}<rect y="192" width="480" height="8" fill="#0B1020" fill-opacity="0.55"/>'
            f'<rect y="192" width="{done:.0f}" height="8" fill="{BLUE}"/>'
            f'<text x="10" y="186" font-size="10" fill="{MUTED}">{label} · 0:0{elapsed} / 0:09</text></svg>')


def to_png(svg: str, path: Path) -> Path:
    path.with_suffix(".svg").write_text(svg)
    subprocess.run(["rsvg-convert", "--zoom", str(SCALE), "-o", str(path), str(path.with_suffix(".svg"))], check=True)
    return path


def make(work: Path) -> dict[str, Path]:
    """Every picture of a pull request, by name."""
    shots = work / "shots"
    shots.mkdir(exist_ok=True)
    pictures = {"before": cart(False), "after": cart(True),
                "poster": video_frame("Switch to GBP", False, 0, poster=True),
                "play-1": video_frame("Switch to GBP", False, 2),
                "play-2": video_frame("Switch to GBP", False, 4, menu=True),
                "play-3": video_frame("Switch to GBP", True, 7)}
    return {name: to_png(svg, shots / f"{name}.png") for name, svg in pictures.items()}
