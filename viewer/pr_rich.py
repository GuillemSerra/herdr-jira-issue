from __future__ import annotations

import html
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import NamedTuple

from rich import box
from markdown_it.common.normalize_url import normalizeLink
from markdown_it.token import Token
from rich.console import Group, RenderableType
from rich.emoji import Emoji
from rich.markdown import Markdown, MarkdownElement
from rich.panel import Panel
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text

import jira_view
import kitty
from jira_rich import (FAIL, KEY, MUTED, PASS, PENDING, PR_STATE_COLORS, REVIEW_TEXT,
                       SUBTLE_BORDER, _count, button, error_panel, gh_ago, linkify, open_issue, open_link, pr_lozenge,
                       pr_state, section)
from jira_view import ImageRef, drawn_conversation

COMMIT_LIMIT = 30
DIFF_LINE_LIMIT = 2000
ADDED = Style(color="#4bce97", bgcolor="#12291f")
REMOVED = Style(color="#f87168", bgcolor="#331817")
HUNK = Style(color="#579dff", italic=True)
REVIEWER_STATES = {"CHANGES_REQUESTED": ("✕", "changes requested", FAIL), "APPROVED": ("✓", "approved", PASS),
                   "PENDING": ("●", "waiting", PENDING), "NOT_ASKED": ("○", "not asked", MUTED),
                   "COMMENTED": ("✎", "commented", MUTED), "DISMISSED": ("–", "dismissed", MUTED)}
# A review with one of these states stays the state of its reviewer until the next one. A comment does not.
OPINIONS = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
FILE_MARK = "▍"
LINK_ATTRS = {"link_open": "href", "image": "src"}
SPACES = re.compile(r"[ \t\n\r\f]+")
HEADINGS = frozenset(f"h{level}" for level in range(1, 7))
PARAGRAPH_TAGS = frozenset({"p", "div", "details", "table", "blockquote", "hr"})
LINE_TAGS = frozenset({"li", "ul", "ol", "tr", "summary"})
CELL_TAGS = frozenset({"th", "td"})
DROPPED_TAGS = frozenset({"script", "style"})
KEY_IN_REF = re.compile(r"(?<![A-Z0-9])(?=([A-Z][A-Z0-9_]{1,9})-([0-9]+)(?![0-9]))")
MEDIA_TAGS = frozenset({"img", "video"})
BREAKS = frozenset({"softbreak", "hardbreak"})
CELLS = frozenset({"th_open", "td_open"})
BARE_ASSET_RE = re.compile(r"https://github\.com/user-attachments/assets/[0-9a-f-]{36}", re.IGNORECASE)
BARE_REPO_RE = re.compile(r"(?<![(\"'=<\[])https://(?:github\.com/[^/\s]+/[^/\s]+/(?:blob|raw)"
                          r"|raw\.githubusercontent\.com/[^/\s]+/[^/\s]+)/[^\s<>\"')\]]+", re.IGNORECASE)


def load(url: str) -> dict:
    return jira_view.pull_request_page(url)


def file_anchor(index: int, total: int) -> str:
    return f"{FILE_MARK} {index}/{total} "


def issue_keys(pr: dict) -> list[str]:
    found: list[str] = []
    for match in KEY_IN_REF.finditer(f"{pr.get('title', '')} {str(pr.get('headRefName') or '').upper()}"):
        key = f"{match.group(1)}-{match.group(2)}"
        if match.group(1) in jira_view.PROJECTS and key not in found:
            found.append(key)
    return found


class TagReader(HTMLParser):
    def __init__(self, markup: str):
        super().__init__(convert_charrefs=True)
        self.name, self.href, self.attrs = "", "", []
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        href = next((value for key, value in attrs if key == "href" and value), "").strip()
        self.name, self.href, self.attrs = tag, normalizeLink(href), attrs

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        self.name = f"/{tag}"


