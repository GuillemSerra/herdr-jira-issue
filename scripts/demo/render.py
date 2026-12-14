"""Make every image of the README, from fictional data. Run it from anywhere:

    uv run --no-project --with 'rich>=14,<15' --with 'textual>=8,<9' --with fonttools \
        python3 scripts/demo/render.py [--out DIR] [--only NAME ...]

It needs `uv`, `rsvg-convert` (`brew install librsvg`) and `ffmpeg`. It needs no Jira, no GitHub and no network:
the real `JiraApp` runs headless on the fixtures of fixtures.py, and its screens go to SVG, to PNG, and to GIF and MP4.

Scenes are data (SCENES below). A frame is one picture of a scene: the keys to press before it, how long it shows,
the key chip, and the pointer.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FONTS = ROOT / "docs" / "demo" / "fonts"

# The pictures must not depend on the machine: the clock text, and the fonts of rsvg-convert.
os.environ["TZ"] = "UTC"
time.tzset()
os.environ["FONTCONFIG_FILE"] = str(FONTS / "fonts.conf")
sys.path[:0] = [str(ROOT / "viewer"), str(HERE)]

import fixtures
import jira_tui
import jira_view
import kitty
import shots
from overlay import Picture, overlay
from rich.console import Console
from rich.style import Style
from rich.terminal_theme import TerminalTheme
from rich.text import Text
from wordmark import text_width

jira_view.configure(jira_view.Settings(site=fixtures.SITE, email=fixtures.EMAIL, github_owner=fixtures.GITHUB_OWNER))
# The pane links only the keys of a fixed project list, so the demo projects must be on it.
jira_view.PROJECTS.update(fixtures.PROJECTS)

# The brand terminal theme: Ink background, then the 16 ANSI colours.
BRAND = TerminalTheme(
    (0x0B, 0x10, 0x20), (0xD8, 0xDE, 0xE9),
    [(0x1B, 0x22, 0x38), (0xF8, 0x71, 0x68), (0x4B, 0xCE, 0x97), (0xF5, 0xCD, 0x47),
     (0x57, 0x9D, 0xFF), (0x9F, 0x8F, 0xEF), (0x60, 0xC6, 0xD2), (0xD8, 0xDE, 0xE9)],
    [(0x5B, 0x66, 0x7E), (0xFD, 0x98, 0x91), (0x7E, 0xE2, 0xB8), (0xF8, 0xE6, 0xA0),
     (0x85, 0xB8, 0xFF), (0xB8, 0xAC, 0xF6), (0x9D, 0xD9, 0xEE), (0xFF, 0xFF, 0xFF)],
)
CELL_W, CELL_H = 12.2, 24.4  # A cell of a Rich SVG, at its 20 px font.
SVG_ORIGIN = (9, 41)  # Where the cells start in a Rich SVG, after its window chrome.
PANE_COLS, ROWS, AGENT_COLS = 72, 34, 43
DESK_COLS = AGENT_COLS + 1 + PANE_COLS
WIDTH, MARGIN, BAR = 1676, 48, 52  # px of a frame, its backdrop margin, and the bar of its window.
CHIP_ROOM = 48  # Extra px under the window: the key chip sits there, so it never covers the pane.
BAR_FONT = f"{FONTS}/Inter-Bold.ttf"


@dataclass(frozen=True)
class Frame:
    name: str
    seconds: float
    keys: tuple[str, ...] = ()  # Pressed in the pane before this frame is drawn.
    release: bool = False  # Let the held load of the issue end before this frame.
    chip: str = ""  # The text of the key chip.
    pointer: tuple[float, float] | None = None  # Column and row, in cells of the desk.
    pane: bool = True  # False: the agent has the whole window and the pane is not open yet.
    picture: str = ""  # The shot that fills the video box in this frame. Empty: the first picture of the page.


@dataclass(frozen=True)
class Scene:
    name: str  # The stem of the files in docs/media.
    layout: str  # "desk": the agent and the pane. "pane": the pane alone.
    frames: tuple[Frame, ...]
    still: str  # The frame that makes the PNG.
    width: int = WIDTH  # The width of the GIF in px.
    slow_start: bool = False  # The page store holds the issue, and its load waits for a frame with `release`.
    mp4: bool = False
    media: str = ""  # A body of fixtures.MEDIA_BODY: the pull request page then has screenshots or a video.
    setup: tuple[str, ...] = ()  # Keys pressed before the first frame, so the GIF opens on its feature.
    rows: int = ROWS  # The height of the pane in cells. A short pane makes a short GIF.


LINK = (4.2, 11.6)  # The SHOP-142 link of the agent, in cells.
SCENES = (
    Scene("hero", "desk", still="open", slow_start=True, mp4=True, frames=(
        Frame("agent-near", 0.6, pointer=(10, 14.5), pane=False),
        Frame("click", 0.9, chip="⌘ click", pointer=LINK, pane=False),
        Frame("saved", 0.6, pointer=LINK),
        Frame("open", 1.9, release=True, pointer=LINK),
        Frame("goto", 0.8, keys=("g",), chip="g"),
        Frame("goto-down", 0.9, keys=("down", "down"), chip="g  ↓  ↓"),
        Frame("goto-esc", 0.4, keys=("escape",), chip="esc"),
        Frame("pick", 0.7, keys=("p",), chip="p"),
        Frame("review", 1.0, keys=("enter",), chip="⏎"),
        Frame("diff", 1.3, keys=("space",), chip="space"),
        Frame("back", 1.7, keys=("backspace",), chip="⌫"),
    )),
    Scene("navigate", "pane", still="goto", rows=24, frames=(
        Frame("issue", 1.6),
        Frame("goto", 1.5, keys=("g",), chip="g"),
        Frame("goto-down", 1.2, keys=("down",), chip="g  ↓"),
        Frame("subtask", 2.2, keys=("enter",), chip="⏎"),
        Frame("back", 2.0, keys=("backspace",), chip="⌫"),
    )),
    Scene("review", "pane", still="review", setup=("p", "enter"), rows=24, frames=(
        Frame("review", 2.2),
        Frame("checks", 2.0, keys=("space",), chip="space"),
        Frame("diff", 2.4, keys=("space",), chip="space"),
    )),
    Scene("images", "pane", still="after", media="images", setup=("p", "enter") + ("down",) * 16, frames=(
        Frame("before", 2.4),
        Frame("after", 2.8, keys=("down",) * 14, chip="↓"),
    )),
    Scene("play", "pane", still="play-2", media="video", setup=("p", "enter") + ("down",) * 14, frames=(
        Frame("poster", 1.6),
        Frame("play-1", 0.9, chip="v", picture="play-1"),
        Frame("play-2", 0.9, picture="play-2"),
        Frame("play-3", 2.0, picture="play-3"),
    )),
)


def fix(svg: str) -> str:
    """librsvg trims the leading and trailing spaces of each <text> unless xml:space is preserve, and it cannot fetch
    the Fira Code web font of the Rich template, so name the font that fonts.conf has."""
    svg = svg.replace('<svg class="rich-terminal"', '<svg xml:space="preserve" class="rich-terminal"', 1)
    return svg.replace("font-family: Fira Code, monospace", 'font-family: "Fira Code", monospace')


def export(app: jira_tui.JiraApp) -> str:
    """App.export_screenshot with a terminal theme. Textual 8 passes no theme to the export of Rich, and the export
    uses 2 private names of Textual (`_compositor`, `_background_screens`), so the Textual pin is below 9."""
    width, height = app.size
    console = Console(width=width, height=height, file=io.StringIO(), force_terminal=True, color_system="truecolor",
                      record=True, legacy_windows=False, safe_box=False)
    console.print(app.screen._compositor.render_update(full=True, screen_stack=app._background_screens))
    return fix(console.export_svg(title="jira-issue", theme=BRAND))


async def until(pilot, condition, what: str) -> None:
    for _ in range(400):
        if condition():
            return
        await pilot.pause(0.025)
    raise TimeoutError(what)


def media_entries(scene: Scene, work: Path) -> dict[str, dict]:
    """The Kitty entries of the media of a scene, as `jira_view.pr_images` makes them: a PNG and its size in cells."""
    if not scene.media:
        return {}
    pngs = shots.make(work)
    names = {"images": ("before", "after"), "video": ("poster",)}[scene.media]
    return {fixtures.MEDIA[name if name != "poster" else "video"]: {
        "path": str(pngs[name]), "width": shots.W, "height": shots.H, "id": kitty.image_id(fixtures.MEDIA[
            name if name != "poster" else "video"]), "cols": shots.COLS, "rows": shots.ROWS} for name in names}


def with_media(svg: str, scene: Scene, frame: Frame, images: dict[str, dict], work: Path) -> str:
    """The pane SVG with the screenshots drawn over the placeholder cells. A video box shows `frame.picture`."""
    if not images:
        return svg
    pictures = {}
    for entry in images.values():
        png = Path(entry["path"])
        if frame.picture:
            png = work / "shots" / f"{frame.picture}.png"
        pictures[entry["id"]] = Picture(png, entry["cols"], entry["rows"])
    return overlay(svg, pictures)


async def run_scene(scene: Scene, work: Path) -> dict[str, Path]:
    """Run the real app through the keys of the scene, and save the pane of each frame as an SVG."""
    hold = threading.Event()
    if not scene.slow_start:
        hold.set()
    store = work / f"{scene.name}-pages"
    if scene.slow_start:
        jira_view.write_page(store, fixtures.HOME, fixtures.FETCHED, fixtures.ISSUES[fixtures.HOME])

    images = media_entries(scene, work)

    def load(key: str) -> dict:
        if key == fixtures.HOME:
            hold.wait(30)
        return fixtures.ISSUES[key]

    app = jira_tui.JiraApp(fixtures.HOME, load=load, load_pr=lambda url: fixtures.pr_page(url, scene.media, images), interval=7200,
                           now=lambda: fixtures.NOW, clock=lambda: fixtures.FETCHED, write=lambda _: None,
                           browser=lambda _: None, opener=lambda _: None,
                           page_store=store if scene.slow_start else None)

    async def settle(pilot) -> None:
        await pilot.pause()
        if hold.is_set():
            await app.workers.wait_for_complete()
        await pilot.pause()

    panes: dict[str, Path] = {}
    async with app.run_test(size=(PANE_COLS, scene.rows)) as pilot:
        if scene.slow_start:
            await until(pilot, lambda: fixtures.HOME in app.saved, "the saved page")
        await settle(pilot)
        for key in scene.setup:
            await pilot.press(key)
            await settle(pilot)
        for frame in scene.frames:
            if frame.release:
                hold.set()
            for key in frame.keys:
                await pilot.press(key)
                await settle(pilot)
            if frame.release:
                await settle(pilot)
                await until(pilot, lambda: fixtures.HOME not in app.saved, "the fresh page")
            if frame.pane:
                panes[frame.name] = work / f"{scene.name}-{frame.name}-pane.svg"
                panes[frame.name].write_text(with_media(export(app), scene, frame, images, work))
    return panes


def agent_svg(work: Path) -> Path:
    """The agent at its prompt, 116 columns wide. The desk crops the first 43 columns when the pane is open."""
    console = Console(width=DESK_COLS, file=io.StringIO(), force_terminal=True, color_system="truecolor",
                      record=True)
    ok = ("  ✓ ", "#4bce97")
    lines = [Text.assemble(("~/code/storefront ", "bold #579dff"), ("fix/SHOP-142-gift-card", "#9f8fef")), Text(""),
             Text.assemble(("› ", "#4bce97"), "fix the gift card bug, SHOP-142"), Text(""),
             Text.assemble(ok, "Read src/cart/giftCard.ts"), Text.assemble(ok, "Edit src/cart/money.ts"),
             Text.assemble(ok, "Run npm test  ", ("12 passed", "#4bce97")), Text(""),
             Text("  The balance stays in minor units now."), Text("  The pull request is open:"), Text(""),
             Text.assemble("  ", ("SHOP-142", Style(color="#579dff", underline=True, bold=True))), Text(""),
             Text.assemble("  ", ("storefront#2817", Style(color="#579dff", underline=True))), Text(""),
             Text.assemble(("› ", "#4bce97"), ("▌", "#d8dee9"))]
    assert lines[int(LINK[1])].plain.strip() == "SHOP-142"
    for line in lines + [Text("")] * (ROWS - len(lines)):
        console.print(Text(" ") + line)
    path = work / "agent.svg"
    path.write_text(fix(console.export_svg(title="agent", theme=BRAND)))
    return path


def crop(path: Path, x: float, cols: int, rows: int) -> str:
    """The cells of a Rich SVG, without its window, as a nested <svg> at x."""
    full_w, full_h = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', path.read_text()).groups()
    w, h = cols * CELL_W, rows * CELL_H
    return (f'<svg x="{x}" y="0" width="{w}" height="{h}" viewBox="{SVG_ORIGIN[0]} {SVG_ORIGIN[1]} {w} {h}">'
            f'<image href="{path.name}" width="{full_w}" height="{full_h}"/></svg>')


def chip_svg(label: str, cx: float, cy: float) -> str:
    """A key chip centred on cx, with its top at cy."""
    width = round(text_width(BAR_FONT, label, 22) + 44)
    return (f'<g transform="translate({cx - width / 2:.1f} {cy})"><rect width="{width}" height="48" rx="10" '
            f'fill="#151B2E" stroke="#579DFF" stroke-width="2"/><text x="{width / 2}" y="32" text-anchor="middle" '
            f'font-family="Inter" font-size="22" font-weight="bold" fill="#FFFFFF" xml:space="preserve">'
            f'{label}</text></g>')


def frame_svg(scene: Scene, frame: Frame, pane: Path | None, agent: Path) -> str:
    cols = DESK_COLS if scene.layout == "desk" else PANE_COLS
    inner_w, inner_h = cols * CELL_W, scene.rows * CELL_H
    scale = (WIDTH - 2 * MARGIN) / inner_w
    win_w, win_h = WIDTH - 2 * MARGIN, BAR + inner_h * scale
    height = round(win_h + 2 * MARGIN + CHIP_ROOM)
    if scene.layout == "pane":
        cells, focus = crop(pane, 0, PANE_COLS, scene.rows), (0, win_w)
    elif frame.pane:
        divider = (AGENT_COLS + 0.5) * CELL_W
        cells = (f'{crop(agent, 0, AGENT_COLS, scene.rows)}<line x1="{divider}" y1="0" x2="{divider}" y2="{inner_h}" '
                 f'stroke="#2A3350" stroke-width="2"/>{crop(pane, (AGENT_COLS + 1) * CELL_W, PANE_COLS, scene.rows)}')
        focus = ((AGENT_COLS + 1) * CELL_W * scale, win_w)
    else:
        cells, focus = crop(agent, 0, DESK_COLS, scene.rows), (0, win_w)
    pointer = ""
    if frame.pointer:
        px, py = frame.pointer[0] * CELL_W, frame.pointer[1] * CELL_H
        pointer = (f'<path transform="translate({px:.1f} {py:.1f})" d="M0 0V26L7 20L12 31L16 29L11 18H20Z" '
                   f'fill="#fff" stroke="#000" stroke-width="1.5"/>')
    chip = chip_svg(frame.chip, (focus[0] + focus[1]) / 2, win_h + 14) if frame.chip else ""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" viewBox="0 0 {WIDTH} {height}">
<defs><clipPath id="win"><rect width="{win_w}" height="{win_h}" rx="14"/></clipPath>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0B1020"/>
<stop offset="1" stop-color="#12306B"/></linearGradient>
<filter id="shadow" x="-10%" y="-10%" width="120%" height="130%"><feDropShadow dx="0" dy="18" stdDeviation="22"
flood-color="#000" flood-opacity="0.55"/></filter></defs>
<rect width="{WIDTH}" height="{height}" fill="url(#bg)"/>
<g transform="translate({MARGIN} {MARGIN})">
<rect width="{win_w}" height="{win_h}" rx="14" fill="#0B1020" stroke="#2A3350" stroke-width="2" filter="url(#shadow)"/>
<circle cx="26" cy="26" r="7" fill="#FF5F57"/><circle cx="48" cy="26" r="7" fill="#FEBC2E"/>
<circle cx="70" cy="26" r="7" fill="#28C840"/>
<text x="{win_w / 2}" y="32" text-anchor="middle" font-family="Inter" font-size="17" fill="#8C9BAB">storefront</text>
<line x1="0" y1="{BAR}" x2="{win_w}" y2="{BAR}" stroke="#2A3350" stroke-width="2"/>
<g clip-path="url(#win)"><g transform="translate(0 {BAR}) scale({scale})">{cells}</g></g>
<rect width="{win_w}" height="{win_h}" rx="14" fill="none" stroke="#2A3350" stroke-width="2"/>
<g transform="translate(0 {BAR}) scale({scale})">{pointer}</g>
{chip}
</g></svg>"""


