from __future__ import annotations

import contextlib
import io
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse, urlsplit

from rich import box
from rich.color import ColorParseError
from rich.console import Console, Group, RenderableType
from rich.padding import Padding
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.rule import Rule
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

import jira_view
from jira_view import COMMENT_COUNT, JiraViewError, browse_url

CATEGORY_COLORS = {"new": ("#292a2e", "#dddee1"), "indeterminate": ("#ffffff", "#1868db"),
                   "done": ("#ffffff", "#1f845a")}
BLOCKED_COLORS = ("#ffffff", "#c9372c")
INLINE_STATUS_COLORS = {
    "neutral": ("#292a2e", "#dddee1"), "purple": ("#ffffff", "#8270db"), "blue": ("#ffffff", "#1868db"),
    "red": ("#ffffff", "#c9372c"), "yellow": ("#292a2e", "#f5cd47"), "green": ("#ffffff", "#1f845a"),
}
PANEL_COLORS = {"info": "#579dff", "note": "#9f8fef", "success": "#4bce97", "warning": "#f5cd47",
                "error": "#f87168"}
PRIORITY_ICONS = {"highest": ("▲▲", "#f87168"), "high": ("▲", "#f87168"), "medium": ("=", "#f5cd47"),
                  "low": ("▼", "#579dff"), "lowest": ("▼▼", "#579dff")}
TYPE_ICONS = {"epic": ("◆", "#9f8fef"), "story": ("■", "#4bce97"), "task": ("✔", "#579dff"),
              "bug": ("●", "#f87168"), "sub-task": ("◇", "#579dff"), "subtask": ("◇", "#579dff")}
LINK = "#579dff"
KEY = "bold #579dff"
MUTED = "#8c8f97"
CODE = "#f5a97f on #22272e"
SUBTLE_BORDER = "#3d4046"

KEY_IN_TEXT = re.compile(r"(?<![\w/-])([A-Z][A-Z0-9_]{1,9})-([0-9]+)(?![\w-])")
URL_IN_TEXT = re.compile(r"https?://[^\s<>()\[\]]+[^\s<>()\[\].,;:!?'\"]")
BROWSE_RE = re.compile(r"/browse/([^/?#]+)")
SELECTED_ISSUE_RE = re.compile(r"[?&]selectedIssue=([^&]+)")
ISSUE_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")
INLINE = frozenset({"text", "hardBreak", "mention", "emoji", "status", "date", "inlineCard", "placeholder",
                    "inlineExtension", "mediaInline"})
BULLETS = ("•", "◦", "▪")
CATEGORY_ORDER = {"indeterminate": 1, "new": 2, "done": 3}


def _children(node: dict) -> list:
    return node.get("content") or []


def _name(value: dict | None, field: str = "name", default: str = "none") -> str:
    return (value or {}).get(field) or default


def _category(item: dict) -> str | None:
    return (((item.get("fields") or {}).get("status") or {}).get("statusCategory") or {}).get("key")


def _blocked(name: str) -> bool:
    return "block" in name.lower()


def lozenge(label: str, colors: tuple[str, str]) -> Text:
    """A colored label. The color is on the label only, so a wider table cell does not fill with it."""
    fg, bg = colors
    return Text.assemble((f" {label.upper()} ", f"bold {fg} on {bg}"))


def status_lozenge(status: dict | None) -> Text:
    status = status or {}
    label = status.get("name") or "?"
    category = (status.get("statusCategory") or {}).get("key")
    colors = BLOCKED_COLORS if _blocked(label) else CATEGORY_COLORS.get(category, CATEGORY_COLORS["new"])
    return lozenge(label, colors)


def open_issue(key: str) -> Style:
    return Style(link=browse_url(key), meta={"@click": f"app.open_issue({key!r})"})


def _issue_key(text: str) -> str | None:
    if re.search(r"%(?![0-9A-Fa-f]{2})", text):
        return None
    try:
        key = unquote(text, errors="strict").strip().upper()
    except UnicodeDecodeError:
        return None
    return key if ISSUE_KEY_RE.fullmatch(key) else None


