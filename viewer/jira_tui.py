from __future__ import annotations

import asyncio
import contextlib
import io
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

import jira_rich
import jira_view
import kitty
import pr_rich
from jira_view import DEFAULT_INTERVAL, JiraViewError, browse_url, drawn_conversation, image_refs, is_pr, pr_label

CSS = """
JiraScreen { background: ansi_default; }
#status { height: 1; padding: 0 1; color: $text-muted; background: $boost; }
#scroll { background: ansi_default; scrollbar-size-vertical: 1; }
#page { padding: 0 1; }
PickScreen { align: center middle; }
PickScreen > OptionList { width: 90%; max-height: 80%; border: round $accent; text-wrap: nowrap; text-overflow: ellipsis; }
"""
FRESH_SECONDS = 60


class JiraScreen(Screen):
    def compose(self) -> ComposeResult:
        yield Static(id="status")
        with VerticalScroll(id="scroll"):
            yield Static(id="page")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#scroll").focus()
        self.app.start()


class PickScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "dismiss_none", "Close")]

    def __init__(self, choices: list[tuple[str, Text]]):
        super().__init__()
        self.choices = choices

    def compose(self) -> ComposeResult:
        yield OptionList(*(Option(prompt, id=key) for key, prompt in self.choices))

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        options.border_title = "Go to"
        options.highlighted = 0

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)


def clock_text(when: float, now: float) -> str:
    day = datetime.fromtimestamp(when)
    if day.date() == datetime.fromtimestamp(now).date():
        return f"{day:%H:%M}"
    return f"{day:%b} {day.day} {day:%H:%M}"


def related(issue: dict | None) -> list[tuple[str, Text]]:
    fields = (issue or {}).get("fields") or {}
    rows: list[tuple[str, dict]] = []
    if fields.get("parent"):
        rows.append(("parent", fields["parent"]))
    rows += [("sub-task", item) for item in sorted(fields.get("subtasks") or [], key=jira_rich._rank)]
    rows += [("child", item) for item in (issue or {}).get("children") or []]
    for link in fields.get("issuelinks") or []:
        kind = link.get("type") or {}
        if link.get("outwardIssue"):
            rows.append((kind.get("outward") or "relates to", link["outwardIssue"]))
        elif link.get("inwardIssue"):
            rows.append((kind.get("inward") or "relates to", link["inwardIssue"]))
    choices = []
    for relation, item in rows:
        item_fields = item.get("fields") or {}
        label = Text.assemble((f"{relation:<14} ", jira_rich.MUTED), (item.get("key", "?"), jira_rich.KEY), " ")
        if item_fields.get("status"):
            label.append_text(jira_rich.status_lozenge(item_fields["status"]))
            label.append(" ")
        label.append(item_fields.get("summary", ""))
        choices.append((item.get("key", "?"), label))
    for pr in (issue or {}).get("pull_requests") or []:
        label = Text.assemble((f"{'pull request':<14} ", jira_rich.MUTED), (pr_label(pr.get("url", "")), jira_rich.KEY),
                              " ", jira_rich.pr_lozenge(jira_rich.pr_state(pr)), " ", pr.get("title", ""))
        choices.append((pr.get("url", ""), label))
    unique: dict[str, Text] = {}
    for ref, label in choices:
        unique.setdefault(ref, label)
    return list(unique.items())


def pr_related(pr: dict | None) -> list[tuple[str, Text]]:
    return [(key, Text.assemble((f"{'issue':<14} ", jira_rich.MUTED), (key, jira_rich.KEY)))
            for key in pr_rich.issue_keys(pr or {})]


def system_open(target: str) -> None:
    with contextlib.suppress(OSError):
        subprocess.run(["open", target], check=False)


def page_videos(page: dict | None) -> list[str]:
    page = page or {}
    images = page.get("images") or {}
    texts = [page.get("body"), *(entry.item.get("body") for entry in drawn_conversation(page).shown)]
    found: list[str] = []
    for text in texts:
        for ref in image_refs(str(text or "")):
            if ref.kind == "video" and "video" in images.get(ref.uuid, {}) and ref.uuid not in found:
                found.append(ref.uuid)
    return found


@dataclass
class Player:
    ref: str
    uuid: str
    image: dict
    frames: list[Path]
    timer: object
    index: int = 0
    paused: bool = False
    done: bool = False