def rasterize(svg: Path, png: Path) -> None:
    subprocess.run(["rsvg-convert", "-o", str(png), str(svg)], check=True)


def encode(scene: Scene, pngs: list[Path], out: Path, work: Path) -> None:
    """GIF with a palette of the changing pixels (two passes in one command), and MP4 for the hero."""
    listing = work / f"{scene.name}.txt"
    listing.write_text("".join(f"file '{p.name}'\nduration {f.seconds}\n" for p, f in zip(pngs, scene.frames))
                       + f"file '{pngs[-1].name}'\n")
    base = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing)]
    scale = "" if scene.width == WIDTH else f"scale={scene.width}:-1:flags=lanczos,"
    subprocess.run(base + ["-vf", scale + "split[a][b];[a]palettegen=stats_mode=diff[p];"
                           "[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle",
                           "-fps_mode", "vfr", "-loop", "0", str(out / f"{scene.name}.gif")], check=True)
    if scene.mp4:
        total = str(sum(f.seconds for f in scene.frames))  # The repeated last file would add a hold.
        subprocess.run(base + ["-t", total, "-vf", "fps=25,format=yuv420p", "-c:v", "libx264", "-crf", "20", "-preset", "slow",
                               "-movflags", "+faststart", str(out / f"{scene.name}.mp4")], check=True)