def site_key(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if not host or host != urlparse(jira_view.settings().site).hostname:
        return None
    browse = BROWSE_RE.search(parts.path)
    if browse:
        return _issue_key(browse.group(1))
    selected = SELECTED_ISSUE_RE.search(f"?{parts.query}")
    return _issue_key(selected.group(1)) if selected else None


def open_link(url: str) -> Style:
    if not jira_view.is_web_url(url):
        return Style()
    key = site_key(url)
    if key:
        return Style(link=url, meta={"@click": f"app.open_issue({key!r})"})
    return Style(link=url, meta={"@click": f"app.open_link({url!r})"})


def issue_key(key: str) -> Text:
    return Text.assemble((key, Style.parse(KEY) + open_issue(key)))


def ago(stamp: str | None, now: datetime | None = None) -> str:
    if not stamp:
        return ""
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        return stamp
    seconds = int(((now or datetime.now(timezone.utc)) - when).total_seconds())
    for size, unit in ((86400 * 30, "mo"), (86400 * 7, "w"), (86400, "d"), (3600, "h"), (60, "min")):
        if seconds >= size:
            return f"{seconds // size} {unit} ago"
    return "just now"


def short_url(url: str) -> str:
    key = site_key(url)
    if key:
        return key
    try:
        parsed = urlparse(url)
    except ValueError:
        return url if len(url) <= 48 else url[:47] + "…"
    shown = (parsed.netloc.removeprefix("www.") + parsed.path).rstrip("/")
    return shown if len(shown) <= 48 else shown[:47] + "…"


def section(title: str, extra: str = "") -> Rule:
    label = Text.assemble((title, "bold"), (f"  {extra}" if extra else "", MUTED))
    return Rule(label, align="left", style=MUTED)


def inline(nodes: list, base: str = "") -> Text:
    out = Text(style=base)
    for node in nodes:
        out.append_text(inline_node(node))
    return out


@jira_view.adf_node(Text)
def inline_node(node: dict) -> Text:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "text":
        return marked(node.get("text", ""), node.get("marks") or [])
    if kind == "hardBreak":
        return Text("\n")
    if kind == "mention":
        return Text("@" + (attrs.get("text") or "someone").lstrip("@"), style="bold #6cc3e0")
    if kind == "emoji":
        return Text(attrs.get("text") or attrs.get("shortName", ""))
    if kind == "status":
        colors = INLINE_STATUS_COLORS.get(attrs.get("color"), INLINE_STATUS_COLORS["neutral"])
        return lozenge(attrs.get("text", ""), colors)
    if kind == "date":
        return Text(jira_view.adf_date(attrs), style="bold")
    if kind == "inlineCard":
        return card(attrs.get("url", ""))
    if kind in INLINE:
        return Text(attrs.get("text", ""))
    return inline(_children(node))


def card(url: str) -> Text:
    if not url:
        return Text("")
    key = site_key(url)
    if key:
        return issue_key(key)
    return Text(short_url(url), style=Style(color=LINK, underline=True) + open_link(url))


def marked(value: str, marks: list) -> Text:
    style = Style()
    kinds = set()
    for mark in marks:
        kind = mark.get("type")
        attrs = mark.get("attrs") or {}
        kinds.add(kind)
        if kind == "strong":
            style += Style(bold=True)
        elif kind == "em":
            style += Style(italic=True)
        elif kind == "strike":
            style += Style(strike=True, dim=True)
        elif kind == "underline":
            style += Style(underline=True)
        elif kind == "code":
            style += Style.parse(CODE)
        elif kind == "link" and attrs.get("href"):
            key = site_key(attrs["href"])
            look = Style.parse(KEY) if key and value.strip() == key else Style(color=LINK, underline=True)
            style += look + open_link(attrs["href"])
        elif kind == "textColor" and isinstance(attrs.get("color"), str):
            with contextlib.suppress(ColorParseError):
                style += Style(color=attrs["color"])
    out = Text(value, style=style)
    return out if kinds & {"code", "link"} else linkify(out)


def linkify(out: Text) -> Text:
    for match in URL_IN_TEXT.finditer(out.plain):
        out.stylize(Style(color=LINK, underline=True) + open_link(match.group(0)), *match.span())
    for match in KEY_IN_TEXT.finditer(out.plain):
        if match.group(1) in jira_view.PROJECTS:
            out.stylize(Style.parse(KEY) + open_issue(match.group(0)), *match.span())
    return out


def blocks(nodes: list, gap: bool = True) -> Group:
    parts = [part for part in (block(node) for node in nodes) if part is not None]
    if gap:
        parts = [item for index, part in enumerate(parts) for item in ([Text("")] if index else []) + [part]]
    return Group(*parts)


def content(node: dict) -> RenderableType:
    kids = _children(node)
    if all(kid.get("type") in INLINE for kid in kids):
        return inline(kids)
    return blocks(kids, gap=False)


def document(node: object) -> RenderableType | None:
    return block(jira_view.clip(node))


@jira_view.adf_node(Text)
def block(node: dict) -> RenderableType | None:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind in INLINE:
        return inline_node(node)
    if kind == "doc":
        return blocks(_children(node))
    if kind == "paragraph":
        rendered = inline(_children(node))
        return rendered if rendered.plain.strip() else None
    if kind == "heading":
        level = int(attrs.get("level", 1) or 1)
        return inline(_children(node), base={1: "bold underline", 2: "bold #579dff"}.get(level, "bold"))
    if kind in ("bulletList", "orderedList", "taskList", "decisionList"):
        return listing(node)
    if kind == "codeBlock":
        code = "".join(kid.get("text", "") for kid in _children(node)).rstrip("\n")
        return Syntax(code, str(attrs.get("language") or "text"), theme="github-dark", word_wrap=True,
                      padding=(0, 1), background_color="#161b22")
    if kind == "blockquote":
        grid = Table.grid(padding=(0, 1))
        grid.add_column(style=MUTED, no_wrap=True)
        grid.add_column(ratio=1, overflow="fold")
        grid.add_row("┃", blocks(_children(node)))
        return grid
    if kind == "panel":
        return panel(node)
    if kind in ("expand", "nestedExpand"):
        title = Text.assemble(("▾ ", MUTED), (attrs.get("title") or "Details", "bold"))
        return Group(title, Padding(blocks(_children(node)), (0, 0, 0, 2), expand=False))
    if kind == "rule":
        return Rule(style=MUTED)
    if kind == "table":
        return table(node)
    if kind in ("mediaSingle", "mediaGroup", "media"):
        count = sum(1 for kid in _children(node) if kid.get("type") in ("media", "mediaInline")) or 1
        label = "1 attachment" if count == 1 else f"{count} attachments"
        return Text(f"▣ {label} (open the issue to see it)", style=f"italic {MUTED}")
    if kind in ("blockCard", "embedCard"):
        return card(attrs.get("url", "")) or None
    return content(node)


def listing(node: dict, depth: int = 0) -> Table:
    kind = node.get("type")
    start = int((node.get("attrs") or {}).get("order", 1) or 1)
    items = _children(node)
    width = len(str(start + len(items) - 1)) + 1
    grid = Table.grid(padding=(0, 1))
    grid.add_column(no_wrap=True)
    grid.add_column(ratio=1, overflow="fold")
    for index, item in enumerate(items):
        if kind == "orderedList":
            marker = Text(f"{start + index}.".rjust(width), style=MUTED)
        elif item.get("type") == "taskItem":
            done = (item.get("attrs") or {}).get("state") == "DONE"
            marker = Text("[x]", style="bold #4bce97") if done else Text("[ ]", style=MUTED)
        elif item.get("type") == "decisionItem":
            marker = Text("◈", style="#4bce97")
        else:
            marker = Text(BULLETS[depth % len(BULLETS)], style=MUTED)
        if item.get("type") in ("taskItem", "decisionItem"):
            body = inline(_children(item))
        else:
            parts = (listing(kid, depth + 1) if kid.get("type") in ("bulletList", "orderedList", "taskList")
                     else block(kid) for kid in _children(item))
            body = Group(*(part for part in parts if part is not None))
        grid.add_row(marker, body)
    return grid


def panel_title(node: dict) -> tuple[str | None, list]:
    kids = list(_children(node))
    if kids:
        first = kids[0]
        texts = [kid for kid in _children(first) if kid.get("type") == "text"]
        bold = all(any(mark.get("type") == "strong" for mark in (kid.get("marks") or [])) for kid in texts)
        if texts and len(texts) == len(_children(first)) and (
                first.get("type") == "heading" or (first.get("type") == "paragraph" and bold)):
            return "".join(kid.get("text", "") for kid in texts).strip().rstrip(":"), kids[1:]
    return None, kids


def panel(node: dict) -> Panel:
    color = PANEL_COLORS.get((node.get("attrs") or {}).get("panelType"), MUTED)
    title, kids = panel_title(node)
    return Panel(blocks(kids), title=Text(title, style=f"bold {color}") if title else None, title_align="left",
                 border_style=color, box=box.ROUNDED, padding=(0, 1))


def table(node: dict) -> RenderableType:
    rows = _children(node)
    if not rows:
        return Text("")
    header = all(cell.get("type") == "tableHeader" for cell in _children(rows[0]))
    width = max(len(_children(row)) for row in rows)
    out = Table(box=box.ROUNDED, show_header=header, header_style="bold", border_style=MUTED, show_lines=True,
                padding=(0, 1))
    first = _children(rows[0])
    for index in range(width):
        out.add_column(content(first[index]) if header and index < len(first) else "", overflow="fold")
    for row in rows[1:] if header else rows:
        cells = [content(cell) for cell in _children(row)]
        out.add_row(*(cells + [""] * (width - len(cells))))
    return out


def type_badge(issuetype: dict | None) -> Text:
    label = _name(issuetype, default="Issue")
    glyph, color = TYPE_ICONS.get(label.lower(), ("■", MUTED))
    return Text(f"{glyph} {label}", style=color)


def header(issue: dict, now: datetime | None) -> Panel:
    key = issue.get("key", "?")
    fields = issue.get("fields") or {}
    status = fields.get("status") or {}
    category = (status.get("statusCategory") or {}).get("key")
    border = BLOCKED_COLORS[1] if _blocked(_name(status)) else CATEGORY_COLORS.get(category, CATEGORY_COLORS["new"])[1]

    top = Text.assemble(type_badge(fields.get("issuetype")), "  ", issue_key(key))
    parent = fields.get("parent")
    if parent:
        parent_fields = parent.get("fields") or {}
        top.append("  in  ", style=MUTED)
        top.append_text(type_badge(parent_fields.get("issuetype")))
        top.append(" ")
        top.append_text(issue_key(parent.get("key", "?")))
        top.append(f" {parent_fields.get('summary', '')}".rstrip(), style=MUTED)

    priority = _name(fields.get("priority"))
    glyph, color = PRIORITY_ICONS.get(priority.lower(), ("·", MUTED))
    assigned = bool(fields.get("assignee"))
    meta = Text.assemble(status_lozenge(status), "   ", (f"{glyph} {priority}", color), "   ", ("@", MUTED),
                         (_name(fields.get("assignee"), "displayName", "Unassigned"), "bold" if assigned else MUTED))
    updated = ago(fields.get("updated"), now)
    if updated:
        meta.append(f"   updated {updated}", style=MUTED)

    url = browse_url(key)
    rows: list[RenderableType] = [top, Text(""), Text(fields.get("summary", ""), style="bold"), Text(""), meta]
    if fields.get("labels"):
        rows.append(Text("  ".join(f"#{label}" for label in fields["labels"]), style=MUTED))
    rows.append(Text(url, style=Style(color=MUTED, underline=True, link=url,
                                      meta={"@click": f"app.open_link({url!r})"})))
    return Panel(Group(*rows), box=box.ROUNDED, border_style=border, padding=(0, 1))


def related(rows: list[tuple[str, dict]], relation: bool = False) -> Table:
    out = Table(box=None, show_header=False, padding=(0, 1), pad_edge=False, expand=True)
    if relation:
        out.add_column(style=MUTED, no_wrap=True)
    out.add_column(no_wrap=True)
    out.add_column(no_wrap=True)
    out.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    for label, item in rows:
        item_fields = item.get("fields") or {}
        summary = Text(item_fields.get("summary", ""), style=MUTED if _category(item) == "done" else "")
        cells = [issue_key(item.get("key", "?")), status_lozenge(item_fields.get("status")), summary]
        out.add_row(*([Text(label)] if relation else []), *cells)
    return out


def _rank(item: dict) -> tuple:
    label = _name((item.get("fields") or {}).get("status"), default="")
    return (0 if _blocked(label) else CATEGORY_ORDER.get(_category(item), 2), label, item.get("key", ""))


def subtasks(fields: dict) -> list[RenderableType]:
    items = fields.get("subtasks") or []
    if not items:
        return []
    done = sum(1 for item in items if _category(item) == "done")
    progress = Table.grid(padding=(0, 1))
    progress.add_row(ProgressBar(total=len(items), completed=done, width=24, complete_style="#4bce97",
                                 finished_style="#4bce97", style=SUBTLE_BORDER),
                     Text(f"{done} of {len(items)} done", style=MUTED))
    return [section("Sub-tasks", str(len(items))), progress, Text(""),
            related([("", item) for item in sorted(items, key=_rank)])]


def child_rows(items: list[dict]) -> Table:
    out = Table(box=None, show_header=False, padding=(0, 1), pad_edge=False, expand=True)
    out.add_column(no_wrap=True)
    out.add_column(no_wrap=True)
    out.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    out.add_column(no_wrap=True)
    out.add_column(no_wrap=True)
    for item in items:
        item_fields = item.get("fields") or {}
        done = _category(item) == "done"
        glyph, color = TYPE_ICONS.get(_name(item_fields.get("issuetype"), default="").lower(), ("■", MUTED))
        key = issue_key(item.get("key", "?"))
        if done:
            key.stylize("strike dim")
        assignee = _name(item_fields.get("assignee"), "displayName", "unassigned")
        out.add_row(Text(glyph, style=color), key,
                    Text(item_fields.get("summary", ""), style=MUTED if done else ""),
                    Text(assignee, style=MUTED), status_lozenge(item_fields.get("status")))
    return out


def children(issue: dict) -> list[RenderableType]:
    items = issue.get("children") or []
    if not items:
        error = issue.get("children_error")
        return [section("Child work items"), Text(error, style=MUTED)] if error else []
    done = sum(1 for item in items if _category(item) == "done")
    percent = done * 100 // len(items)
    first = "the first " if issue.get("children_more") else ""
    progress = Table.grid(padding=(0, 1))
    progress.add_row(ProgressBar(total=len(items), completed=done, width=24, complete_style="#4bce97",
                                 finished_style="#4bce97", style=SUBTLE_BORDER),
                     Text(f"{done} of {first}{len(items)} done · {percent}% done", style=MUTED))
    more = "+" if issue.get("children_more") else ""
    return [section("Child work items", f"{len(items)}{more}"), progress, Text(""), child_rows(items)]


def links(fields: dict) -> list[RenderableType]:
    rows = []
    for link in fields.get("issuelinks") or []:
        kind = link.get("type") or {}
        if link.get("outwardIssue"):
            rows.append((kind.get("outward") or "relates to", link["outwardIssue"]))
        elif link.get("inwardIssue"):
            rows.append((kind.get("inward") or "relates to", link["inwardIssue"]))
    if not rows:
        return []
    return [section("Linked issues", str(len(rows))), related(rows, relation=True)]


PR_STATE_COLORS = {"OPEN": ("#ffffff", "#1868db"), "DRAFT": ("#292a2e", "#dddee1"),
                   "MERGED": ("#ffffff", "#6e5dc6"), "DECLINED": ("#ffffff", "#c9372c"),
                   "CLOSED": ("#ffffff", "#c9372c")}
REVIEW_TEXT = {"APPROVED": ("approved", "#4bce97"), "CHANGES_REQUESTED": ("changes requested", "#f87168"),
               "REVIEW_REQUIRED": ("review required", "#8c8f97")}
PENDING = "#e2b203"
PASS = "#4bce97"
FAIL = "#f87168"


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _dev_line(kind: str, item: dict) -> Text | None:
    n = int(item.get("count") or 0)
    if kind == "branch":
        line = Text(f"⎇ {_count(n, 'branch', 'branches')}")
    elif kind == "repository":
        line = Text(f"◦ {_count(n, 'commit', 'commits')}")
    elif kind == "pullrequest":
        line = Text(f"⇅ {_count(n, 'pull request', 'pull requests')}  ")
        state = str(item.get("state") or "").upper()
        if state:
            line.append_text(lozenge(state, PR_STATE_COLORS.get(state, CATEGORY_COLORS["new"])))
    elif kind == "build":
        failed = int(item.get("failedBuildCount") or 0)
        line = Text(f"⟳ {_count(n, 'build', 'builds')}  ")
        if failed:
            line.append(f"✕ {failed} failing", style=f"bold {FAIL}")
        elif int(item.get("successfulBuildCount") or 0) == n:
            line.append("✓ all passing", style=PASS)
        else:
            line.append(f"✓ {item.get('successfulBuildCount') or 0} passing", style=PASS)
    elif kind == "deployment-environment":
        line = Text("⇪ deployed to ")
        envs = item.get("topEnvironments") or []
        for i, env in enumerate(envs):
            done = str(env.get("status") or "").upper() == "DEPLOYED"
            line.append(", " if i else "")
            line.append(str(env.get("title") or "?"), style=f"bold {PASS if done else FAIL}")
        if not envs:
            line.append(_count(n, "environment", "environments"))
    elif kind == "review":
        line = Text(f"☑ {_count(n, 'review', 'reviews')}")
    else:
        return None
    return line


DEV_ORDER = ("branch", "repository", "pullrequest", "build", "deployment-environment", "review")


def pr_state(pr: dict) -> str:
    state = str(pr.get("state") or "").upper()
    return "DRAFT" if pr.get("isDraft") and state == "OPEN" else state


def pr_lozenge(state: str) -> Text:
    return lozenge(state, PR_STATE_COLORS.get(state, CATEGORY_COLORS["new"]))


def gh_ago(stamp: str | None, now: datetime | None) -> str:
    return ago(str(stamp or "").replace("Z", ".000+0000"), now)


def button(label: str, action: str) -> Text:
    return Text(f" {label} ", style=Style(color="#ffffff", bgcolor="#1868db", bold=True, meta={"@click": action}))


def review_button(url: str) -> Text:
    return button("▶ Review", f"app.open_pr({url!r})")


def pull_request(pr: dict, now: datetime | None, *, alone: bool = False) -> list[Text]:
    url = str(pr.get("url") or "")
    click = open_link(url)
    repo = (pr.get("repository") or {}).get("name", "")
    top = Text("  ")
    top.append(f"#{pr.get('number', '?')}", style=click + Style.parse(KEY))
    top.append(f" {repo} ", style=click + Style.parse(MUTED))
    if not alone:
        top.append_text(pr_lozenge(pr_state(pr)))
    top.append(f" {pr.get('title', '')}", style=click + Style(bold=True))
    if not alone:
        top.append("  ")
        top.append_text(review_button(url))

    info = Text("    ", style=MUTED)
    if pr.get("headRefName"):
        info.append(f"{pr['headRefName']} → {pr.get('baseRefName', '?')}")
    if pr.get("additions") is not None:
        info.append("  ")
        info.append(f"+{pr['additions']}", style=PASS)
        info.append(f" −{pr.get('deletions', 0)}", style=FAIL)
        info.append(f"  {_count(int(pr.get('changedFiles') or 0), 'file', 'files')}")
    checks = pr.get("checks") or {}
    if checks.get("failed"):
        info.append(f"  ✕ {checks['failed']} failing", style=f"bold {FAIL}")
    elif checks.get("pending"):
        info.append(f"  ● {checks['pending']} running", style=PENDING)
    elif checks.get("passed"):
        info.append(f"  ✓ {checks['passed']} checks passed", style=PASS)
    review = REVIEW_TEXT.get(str(pr.get("reviewDecision") or ""))
    if review:
        info.append(f"  {review[0]}", style=review[1])
    author = (pr.get("author") or {}).get("login")
    if author:
        info.append(f"  @{author}")
    when = gh_ago(pr.get("updatedAt"), now)
    if when:
        info.append(f"  {when}")
    return [top, info]


def development(issue: dict, now: datetime | None) -> list[RenderableType]:
    """The Development panel of Jira: counts and states from the dev summary. Jira gives no names or links here."""
    dev = issue.get("development") or {}
    prs = issue.get("pull_requests") or []
    rows: list[RenderableType] = []
    for kind in DEV_ORDER:
        line = _dev_line(kind, dev[kind]) if kind in dev else None
        if line is not None:
            when = ago(dev[kind].get("lastUpdated"), now)
            if when:
                line.append(f"   {when}", style=MUTED)
            rows.append(line)
        if kind == "pullrequest" and prs:
            alone = len(prs) == 1
            if line is None:
                line = Text(f"⇅ {_count(len(prs), 'pull request', 'pull requests')}  ")
                if alone:
                    line.append_text(pr_lozenge(pr_state(prs[0])))
                rows.append(line)
            if alone:
                line.append("   ")
                line.append_text(review_button(str(prs[0].get("url") or "")))
            for pr in prs:
                rows += pull_request(pr, now, alone=alone)
        if kind == "pullrequest" and issue.get("pull_requests_error"):
            rows.append(Text(f"⇅ {issue['pull_requests_error']}", style=FAIL))
    if not rows:
        return []
    return [section("Development"), *rows]


def comments(fields: dict, now: datetime | None) -> list[RenderableType]:
    comment = fields.get("comment") or {}
    items = comment.get("comments") or []
    if not items:
        return []
    total = comment.get("total", len(items))
    shown = list(reversed(items[-COMMENT_COUNT:]))
    out: list[RenderableType] = [section("Comments", f"newest {len(shown)} of {total}" if total > len(shown)
                                         else str(total))]
    for item in shown:
        stamp = (item.get("created") or "")[:16].replace("T", " ")
        title = Text.assemble((_name(item.get("author"), "displayName", "unknown"), "bold default"),
                              (f" {ago(item.get('created'), now)} · {stamp}", MUTED))
        body = document(item.get("body") or {"type": "doc"}) or Text("")
        out.append(Panel(body, title=title, title_align="left", border_style=SUBTLE_BORDER, box=box.ROUNDED,
                         padding=(0, 1)))
    return out


def _starts_with_titled_panel(description: dict | None) -> bool:
    first = (_children(description or {}) or [{}])[0]
    return first.get("type") == "panel" and panel_title(first)[0] is not None


def render(issue: dict, now: datetime | None = None) -> Group:
    fields = issue.get("fields") or {}
    parts: list[RenderableType] = [header(issue, now)]
    for extra in (development(issue, now), children(issue), subtasks(fields), links(fields)):
        if extra:
            parts += [Text(""), *extra]
    description = fields.get("description")
    parts += [Text(""), section("" if _starts_with_titled_panel(description) else "Description")]
    parts.append((document(description) if description else None) or Text("No description.", style=f"italic {MUTED}"))
    more = comments(fields, now)
    if more:
        parts += [Text(""), *more]
    return Group(*parts)


def page(issue: dict | None, error: str | None, *, width: int, color: bool = True,
         now: datetime | None = None) -> str:
    console = Console(width=width, file=io.StringIO(), force_terminal=color,
                      color_system="truecolor" if color else None)
    console.print(view(issue, error, now))
    return console.file.getvalue()


def view(issue: dict | None, error: str | None, now: datetime | None = None) -> Group:
    parts: list[RenderableType] = [error_panel(error)] if error else []
    if issue:
        parts.append(render(issue, now))
    return Group(*parts)


def error_panel(error: str, title: str = "Jira error") -> Panel:
    return Panel(Text(error), title=Text(title, style=f"bold {FAIL}"), title_align="left", border_style=FAIL,
                 box=box.ROUNDED)


def load(key: str, *, run=subprocess.run, which=shutil.which, urlopen=jira_view.jira_open) -> dict:
    search = ThreadPoolExecutor(max_workers=1)
    prs = search.submit(jira_view.pull_requests, key, run=run, which=which)
    search.shutdown(wait=False)
    issue = jira_view.fetch(key, token=jira_view.read_token(run=run), urlopen=urlopen)
    try:
        issue["pull_requests"] = prs.result()
    except JiraViewError as exc:
        issue["pull_requests"], issue["pull_requests_error"] = [], exc.message
    return issue


def print_once(key: str, *, out=sys.stdout, load=load, width: int | None = None, color: bool = True) -> int:
    issue, error = None, None
    try:
        issue = load(key)
    except JiraViewError as exc:
        error = exc.message
    out.write(page(issue, error, width=width or shutil.get_terminal_size().columns, color=color))
    out.flush()
    return 1 if error else 0