class JiraApp(App):
    CSS = CSS
    TITLE = "Jira"
    BINDINGS = [
        Binding("p", "switch", "PR ⇄ issue"),
        Binding("g", "pick", "Go to"),
        Binding("backspace", "back", "Back"),
        Binding("o", "browser", "Browser"),
        Binding("r", "refresh", "Refresh"),
        Binding("space", "page_down", "Page down", show=False),
        Binding("v", "toggle_video", "Play or pause the video", show=False),
    ]

    def __init__(self, key: str, *, load=jira_rich.load, load_pr=pr_rich.load, interval: float = DEFAULT_INTERVAL,
                 now=None, clock=time.time, browser=system_open, write=None,
                 frames=jira_view.video_frames, opener=system_open, frame_interval: float = 1 / jira_view.VIDEO_FPS,
                 page_store: Path | None = None):
        super().__init__()
        self.home = key
        self.trail = [key]
        self.load = load
        self.load_pr = load_pr
        self.interval = interval
        self.now = now or (lambda: None)
        self.clock = clock
        self.browser = browser
        self.write = write or self._write_to_terminal
        self.sent_images: set[int] = set()
        self.frames = frames
        self.opener = opener
        self.frame_interval = frame_interval
        self.player: Player | None = None
        self.last_video: str | None = None
        self.cutting: set[str] = set()
        self.pages: dict[str, dict] = {}
        self.errors: dict[str, str] = {}
        self.fetched: dict[str, float] = {}
        self.loading: set[str] = set()
        self.page_store = page_store
        self.saved: set[str] = set()
        self._shown: str | None = None

    def on_mount(self) -> None:
        # The ANSI theme passes the terminal palette through, so the pane keeps the terminal background.
        self.theme = "ansi-dark"

    def run(self, **kwargs):
        """`asyncio.run` waits at its end for each thread of the default executor, and a worker can wait for a
        minute on gh or a download. A loop of the app's own closes without that wait."""
        loop = asyncio.new_event_loop()
        try:
            return super().run(loop=loop, **kwargs)
        finally:
            loop.close()

    def get_default_screen(self) -> Screen:
        return JiraScreen()

    @property
    def current(self) -> str:
        return self.trail[-1]

    def start(self) -> None:
        self.show()
        self.fetch(self.home)
        self.set_interval(self.interval, self.action_refresh)

    def fetch(self, ref: str) -> None:
        if ref in self.loading:
            return
        self.loading.add(ref)
        self._redraw(ref)
        self._fetch(ref)

    def fetch_if_old(self, ref: str) -> None:
        if ref not in self.pages or self.clock() - self.fetched[ref] > FRESH_SECONDS:
            self.fetch(ref)

    @work(thread=True)
    def _fetch(self, ref: str) -> None:
        self._load(ref)

    @work(thread=True)
    def preload(self, refs: list[str]) -> None:
        for ref in refs:
            if self.call_from_thread(self._claim, ref):
                self._load(ref)

    def _claim(self, ref: str) -> bool:
        if ref in self.pages or ref in self.loading:
            return False
        self.loading.add(ref)
        return True

    def _load(self, ref: str) -> None:
        if self.page_store:
            saved = jira_view.read_page(self.page_store, ref)
            if saved:
                self.call_from_thread(self._saved, ref, *saved)
        try:
            page, error = (self.load_pr if is_pr(ref) else self.load)(ref), None
        except JiraViewError as exc:
            page, error = None, exc.message
        except Exception as exc:
            page, error = None, f"{pr_label(ref)} did not load: {type(exc).__name__}."
        fetched = self.clock()
        if page is not None and self.page_store:
            jira_view.write_page(self.page_store, ref, fetched, page)
        self.call_from_thread(self._loaded, ref, page, error, fetched)

    def _saved(self, key: str, fetched: float, page: dict) -> None:
        if key not in self.pages:
            jira_view.PROJECTS.update(jira_view.seen_projects(page))
            self.pages[key], self.fetched[key] = page, fetched
            self.saved.add(key)
            self._redraw(key)

    def _loaded(self, key: str, page: dict | None, error: str | None, fetched: float) -> None:
        self.loading.discard(key)
        if page is not None:
            self.pages[key] = page
            self.errors.pop(key, None)
            self.fetched[key] = fetched
            self.saved.discard(key)
            if not is_pr(key):
                self.preload([pr["url"] for pr in page.get("pull_requests") or []])
        if error:
            self.errors[key] = error
        self._redraw(key)

    def _redraw(self, ref: str) -> None:
        if ref == self.current:
            self.show()

    def draw(self, ref: str):
        return (pr_rich.view if is_pr(ref) else jira_rich.view)(self.pages.get(ref), self.errors.get(ref), self.now())

    def _drawn(self, key: str):
        try:
            return self.draw(key)
        except Exception as exc:
            self.pages.pop(key, None)
            self.saved.discard(key)
            self.errors[key] = f"{pr_label(key)} did not draw: {type(exc).__name__}."
            if self.page_store:
                jira_view.forget_page(self.page_store, key)
            return self.draw(key)

    def _write_to_terminal(self, text: str) -> None:
        if self._driver:
            self._driver.write(text)

    def send_images(self, page: dict | None) -> None:
        for image in ((page or {}).get("images") or {}).values():
            if image["id"] in self.sent_images:
                continue
            try:
                png = Path(image["path"]).read_bytes()
            except OSError:
                continue
            self.write(kitty.transmit(png, image["id"], image["cols"], image["rows"]))
            self.sent_images.add(image["id"])

    def show(self) -> None:
        screens = self.screen_stack
        if not screens:
            return
        base, key = screens[0], self.current
        found = base.query("#page")
        if not found:
            return
        page = found.first(Static)
        if key in self.pages or key in self.errors:
            if is_pr(key):
                self.send_images(self.pages.get(key))
            page.update(self._drawn(key))
        else:
            page.update(Text(f"Loading {pr_label(key)}…", style=jira_rich.MUTED))
        base.query_one("#status", Static).update(Text(self.status_text()))
        if self._shown != key:
            self._shown = key
            base.query_one("#scroll", VerticalScroll).scroll_home(animate=False)

    def status_text(self) -> str:
        key = self.current
        parts = [" › ".join(pr_label(ref) for ref in self.trail)]
        if key in self.fetched:
            source = "saved" if key in self.saved else "fetched"
            parts.append(f"{source} {clock_text(self.fetched[key], self.clock())}")
        if key in self.loading:
            parts.append("loading…")
        return "  ·  ".join(parts)

    def page_text(self) -> str:
        width = self.screen.query_one("#page", Static).content_size.width or 80
        console = Console(width=width, file=io.StringIO(), color_system=None)
        if self.current in self.pages or self.current in self.errors:
            console.print(self.draw(self.current))
        return console.file.getvalue()

    def find_text(self, needle: str) -> tuple[int, int]:
        for row, line in enumerate(self.page_text().splitlines()):
            if needle in line:
                left = self.screen.query_one("#page", Static).styles.padding.left
                return row, line.index(needle) + left
        raise LookupError(needle)

    def go(self, ref: str) -> None:
        if ref == self.current or not (jira_view.KEY_RE.fullmatch(ref) or is_pr(ref)):
            return
        self.stop_video()
        if len(self.trail) > 1 and self.trail[-2] == ref:
            self.trail.pop()
        else:
            self.trail.append(ref)
        self.show()
        self.fetch_if_old(ref)

    def action_open_issue(self, key: str) -> None:
        self.go(key)

    def action_open_pr(self, url: str) -> None:
        self.go(url)

    def action_open_link(self, url: str) -> None:
        if jira_view.is_web_url(url):
            self.browser(url)

    # Videos. The app cuts a video into frames one time, then sends one frame each 1/8 s to the Kitty image of
    # its poster. The terminal shows the new image in the same cells, so the video plays in its place.

    def stop_video(self) -> None:
        player, self.player = self.player, None
        if not player:
            return
        player.timer.stop()
        try:
            png = Path(player.image["path"]).read_bytes()
        except OSError:
            return
        self.write(kitty.transmit(png, player.image["id"], player.image["cols"], player.image["rows"]))

    def action_play_video(self, uuid: str) -> None:
        image = ((self.pages.get(self.current) or {}).get("images") or {}).get(uuid) or {}
        if "video" not in image:
            return
        self.last_video = uuid
        player = self.player
        if player and player.uuid == uuid and player.ref == self.current:
            if player.done:
                player.index, player.done, player.paused = 0, False, False
                player.timer.resume()
                self._step()
            elif player.paused:
                player.paused = False
                player.timer.resume()
            else:
                player.paused = True
                player.timer.pause()
        elif uuid not in self.cutting:
            self.stop_video()
            self.cutting.add(uuid)
            self.cut(self.current, uuid, image)

    @work(thread=True)
    def cut(self, ref: str, uuid: str, image: dict) -> None:
        try:
            frames, error = self.frames(image), None
        except JiraViewError as exc:
            frames, error = [], exc
        except Exception as exc:
            frames, error = [], JiraViewError("cut_failed", f"The video did not play: {type(exc).__name__}.")
        self.call_from_thread(self._cut, ref, uuid, image, frames, error)

    def _cut(self, ref: str, uuid: str, image: dict, frames: list[Path], error: JiraViewError | None) -> None:
        self.cutting.discard(uuid)
        if error:
            if error.code == "no_ffmpeg":
                self.notify("ffmpeg is not installed, so the video opens in QuickTime.", markup=False)
                self.opener(image["video"])
            else:
                self.notify(error.message, severity="error", markup=False)
            return
        if ref != self.current:
            return
        self.stop_video()
        self.player = Player(ref, uuid, image, frames, self.set_interval(self.frame_interval, self._step))
        self._step()

    def _step(self) -> None:
        player = self.player
        if not player or player.paused or player.done:
            return
        try:
            png = player.frames[player.index].read_bytes()
        except OSError:
            self.stop_video()
            return
        self.write(kitty.transmit(png, player.image["id"], player.image["cols"], player.image["rows"]))
        player.index += 1
        if player.index >= len(player.frames):
            player.done = True
            player.timer.pause()

    def action_open_video(self, uuid: str) -> None:
        image = ((self.pages.get(self.current) or {}).get("images") or {}).get(uuid) or {}
        if "video" in image:
            self.opener(image["video"])

    def action_toggle_video(self) -> None:
        videos = page_videos(self.pages.get(self.current))
        if not videos:
            self.notify("This page has no video.", markup=False)
            return
        self.action_play_video(self.last_video if self.last_video in videos else videos[0])

    def action_scroll_to_text(self, needle: str) -> None:
        try:
            row, _ = self.find_text(needle)
        except LookupError:
            return
        self.screen.query_one("#scroll", VerticalScroll).scroll_to(y=row, animate=False)

    def action_switch(self) -> None:
        page = self.pages.get(self.current)
        if is_pr(self.current):
            keys = pr_rich.issue_keys(page or {})
            if len(self.trail) > 1 and not is_pr(self.trail[-2]):
                self.go(self.trail[-2])
            elif keys:
                self.go(keys[0])
            else:
                self.notify(f"{pr_label(self.current)} names no Jira issue in its title or branch.", markup=False)
            return
        prs = [pr.get("url", "") for pr in (page or {}).get("pull_requests") or []]
        if len(prs) == 1:
            self.go(prs[0])
        elif prs:
            self.push_screen(PickScreen([c for c in related(page) if is_pr(c[0])]), self._picked)
        else:
            self.notify(f"{self.current} has no pull request.", markup=False)

    def action_back(self) -> None:
        if len(self.trail) > 1:
            self.stop_video()
            self.trail.pop()
            self.show()
            self.fetch_if_old(self.current)

    def action_refresh(self) -> None:
        self.fetch(self.current)

    def action_browser(self) -> None:
        self.browser(self.current if is_pr(self.current) else browse_url(self.current))

    def action_page_down(self) -> None:
        self.screen.query_one("#scroll", VerticalScroll).scroll_page_down()

    def action_pick(self) -> None:
        page = self.pages.get(self.current)
        choices = pr_related(page) if is_pr(self.current) else related(page)
        if not choices:
            self.notify(f"{pr_label(self.current)} has no parent, sub-tasks, child work items, linked issues, or pull requests.",
                        markup=False)
            return
        self.push_screen(PickScreen(choices), self._picked)

    def _picked(self, ref: str | None) -> None:
        if ref:
            self.go(ref)