def build_scene(scene: Scene, work: Path, out: Path, agent: Path) -> None:
    panes = asyncio.run(run_scene(scene, work))
    svgs, pngs = [], []
    for frame in scene.frames:
        svg = work / f"{scene.name}-{frame.name}.svg"
        svg.write_text(frame_svg(scene, frame, panes.get(frame.name), agent))
        svgs.append(svg)
        pngs.append(svg.with_suffix(".png"))
    with ThreadPoolExecutor() as pool:
        list(pool.map(rasterize, svgs, pngs))
    names = [f.name for f in scene.frames]
    (out / f"{scene.name}.png").write_bytes(pngs[names.index(scene.still)].read_bytes())
    encode(scene, pngs, out, work)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs", help="The folder with media/ and brand/.")
    parser.add_argument("--only", nargs="*", choices=[s.name for s in SCENES] + ["brand"],
                        help="Make only these scenes, or the brand files.")
    parser.add_argument("--work", type=Path, help="Keep the SVG and PNG of each frame in this folder.")
    args = parser.parse_args()
    (args.out / "media").mkdir(parents=True, exist_ok=True)
    (args.out / "brand").mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="herdr-jira-demo-") as tmp:
        work = args.work or Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        agent = agent_svg(work)
        for scene in SCENES:
            if not args.only or scene.name in args.only:
                build_scene(scene, work, args.out / "media", agent)
        if not args.only or "brand" in args.only:
            import brand

            social = Scene("social", "pane", still="issue", frames=(Frame("issue", 1),))
            brand.build(args.out, asyncio.run(run_scene(social, work))["issue"])
    print(f"done in {time.monotonic() - started:.1f} s")


if __name__ == "__main__":
    main()