class HtmlBlock(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[Token] = []
        self.line: list[Token] = []
        self.pre: list[str] | None = None
        self.gap, self.code, self.bold, self.dropped = True, False, False, False

    def put(self, text: str):
        if self.line and self.line[-1].type == "text":
            self.line[-1].content += text
        else:
            self.line.append(Token("text", "", 0, content=text))
        self.gap = text.endswith(" ")

    def trim(self):
        if self.line and self.line[-1].type == "text":
            self.line[-1].content = self.line[-1].content.rstrip(" ")
            if not self.line[-1].content:
                self.line.pop()

    def line_break(self, forced: bool = False):
        if forced or (self.line and self.line[-1].type != "hardbreak"):
            self.trim()
            self.line.append(Token("hardbreak", "br", 0))
            self.gap = True

    def flush(self):
        while self.line and self.line[-1].type == "hardbreak":
            self.line.pop()
        self.trim()
        if self.bold:
            self.line.append(Token("strong_close", "strong", -1))
        if any(token.type in ("text", "code_inline", "media") for token in self.line):
            self.out += [Token("paragraph_open", "p", 1, block=True),
                         Token("inline", "", 0, children=self.line, block=True),
                         Token("paragraph_close", "p", -1, block=True)]
        self.line, self.gap, self.code, self.bold = [], True, False, False

    def fence(self):
        code = "".join(self.pre or []).removeprefix("\n").rstrip()
        self.pre = None
        if code:
            self.out.append(Token("fence", "code", 0, content=f"{code}\n", block=True))

    def handle_starttag(self, tag, attrs):
        if self.pre is not None:
            if tag == "br":
                self.pre.append("\n")
        elif tag in DROPPED_TAGS:
            self.dropped = True
        elif tag == "pre":
            self.flush()
            self.pre = []
        elif tag == "br":
            self.line_break(forced=True)
        elif tag == "a":
            self.line.append(Token("html_inline", "", 0, content=self.get_starttag_text() or ""))
        elif tag == "code":
            self.code = True
        elif tag in MEDIA_TAGS:
            ref = tag_ref(tag, attrs)
            if ref:
                self.line.append(Token("media", "", 0, meta={"ref": ref}))
                self.gap = False
        else:
            if tag in PARAGRAPH_TAGS or tag in HEADINGS:
                self.flush()
            elif tag in LINE_TAGS:
                self.line_break()
            if tag in HEADINGS:
                self.line.append(Token("strong_open", "strong", 1))
                self.bold = True
            if tag == "summary":
                self.put("▸ ")
            elif tag in CELL_TAGS and self.line and self.line[-1].type != "hardbreak":
                self.put("  ")

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if self.pre is not None:
            if tag == "pre":
                self.fence()
        elif tag in DROPPED_TAGS:
            self.dropped = False
        elif tag == "a":
            self.line.append(Token("html_inline", "", 0, content="</a>"))
        elif tag == "code":
            self.code = False
        elif tag in HEADINGS or tag in PARAGRAPH_TAGS:
            self.flush()
        elif tag in LINE_TAGS:
            self.line_break()

    def handle_data(self, data):
        data = jira_view.drop_controls(data)
        if self.dropped or not data:
            return
        if self.pre is not None:
            self.pre.append(data)
        elif self.code:
            self.line.append(Token("code_inline", "code", 0, content=data.replace("\n", " ")))
            self.gap = False
        else:
            data = SPACES.sub(" ", data)
            if self.gap:
                data = data.lstrip(" ")
            if data:
                self.put(data)


def html_tokens(content: str) -> list[Token]:
    """Before Python 3.13.6, HTMLParser tries each `<` that has no `>` after it again to the end of the text. No tag
    can end after the last `>`, so that text bypasses the parser."""
    content = jira_view.COMMENT_RE.sub("", content)
    cut = content.rfind(">") + 1
    parser = HtmlBlock()
    parser.feed(content[:cut])
    parser.close()
    parser.handle_data(html.unescape(content[cut:]))
    if parser.pre is not None:
        parser.fence()
    parser.flush()
    return parser.out


def media_ref(src: str, alt: str, kind: str) -> ImageRef | None:
    file = jira_view.repo_file(src)
    if file:
        file_kind = jira_view.repo_kind(file[2])
        return ImageRef(jira_view.repo_key(*file), alt, src, file_kind) if file_kind else None
    uuid = jira_view.UUID_RE.search(src)
    return ImageRef(uuid.group(), alt, src, kind) if uuid else None


def tag_ref(name: str, attrs: list[tuple[str, str | None]]) -> ImageRef | None:
    if name not in MEDIA_TAGS:
        return None
    values = {key: value or "" for key, value in reversed(attrs)}
    alt = jira_view.drop_controls(values.get("alt", "")).strip()
    return media_ref(values.get("src", ""), alt, "video" if name == "video" else "image")


def alt_text(image: Token) -> str:
    parts = (" " if child.type in BREAKS else child.content if child.type in ("text", "code_inline", "image") else ""
             for child in image.children or ())
    return jira_view.drop_controls("".join(parts)).strip()


def media_tokens(ref: ImageRef, linked: bool) -> list[Token]:
    mark, fallback = ("🎬", "video") if ref.kind == "video" else ("🖼", "image")
    label = Token("text", "", 0, content=f"{mark} {SPACES.sub(' ', ref.alt).strip() or fallback}")
    marker = Token("media", "", 0, meta={"ref": ref})
    if linked:
        return [label, marker]
    href = normalizeLink(ref.src)
    return [Token("link_open", "a", 1, attrs={"href": href if jira_view.is_web_url(href) else ""}), label,
            Token("link_close", "a", -1), marker]


def image_parts(ref: ImageRef, image: dict) -> list[RenderableType]:
    return video_parts(ref.uuid, image) if ref.kind == "video" else [
        kitty.placeholder(image["id"], image["cols"], image["rows"])]


def video_parts(uuid: str, image: dict) -> list[RenderableType]:
    """Under a video: its two buttons, then its poster. Each part is its own renderable, because a wrapped Text
    would wrap the rows of the placeholder in a narrow pane. The poster takes no click: Textual draws a click
    span in its link color, and the terminal then finds no image for the cells."""
    buttons = Text.assemble(button("▶ Play", f"app.play_video({uuid!r})"), "  ",
                            button("Open in QuickTime", f"app.open_video({uuid!r})"))
    return [buttons, kitty.placeholder(image["id"], image["cols"], image["rows"])]


class MediaBlock(MarkdownElement):
    def __init__(self, ref: ImageRef, image: dict):
        self.ref, self.image = ref, image

    @classmethod
    def create(cls, markdown: Markdown, token: Token) -> MediaBlock:
        return cls(token.meta["ref"], token.meta["image"])

    def __rich_console__(self, console, options):
        yield from image_parts(self.ref, self.image)


class LinkedMarkdown(Markdown):
    elements = {**Markdown.elements, "media": MediaBlock}

    def __rich_console__(self, console, options):
        for segment in super().__rich_console__(console, options):
            link = segment.style.link if segment.style else None
            yield Segment(segment.text, segment.style + open_link(link), segment.control) if link else segment


def bare_links(content: str) -> list[Token]:
    out: list[Token] = []
    last = 0
    spans = sorted((span for span in linkify(Text(content)).spans if not isinstance(span.style, str)
                    and span.style.link), key=lambda span: span.start)
    for span in spans:
        if span.start < last:
            continue
        out += [Token("text", "", 0, content=content[last:span.start]),
                Token("link_open", "a", 1, attrs={"href": span.style.link}),
                Token("text", "", 0, content=content[span.start:span.end]), Token("link_close", "a", -1)]
        last = span.end
    return [*out, Token("text", "", 0, content=content[last:])] if out else []


def linked_text(content: str) -> list[Token]:
    return bare_links(content) or ([Token("text", "", 0, content=content)] if content else [])


def text_tokens(content: str) -> list[Token]:
    out: list[Token] = []
    last = 0
    for found in BARE_REPO_RE.finditer(content):
        src = found.group().rstrip(".,;:!")
        ref = media_ref(src, "", "image")
        if ref and ref.kind == "video":
            out += [*linked_text(content[last:found.start()]), *media_tokens(ref, False)]
            last = found.start() + len(src)
    return [*out, *linked_text(content[last:])] if out else bare_links(content)


def line_end(children: list[Token], index: int) -> bool:
    if not 0 <= index < len(children):
        return True
    return children[index].type in BREAKS or (children[index].type == "html_inline"
                                              and TagReader(children[index].content).name == "br")


def bare_asset(children: list[Token], index: int) -> ImageRef | None:
    src = children[index].content.strip(" \t")
    if BARE_ASSET_RE.fullmatch(src) and line_end(children, index - 1) and line_end(children, index + 1):
        return media_ref(src, "", "video")
    return None


def inline_tokens(children: list[Token]) -> list[Token]:
    out: list[Token] = []
    inside, anchor, nested = 0, None, 0
    for index, child in enumerate(children):
        linked = inside > 0 or anchor is not None
        if child.type == "media":
            out += media_tokens(child.meta["ref"], linked)
            continue
        if child.type == "html_inline":
            tag = TagReader(child.content)
            ref = tag_ref(tag.name, tag.attrs)
            if ref:
                out += media_tokens(ref, linked)
            elif tag.name == "br":
                out.append(Token("hardbreak", "br", 0))
            elif tag.name == "a" and anchor is not None:
                nested += 1
            elif tag.name == "a" and not inside and jira_view.is_web_url(tag.href):
                anchor = len(out)
                out.append(Token("link_open", "a", 1, attrs={"href": tag.href}))
            elif tag.name == "/a" and anchor is not None:
                if nested:
                    nested -= 1
                else:
                    out.append(Token("link_close", "a", -1))
                    anchor = None
            continue
        inside += {"link_open": 1, "link_close": -1}.get(child.type, 0)
        if child.type == "image":
            ref = media_ref(str(child.attrs.get("src", "")), alt_text(child), "image")
            if ref:
                out += media_tokens(ref, linked)
                continue
        name = LINK_ATTRS.get(child.type)
        if name and not jira_view.is_web_url(str(child.attrs.get(name, ""))):
            child.attrs[name] = ""
        if child.type == "text" and not linked:
            ref = bare_asset(children, index)
            out += media_tokens(ref, False) if ref else text_tokens(child.content) or [child]
        else:
            out.append(child)
    if anchor is not None:
        del out[anchor]
    return out


def block_tokens(tokens: list[Token]) -> list[Token]:
    out: list[Token] = []
    for token in tokens:
        if token.type == "html_block":
            out += block_tokens(html_tokens(token.content))
            continue
        if token.children:
            token.children = inline_tokens(token.children)
        out.append(token)
    return out


def parse(body: str) -> Markdown:
    return LinkedMarkdown(Emoji.replace(body), hyperlinks=True)


def image_refs(body: str) -> list[ImageRef]:
    return [child.meta["ref"] for token in block_tokens(parse(body).parsed) if token.type == "inline"
            for child in token.children if child.type == "media"]


def loaded(child: Token, images: dict[str, dict]) -> bool:
    return child.type == "media" and bool(images.get(child.meta["ref"].uuid))


def media_block(marker: Token, images: dict[str, dict], level: int) -> Token:
    ref = marker.meta["ref"]
    return Token("media", "", 0, level=level, block=True, meta={"ref": ref, "image": images[ref.uuid]})


def split_paragraph(opener: Token, inline: Token, closer: Token, images: dict[str, dict]) -> list[Token]:
    pieces: list[tuple[list[Token], list[Token]]] = [([], [])]
    open_tags: list[Token] = []
    for child in inline.children:
        content, markers = pieces[-1]
        if child.type == "media":
            if loaded(child, images):
                markers.append(child)
        elif child.type in BREAKS and markers:
            content += [Token(tag.type.replace("_open", "_close"), tag.tag, -1) for tag in reversed(open_tags)]
            pieces.append(([tag.copy() for tag in open_tags], []))
        else:
            content.append(child)
            if child.nesting > 0:
                open_tags.append(child)
            elif child.nesting < 0 and open_tags:
                open_tags.pop()
    out: list[Token] = []
    for content, markers in pieces:
        if any(child.nesting == 0 for child in content):
            out += [opener.copy(), Token("inline", "", 0, children=content, level=inline.level, block=True),
                    closer.copy()]
        out += [media_block(marker, images, opener.level) for marker in markers]
    return out


def place(tokens: list[Token], images: dict[str, dict]) -> list[Token]:
    out: list[Token] = []
    tables: list[list[Token]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token.type == "table_open":
            tables.append([])
        if token.type == "inline" and any(child.type == "media" for child in token.children or ()):
            opener, closer = out.pop(), tokens[index]
            index += 1
            if opener.type == "paragraph_open":
                out += split_paragraph(opener, token, closer, images)
                continue
            blocks = [media_block(child, images, opener.level) for child in token.children if loaded(child, images)]
            token.children = [child for child in token.children if child.type != "media"]
            out += [opener, token, closer]
            (tables[-1] if opener.type in CELLS else out).extend(blocks)
            continue
        out.append(token)
        if token.type == "table_close" and tables:
            out += tables.pop()
    return out


def body_view(body: str, images: dict[str, dict]) -> Markdown:
    whole = parse(body)
    whole.parsed = place(block_tokens(whole.parsed), images)
    return whole


def _login(item: dict | None) -> str:
    item = item or {}
    return str(item.get("login") or item.get("slug") or item.get("name") or "unknown")


class Reviewer(NamedTuple):
    name: str
    state: str
    at: str | None
    files: int
    note: str


def header(pr: dict, now: datetime | None) -> Panel:
    url = str(pr.get("url") or "")
    state = pr_state(pr)
    border = PR_STATE_COLORS.get(state, PR_STATE_COLORS["DRAFT"])[1]

    top = Text.assemble(("⇅ Pull request", "#9f8fef"), "  ")
    top.append(jira_view.pr_label(url), style=Style.parse(KEY) + open_link(url))
    keys = issue_keys(pr)
    if keys:
        top.append("   for ", style=MUTED)
        for i, key in enumerate(keys):
            top.append(", " if i else "", style=MUTED)
            top.append(key, style=Style.parse(KEY) + open_issue(key))

    meta = Text.assemble(pr_lozenge(state), "   ", ("@", MUTED), (_login(pr.get("author")), "bold"))
    meta.append(f"   {pr.get('headRefName', '?')} → {pr.get('baseRefName', '?')}", style=MUTED)
    updated = gh_ago(pr.get("updatedAt"), now)
    if updated:
        meta.append(f"   updated {updated}", style=MUTED)

    size = Text.assemble((f"+{pr.get('additions', 0)}", PASS), (f" −{pr.get('deletions', 0)}", FAIL),
                         (f"  {_count(int(pr.get('changedFiles') or 0), 'file', 'files')}", MUTED))
    size.append_text(checks_summary(pr.get("checks") or {}))
    review = REVIEW_TEXT.get(str(pr.get("reviewDecision") or ""))
    if review:
        size.append(f"  {review[0]}", style=review[1])
    if pr.get("mergeable") == "CONFLICTING":
        size.append("  ✕ merge conflict", style=f"bold {FAIL}")

    rows: list[RenderableType] = [top, Text(""), linkify(Text(str(pr.get("title") or ""), style="bold")),
                                  Text(""), meta, size]
    labels = [label.get("name") for label in pr.get("labels") or [] if label.get("name")]
    if labels:
        rows.append(Text("  ".join(f"#{name}" for name in labels), style=MUTED))
    rows.append(Text(url, style=Style(color=MUTED, underline=True) + open_link(url)))
    return Panel(Group(*rows), box=box.ROUNDED, border_style=border, padding=(0, 1))


def checks_summary(counts: dict) -> Text:
    out = Text()
    if counts.get("failed"):
        out.append(f"  ✕ {counts['failed']} failing", style=f"bold {FAIL}")
    if counts.get("pending"):
        out.append(f"  ● {counts['pending']} running", style=PENDING)
    if counts.get("passed") and not counts.get("failed") and not counts.get("pending"):
        out.append(f"  ✓ {counts['passed']} checks passed", style=PASS)
    return out


def checks(pr: dict) -> list[RenderableType]:
    rollup = pr.get("statusCheckRollup") or []
    if not rollup:
        return []
    marks = {"failed": ("✕", FAIL), "pending": ("●", PENDING)}
    rows = []
    for result in ("failed", "pending"):
        for check in rollup:
            if jira_view.check_result(check) != result:
                continue
            name = str(check.get("name") or check.get("context") or "check")
            workflow = check.get("workflowName")
            target = str(check.get("detailsUrl") or check.get("targetUrl") or "")
            line = Text(f"{marks[result][0]} ", style=marks[result][1])
            line.append(name, style=Style(bold=True) + (open_link(target) if target else Style()))
            if workflow and workflow != name:
                line.append(f"  {workflow}", style=MUTED)
            rows.append(line)
    passed = (pr.get("checks") or {}).get("passed", 0)
    if passed:
        rows.append(Text(f"✓ {_count(passed, 'check', 'checks')} passed", style=PASS))
    return [section("Checks", str(len(rollup))), *rows]


def opinions(pr: dict) -> dict[str, dict]:
    """The review that gives the state of each reviewer, as on GitHub: the last approval, change request or
    dismissal, else the last comment."""
    latest: dict[str, dict] = {}
    for item in pr.get("reviews") or []:
        login, state = _login(item.get("author")), item.get("state")
        if state in OPINIONS or (state == "COMMENTED" and (latest.get(login) or {}).get("state") not in OPINIONS):
            latest[login] = item
    return latest


def reviewers(pr: dict) -> list[Reviewer]:
    """One row for each reviewer, each person or team asked to review, and each code owner of the changed files.
    A code owner team counts as approved when one of its members approved."""
    names: dict[str, str] = {}  # GitHub logins and team slugs ignore case.

    def key(name: str) -> str:
        names.setdefault(name.lower(), name)
        return name.lower()

    reviews = {key(login): item for login, item in opinions(pr).items()}
    asked = {key(_login(item)) for item in pr.get("reviewRequests") or []}
    owned = {key(owner.lstrip("@")): len(paths) for owner, paths in (pr.get("code_owners") or {}).items()}
    members = {team.lstrip("@").lower(): {login.lower() for login in logins}
               for team, logins in (pr.get("team_members") or {}).items()}
    rows = []
    for name_key, name in names.items():
        review = reviews.get(name_key)
        by = next((login for login, item in reviews.items()
                   if item.get("state") == "APPROVED" and login in members.get(name_key, ())), None)
        if by:
            state, at, note = "APPROVED", reviews[by].get("submittedAt"), f"by @{names[by]}"
        elif name_key in asked:
            state, at = "PENDING", None
            note = f"asked again after {REVIEWER_STATES[review['state']][1]}" if review else ""
        elif review:
            state, at, note = str(review["state"]), review.get("submittedAt"), ""
        else:
            state, at, note = "NOT_ASKED", None, "GitHub asks when the PR is ready" if pr.get("isDraft") else ""
        rows.append(Reviewer(name, state, at, owned.get(name_key, 0), note))
    order = list(REVIEWER_STATES)
    return sorted(rows, key=lambda row: order.index(row.state))


def review_summary(pr: dict, rows: list[Reviewer]) -> Text | None:
    decision = str(pr.get("reviewDecision") or "")
    if decision == "APPROVED":
        return Text("✓ Nothing is missing: the approvals meet the review rules.", style=PASS)
    if decision == "CHANGES_REQUESTED":
        who = ", ".join(f"@{row.name}" for row in rows if row.state == "CHANGES_REQUESTED") or "a reviewer"
        return Text(f"✕ Blocked: {who} requested changes.", style=FAIL)
    if decision == "REVIEW_REQUIRED":
        owners = ", ".join(f"@{row.name}" for row in rows if row.files and row.state != "APPROVED")
        return Text(f"Missing: an approval.{f' Code owners without an approval: {owners}.' if owners else ''}",
                    style=PENDING)
    return None


def review_section(pr: dict, now: datetime | None) -> list[RenderableType]:
    rows = reviewers(pr)
    summary = review_summary(pr, rows)
    if not rows and not summary:
        return []
    out: list[RenderableType] = [section("Reviewers", str(len(rows)) if rows else "")]
    if rows:
        table = Table(box=None, show_header=False, padding=(0, 1), pad_edge=False, expand=True)
        for column in ({}, {"style": "bold"}, {}, {"style": MUTED}):
            table.add_column(no_wrap=True, **column)
        table.add_column(ratio=1, style=MUTED, overflow="fold")
        for row in rows:
            mark, label, color = REVIEWER_STATES[row.state]
            owner = f"code owner of {_count(row.files, 'file', 'files')}" if row.files else ""
            table.add_row(Text(mark, style=color), Text(f"@{row.name}"), Text(label, style=color),
                          Text(gh_ago(row.at, now)), Text(" · ".join(part for part in (owner, row.note) if part)))
        out.append(table)
    else:
        out.append(Text("Nobody reviewed it or is asked to review it.", style=f"italic {MUTED}"))
    if summary:
        out.append(summary)
    return out


def conversation(pr: dict, now: datetime | None) -> list[RenderableType]:
    shown, total = drawn_conversation(pr)
    if not total:
        return []
    extra = f"newest {len(shown)} of {total}" if total > len(shown) else str(total)
    out: list[RenderableType] = [section("Comments", extra)]
    for entry in shown:
        item = entry.item
        title = Text(_login(item.get("author")), style="bold default")
        if item.get("state") in REVIEWER_STATES:
            _, label, color = REVIEWER_STATES[item["state"]]
            title.append(f" {label}", style=color)
        title.append(f" {gh_ago(item.get('createdAt') or item.get('submittedAt'), now)}", style=MUTED)
        out.append(Panel(body_view(str(item.get("body") or ""), pr.get("images") or {}), title=title, title_align="left",
                         border_style=SUBTLE_BORDER, box=box.ROUNDED, padding=(0, 1)))
    return out


def commits(pr: dict, now: datetime | None) -> list[RenderableType]:
    items = pr.get("commits") or []
    if not items:
        return []
    table = Table(box=None, show_header=False, padding=(0, 1), pad_edge=False, expand=True)
    table.add_column(style=MUTED, no_wrap=True)
    table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    table.add_column(style=MUTED, no_wrap=True)
    for item in items[-COMMIT_LIMIT:]:
        authors = item.get("authors") or [{}]
        table.add_row(Text(str(item.get("oid") or "")[:7]), Text(str(item.get("messageHeadline") or "")),
                      Text(f"@{_login(authors[0])}  {gh_ago(item.get('committedDate'), now)}"))
    extra = f"last {COMMIT_LIMIT} of {len(items)}" if len(items) > COMMIT_LIMIT else str(len(items))
    return [section("Commits", extra), table]


def diff_files(diff: str) -> list[tuple[str, list[str]]]:
    files: list[tuple[str, list[str]]] = []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            files.append((line.rsplit(" b/", 1)[-1], []))
        elif files and not line.startswith(("index ", "--- ", "+++ ", "new file mode", "deleted file mode",
                                            "old mode", "new mode", "similarity index")):
            files[-1][1].append(line)
    return files


def file_diff(lines: list[str]) -> Text:
    out = Text(no_wrap=False, overflow="fold")
    old = new = 0
    for line in lines:
        hunk = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)", line)
        if hunk:
            old, new = int(hunk.group(1)), int(hunk.group(2))
            out.append(f"{'':>5} {line}\n", style=HUNK)
        elif line.startswith("+"):
            out.append(f"{new:>5} ", style=MUTED)
            out.append(f"{line}\n", style=ADDED)
            new += 1
        elif line.startswith("-"):
            out.append(f"{old:>5} ", style=MUTED)
            out.append(f"{line}\n", style=REMOVED)
            old += 1
        elif line.startswith(" ") or line == "":
            out.append(f"{new:>5} ", style=MUTED)
            out.append(f"{line}\n")
            old += 1
            new += 1
        else:
            out.append(f"{'':>5} {line}\n", style=MUTED)
    out.rstrip()
    return out


def files(pr: dict) -> list[RenderableType]:
    items = pr.get("files") or []
    if not items:
        return []
    table = Table(box=None, show_header=False, padding=(0, 1), pad_edge=False, expand=True)
    table.add_column(ratio=1, overflow="fold")
    table.add_column(justify="right", no_wrap=True)
    paths = [path for path, _ in diff_files(str(pr.get("diff") or ""))]
    for item in items:
        path = str(item.get("path") or "")
        style = Style()
        if path in paths:
            anchor = file_anchor(paths.index(path) + 1, len(paths))
            style = Style(meta={"@click": f"app.scroll_to_text({anchor!r})"})
        table.add_row(Text.assemble((path, style)),
                      Text.assemble((f"+{item.get('additions', 0)}", PASS), (f" −{item.get('deletions', 0)}", FAIL)))
    return [section("Files", str(len(items))), table]


def diff(pr: dict) -> list[RenderableType]:
    if pr.get("diff_error"):
        return [section("Diff"), Text(f"{pr['diff_error']} Press o to see the diff on GitHub.", style=FAIL)]
    parsed = diff_files(str(pr.get("diff") or ""))
    if not parsed:
        return []
    out: list[RenderableType] = [section("Diff", f"{pr.get('changedFiles', len(parsed))} files")]
    stop = Text(f"The diff stops at {DIFF_LINE_LIMIT} lines. Press o to see the rest on GitHub.",
                style=f"italic {MUTED}")
    left = DIFF_LINE_LIMIT
    for index, (path, lines) in enumerate(parsed, start=1):
        if left <= 0:
            return [*out, stop]
        out += [Text(""), Text.assemble((file_anchor(index, len(parsed)), MUTED), (path, "bold")),
                file_diff(lines[:left])]
        if len(lines) > left:
            return [*out, stop]
        left -= len(lines)
    return out


def render(pr: dict, now: datetime | None = None) -> Group:
    parts: list[RenderableType] = [header(pr, now)]
    reviewer_rows = review_section(pr, now)
    if reviewer_rows:
        parts += [Text(""), *reviewer_rows]
    parts += [Text(""), section("Description")]
    body = str(pr.get("body") or "")
    parts.append(body_view(body, pr.get("images") or {}) if body.strip()
                 else Text("No description.", style=f"italic {MUTED}"))
    for extra in (checks(pr), conversation(pr, now), commits(pr, now), files(pr), diff(pr)):
        if extra:
            parts += [Text(""), *extra]
    return Group(*parts)


def view(pr: dict | None, error: str | None, now: datetime | None = None) -> Group:
    parts: list[RenderableType] = [error_panel(error, "GitHub error")] if error else []
    if pr:
        parts.append(render(pr, now))
    return Group(*parts)
