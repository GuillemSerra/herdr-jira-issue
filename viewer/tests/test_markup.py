import io
import unittest
from datetime import datetime, timezone
from urllib.parse import urlsplit

try:
    import rich  # noqa: F401
except ImportError:
    rich = None

import jira_view

jira_view.configure(jira_view.Settings(site="https://example.atlassian.net", email="me@example.com"))

if rich:
    from rich.console import Console

    import jira_rich
    import pr_rich
    from tests.test_pr_rich import PR

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PAYLOAD = "[@click=app.quit]X[/] [link=file:///etc/hosts]Y[/link] [@click=app.screenshot('a','/tmp')]Z[/]"
APP_ACTIONS = {"app.open_issue", "app.open_link", "app.open_pr", "app.play_video", "app.open_video",
               "app.scroll_to_text"}


def tainted(value):
    """Every string of a Jira or GitHub answer, with the markup payload in its place. The ADF node types stay,
    so the document keeps its shape."""
    if isinstance(value, str):
        return PAYLOAD
    if isinstance(value, list):
        return [tainted(item) for item in value]
    if isinstance(value, dict):
        return {key: item if key == "type" and isinstance(item, str) else tainted(item) for key, item in value.items()}
    return value


def text(value):
    return {"type": "text", "text": value}


def para(*nodes):
    return {"type": "paragraph", "content": list(nodes)}


ISSUE = {"key": "ACME-330", "fields": {
    "summary": "s", "status": {"name": "To Do", "statusCategory": {"key": "new"}}, "priority": {"name": "High"},
    "assignee": {"displayName": "Sam"}, "issuetype": {"name": "Task"}, "labels": ["l"],
    "updated": "2026-11-03T12:00:00.000+0000",
    "parent": {"key": "ACME-7", "fields": {"summary": "p", "issuetype": {"name": "Epic"}}},
    "subtasks": [{"key": "ACME-331", "fields": {"summary": "s", "status": {"name": "Open"}}}],
    "issuelinks": [{"type": {"outward": "blocks", "inward": "is blocked by"},
                    "outwardIssue": {"key": "DOC-9", "fields": {"summary": "c", "status": {"name": "Done"}}}}],
    "description": {"type": "doc", "content": [
        para(text("t"), {"type": "mention", "attrs": {"text": "m"}}, {"type": "status", "attrs": {"text": "s"}},
             {"type": "emoji", "attrs": {"text": "e"}}, {"type": "inlineCard", "attrs": {"url": "https://x.com"}},
             {"type": "text", "text": "l", "marks": [{"type": "link", "attrs": {"href": "https://x.com"}}]}),
        {"type": "heading", "attrs": {"level": 2}, "content": [text("h")]},
        {"type": "panel", "attrs": {"panelType": "info"}, "content": [
            {"type": "heading", "content": [text("p")]}, para(text("b"))]},
        {"type": "expand", "attrs": {"title": "e"}, "content": [para(text("x"))]},
        {"type": "bulletList", "content": [{"type": "listItem", "content": [para(text("i"))]}]},
        {"type": "codeBlock", "attrs": {"language": "python"}, "content": [text("c")]},
        {"type": "table", "content": [
            {"type": "tableRow", "content": [{"type": "tableHeader", "content": [para(text("h"))]}]},
            {"type": "tableRow", "content": [{"type": "tableCell", "content": [para(text("c"))]}]}]},
        {"type": "blockCard", "attrs": {"url": "https://x.com"}}]},
    "comment": {"total": 1, "comments": [{"author": {"displayName": "Ann"}, "created": "2026-11-03T12:00:00.000+0000",
                                          "body": {"type": "doc", "content": [para(text("c"))]}}]}},
    "development": {"pullrequest": {"count": 1, "state": "OPEN", "lastUpdated": "2026-12-03T11:20:59.000+0100"}},
    "pull_requests": [{**PR, "repository": {"name": "web"}}] if rich else []}


def spans(renderable):
    console = Console(width=400, file=io.StringIO(), color_system="truecolor", force_terminal=True)
    return [(segment.text, segment.style.link, (segment.style.meta or {}).get("@click"))
            for segment in console.render(renderable) if segment.style]


@unittest.skipUnless(rich, "Rich is not installed")
class ExternalTextIsNotMarkupTest(unittest.TestCase):
    def assert_text_only(self, renderable):
        found = spans(renderable)
        clicks = {click for _, _, click in found if click is not None}
        foreign = [click for click in clicks if not isinstance(click, str) or click.split("(")[0] not in APP_ACTIONS]
        self.assertEqual(foreign, [])
        links = {link for _, link, _ in found if link}
        self.assertEqual([link for link in links if urlsplit(link).scheme not in ("http", "https")], [])
        plain = "".join(segment for segment, _, _ in found)
        self.assertIn("[@click=app.quit]X[/]", plain)

    def test_the_issue_page_draws_jira_text_as_text(self):
        self.assert_text_only(jira_rich.view(tainted(ISSUE), PAYLOAD, NOW))

    def test_the_pr_page_draws_github_text_as_text(self):
        pr = tainted(PR)
        pr["code_owners"], pr["team_members"] = {PAYLOAD: [PAYLOAD]}, {PAYLOAD: [PAYLOAD]}
        pr["reviews"] = [{**review, "state": state} for review, state in
                         zip(pr["reviews"], ("CHANGES_REQUESTED", "APPROVED", "COMMENTED"))]
        self.assert_text_only(pr_rich.view(pr, PAYLOAD, NOW))


if __name__ == "__main__":
    unittest.main()
