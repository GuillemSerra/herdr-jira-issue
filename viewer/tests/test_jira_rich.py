import io
import re
import threading
import unittest
from datetime import datetime, timezone

try:
    import rich  # noqa: F401
except ImportError:
    rich = None

import jira_view
from tests import known_projects

jira_view.configure(jira_view.Settings(site="https://example.atlassian.net", email="me@example.com"))

if rich:
    from rich.console import Console

    import jira_rich


NOW = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)


def text(value, *marks):
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = list(marks)
    return node


def para(*nodes):
    return {"type": "paragraph", "content": list(nodes)}


def doc(*nodes):
    return {"type": "doc", "version": 1, "content": list(nodes)}


def status(name, category):
    return {"name": name, "statusCategory": {"key": category}}


def plain(renderable, width=80):
    console = Console(width=width, file=io.StringIO(), color_system=None, force_terminal=False)
    console.print(renderable)
    return "".join(line.rstrip() + "\n" for line in console.file.getvalue().splitlines())


def links(rendered):
    return [(rendered.plain[span.start:span.end], span.style.link) for span in rendered.spans
            if not isinstance(span.style, str) and span.style.link]


def issue(**fields):
    base = {"summary": "Cache the plan", "status": status("In Progress", "indeterminate"),
            "priority": {"name": "High"}, "assignee": {"displayName": "Sam Doe"},
            "issuetype": {"name": "Task"}, "updated": "2026-11-03T12:00:00.000+0000"}
    return {"key": "ACME-330", "fields": {**base, **fields}}


@unittest.skipUnless(rich, "Rich is not installed")
class InlineTest(unittest.TestCase):
    def test_marks_keep_the_text_and_code_gets_no_padding(self):
        rendered = jira_rich.inline([text("run "), text("make test", {"type": "code"}), text(" now")])
        self.assertEqual(rendered.plain, "run make test now")

    def test_link_mark(self):
        rendered = jira_rich.inline([text("the docs", {"type": "link", "attrs": {"href": "https://example.com"}})])
        self.assertEqual(links(rendered), [("the docs", "https://example.com")])

    def test_a_key_in_plain_text_is_a_link_when_its_project_is_one_of_the_users_projects(self):
        known_projects(self, "ACME", "DEMO")
        rendered = jira_rich.inline([text("See ACME-22 and DEMO-5. Not WIDG-4, STE-100 or a/ACME-9.")])
        self.assertEqual(links(rendered), [("ACME-22", "https://example.atlassian.net/browse/ACME-22"),
                                           ("DEMO-5", "https://example.atlassian.net/browse/DEMO-5")])

    def test_a_word_shaped_like_a_key_is_a_link_only_when_the_user_has_that_project(self):
        words = "UTF-8, SHA-256, ISO-8601 and HTTP-2"
        known_projects(self, "ACME")
        self.assertEqual(links(jira_rich.inline([text(words)])), [])
        known_projects(self, "UTF", "HTTP")
        self.assertEqual(links(jira_rich.inline([text(words)])),
                         [("UTF-8", "https://example.atlassian.net/browse/UTF-8"),
                          ("HTTP-2", "https://example.atlassian.net/browse/HTTP-2")])

    def test_a_key_of_a_project_with_an_underscore_is_a_link(self):
        known_projects(self, "MY_APP")
        rendered = jira_rich.inline([text("See MY_APP-12, not XMY_APP-3.")])
        self.assertEqual(links(rendered), [("MY_APP-12", "https://example.atlassian.net/browse/MY_APP-12")])

    def test_plain_urls_are_links_without_the_end_punctuation(self):
        rendered = jira_rich.inline([text("Open https://github.com/example-org/app/pull/17662.")])
        self.assertEqual(links(rendered), [("https://github.com/example-org/app/pull/17662",
                                            "https://github.com/example-org/app/pull/17662")])

    def test_inline_card_to_an_issue_shows_the_key(self):
        rendered = jira_rich.inline([{"type": "inlineCard",
                                      "attrs": {"url": "https://example.atlassian.net/browse/ACME-260"}}])
        self.assertEqual(rendered.plain, "ACME-260")

    def test_inline_card_to_another_site_shows_a_short_url(self):
        rendered = jira_rich.inline([{"type": "inlineCard", "attrs": {"url": "https://www.figma.com/design/abc/"}}])
        self.assertEqual(rendered.plain, "figma.com/design/abc")

    def test_a_text_color_that_rich_cannot_parse_shows_the_text_with_no_color(self):
        def colors(color):
            rendered = jira_rich.inline([text("hi", {"type": "textColor", "attrs": {"color": color}})])
            self.assertEqual(plain(rendered), "hi\n")
            return [span.style.color.triplet.hex for span in rendered.spans if span.style.color]

        for color in ("rebeccapurple-ish", 5, ["#ff0000"]):
            self.assertEqual(colors(color), [], color)
        self.assertEqual(colors("#ff0000"), ["#ff0000"])

    def test_mention_status_and_hard_break(self):
        rendered = jira_rich.inline([{"type": "mention", "attrs": {"text": "@Sam Doe"}}, {"type": "hardBreak"},
                                     {"type": "status", "attrs": {"text": "blocked", "color": "red"}}])
        self.assertEqual(rendered.plain, "@Sam Doe\n BLOCKED ")


@unittest.skipUnless(rich, "Rich is not installed")
class BlockTest(unittest.TestCase):
    def test_panel_takes_its_title_from_a_bold_first_paragraph(self):
        out = plain(jira_rich.block({"type": "panel", "attrs": {"panelType": "success"}, "content": [
            para(text("Acceptance Criteria", {"type": "strong"})), para(text("It works."))]}))
        self.assertIn("╭─ Acceptance Criteria ─", out)
        self.assertEqual(out.count("Acceptance Criteria"), 1)
        self.assertIn("│ It works.", out)

    def test_panel_takes_its_title_from_a_first_heading(self):
        out = plain(jira_rich.block({"type": "panel", "attrs": {"panelType": "info"}, "content": [
            {"type": "heading", "attrs": {"level": 3}, "content": [text("Description")]}, para(text("Body."))]}))
        self.assertIn("╭─ Description ─", out)

    def test_panel_without_a_title(self):
        out = plain(jira_rich.block({"type": "panel", "attrs": {"panelType": "warning"}, "content": [
            para(text("Do not ship on "), text("Friday", {"type": "strong"}))]}))
        self.assertIn("│ Do not ship on Friday", out)
        self.assertNotIn("╭─ ", out)

    def test_nested_lists(self):
        out = plain(jira_rich.block({"type": "bulletList", "content": [
            {"type": "listItem", "content": [para(text("first")), {"type": "orderedList", "attrs": {"order": 3},
                                                                   "content": [{"type": "listItem", "content": [
                                                                       para(text("nested"))]}]}]},
            {"type": "listItem", "content": [para(text("second"))]}]}))
        self.assertEqual(out, "• first\n  3. nested\n• second\n")

    def test_task_list(self):
        out = plain(jira_rich.block({"type": "taskList", "content": [
            {"type": "taskItem", "attrs": {"state": "DONE"}, "content": [text("done")]},
            {"type": "taskItem", "attrs": {"state": "TODO"}, "content": [text("todo")]}]}))
        self.assertEqual(out, "[x] done\n[ ] todo\n")

    def test_a_long_word_in_a_list_is_folded_and_not_cut(self):
        path = "src/domains/modules/components/Builder/cellEditors/FormulaCellEditor.tsx"
        out = plain(jira_rich.block({"type": "bulletList", "content": [
            {"type": "listItem", "content": [para(text(path, {"type": "code"}))]}]}), width=40)
        self.assertNotIn("…", out)
        self.assertEqual("".join(line[2:].rstrip() for line in out.splitlines()), path)

    def test_code_block_keeps_its_lines(self):
        out = plain(jira_rich.block({"type": "codeBlock", "attrs": {"language": "python"},
                                     "content": [text("print('hi')\nprint('bye')")]}))
        self.assertIn("print('hi')", out)
        self.assertIn("print('bye')", out)

    def test_table_with_a_header_row(self):
        out = plain(jira_rich.block({"type": "table", "content": [
            {"type": "tableRow", "content": [{"type": "tableHeader", "content": [para(text("Field"))]},
                                             {"type": "tableHeader", "content": [para(text("Value"))]}]},
            {"type": "tableRow", "content": [{"type": "tableCell", "content": [para(text("ttl"))]},
                                             {"type": "tableCell", "content": [para(text("60 | 120"))]}]}]}))
        self.assertRegex(out, r"│ Field +│ Value +│")
        self.assertRegex(out, r"│ ttl +│ 60 \| 120 +│")

    def test_expand_shows_its_title_and_content(self):
        out = plain(jira_rich.block({"type": "expand", "attrs": {"title": "AI agent context"},
                                     "content": [para(text("Touch only lib/cache.py."))]}))
        self.assertEqual(out, "▾ AI agent context\n  Touch only lib/cache.py.\n")

    def test_media_and_unknown_nodes(self):
        out = plain(jira_rich.block(doc({"type": "mediaSingle", "content": [{"type": "media"}]},
                                        {"type": "someFutureNode", "content": [para(text("kept text"))]})))
        self.assertIn("1 attachment", out)
        self.assertIn("kept text", out)


def nest(kinds, depth):
    node = para(text(f"level {depth}"))
    for level in reversed(range(depth)):
        kind = kinds[level % len(kinds)]
        if kind == "blockquote":
            node = {"type": kind, "content": [para(text(f"level {level}")), node]}
        else:
            node = {"type": kind, "content": [{"type": "listItem", "content": [para(text(f"level {level}")), node]}]}
    return doc(node)


@unittest.skipUnless(rich, "Rich is not installed")
class DeepNestingTest(unittest.TestCase):
    def draw(self, description, **fields):
        out = []
        page = issue(description=description, **fields)
        thread = threading.Thread(target=lambda: out.append(jira_rich.page(page, None, width=120, color=False)),
                                  daemon=True)
        thread.start()
        thread.join(1.0)
        self.assertTrue(out, "the page did not draw in 1 s")
        return out[0]

    def test_a_list_or_quote_nested_30_deep_draws_in_under_a_second_with_every_level_in_order(self):
        for kinds in (["bulletList"], ["orderedList"], ["blockquote"], ["bulletList", "blockquote"]):
            with self.subTest(kinds=kinds):
                page = self.draw(nest(kinds, 30))
                places = [re.search(rf"level {level}(?!\d)", page).start() for level in range(31)]
                self.assertEqual(places, sorted(places))

    def test_any_node_type_nested_500_deep_under_any_root_draws_in_under_a_second(self):
        chain = para(text("bottom"))
        for level in range(500):
            chain = {"type": ("layoutSection", "layoutColumn", "listItem", "nestedExpand")[level % 4],
                     "content": [chain]}
        for root in (doc(chain), chain):
            with self.subTest(root=root["type"]):
                self.assertIn("bottom", self.draw(root))
                self.assertIn("bottom", jira_view.render(issue(description=root)))

    def test_a_comment_whose_root_is_a_list_nested_16_deep_draws_in_under_a_second(self):
        body = nest(["bulletList"], 16)["content"][0]
        page = self.draw(doc(para(text("description"))), comment={"comments": [{"body": body}]})
        self.assertIn("level 16", page)

    def test_the_levels_below_the_cut_keep_their_depth_and_their_links(self):
        known_projects(self, "ACME")
        description = nest(["bulletList"], 12)
        deep = description["content"][0]
        for _ in range(10):
            deep = deep["content"][0]["content"][1]
        deep["content"][0]["content"][0] = para(text("see ACME-9"))
        page = self.draw(description)
        found = list(re.finditer(r"level \d+|see ACME-9", page))
        starts = [item.start() - page.rfind("\n", 0, item.start()) - 1 for item in found]
        self.assertEqual([item.group() for item in found][9:12], ["level 9", "see ACME-9", "level 11"])
        self.assertEqual(starts, sorted(starts), "a deeper level never starts left of the one above it")
        self.assertLess(starts[9], starts[10])
        self.assertIn("https://example.atlassian.net/browse/ACME-9",
                      jira_rich.page(issue(description=description), None, width=120))


@unittest.skipUnless(rich, "Rich is not installed")
class LozengeTest(unittest.TestCase):
    def style(self, rendered):
        return str(rendered.spans[0].style)

    def test_color_follows_the_status_category(self):
        self.assertIn("#1868db", self.style(jira_rich.status_lozenge(status("In Review", "indeterminate"))))
        self.assertIn("#1f845a", self.style(jira_rich.status_lozenge(status("Closed", "done"))))
        self.assertIn("#dddee1", self.style(jira_rich.status_lozenge(status("Open", "new"))))

    def test_blocked_is_red_in_any_category(self):
        self.assertIn("#c9372c", self.style(jira_rich.status_lozenge(status("Blocked", "indeterminate"))))

    def test_the_color_covers_only_the_label(self):
        rendered = jira_rich.status_lozenge(status("Closed", "done"))
        self.assertEqual(rendered.plain, " CLOSED ")
        self.assertEqual(rendered.style, "")


@unittest.skipUnless(rich, "Rich is not installed")
class AgoTest(unittest.TestCase):
    def test_units(self):
        self.assertEqual(jira_rich.ago("2026-11-04T11:59:30.000+0000", NOW), "just now")
        self.assertEqual(jira_rich.ago("2026-11-04T12:30:00.000+0100", NOW), "30 min ago")
        self.assertEqual(jira_rich.ago("2026-11-03T10:00:00.000+0000", NOW), "1 d ago")
        self.assertEqual(jira_rich.ago("2026-10-01T10:00:00.000+0000", NOW), "1 mo ago")

    def test_bad_stamp(self):
        self.assertEqual(jira_rich.ago(None, NOW), "")
        self.assertEqual(jira_rich.ago("yesterday", NOW), "yesterday")


def child(key, summary, state=("Open", "new"), assignee="Sam Doe", kind="Story"):
    return {"key": key, "fields": {"summary": summary, "status": status(*state), "issuetype": {"name": kind},
                                   "assignee": {"displayName": assignee} if assignee else None}}


def segment_of(renderable, needle, width=100):
    console = Console(width=width, file=io.StringIO(), color_system="truecolor", force_terminal=True)
    return next(seg for seg in console.render(renderable) if seg.text.strip() == needle)


@unittest.skipUnless(rich, "Rich is not installed")
class ChildrenTest(unittest.TestCase):
    def render(self, **page):
        return plain(jira_rich.render({**issue(), **page}, now=NOW), width=100)

    def test_each_child_shows_icon_key_summary_assignee_and_status_in_rank_order(self):
        out = self.render(children=[child("ACME-9", "Second by key", ("In Review", "indeterminate")),
                                    child("ACME-2", "First by key", assignee=None, kind="Bug")])
        self.assertIn("Child work items  2", out)
        self.assertRegex(out, r"■ +ACME-9 +Second by key +Sam Doe +IN REVIEW")
        self.assertRegex(out, r"● +ACME-2 +First by key +unassigned +OPEN")
        self.assertLess(out.index("ACME-9"), out.index("ACME-2"))

    def test_the_section_sits_after_development_and_before_sub_tasks(self):
        subtasks = [{"key": "ACME-5", "fields": {"summary": "sub", "status": status("Open", "new")}}]
        out = plain(jira_rich.render({**issue(subtasks=subtasks), "children": [child("ACME-9", "kid")]}, now=NOW))
        self.assertLess(out.index("Child work items"), out.index("Sub-tasks"))

    def test_progress_counts_the_done_children_and_gives_the_percent(self):
        out = self.render(children=[child("ACME-1", "a", ("Done", "done")), child("ACME-2", "b"),
                                    child("ACME-3", "c"), child("ACME-4", "d")])
        self.assertIn("1 of 4 done · 25% done", out)

    def test_a_done_child_is_struck_through_and_dim(self):
        page = {**issue(), "children": [child("ACME-1", "gone", ("Done", "done")), child("ACME-2", "live")]}
        rendered = jira_rich.render(page, now=NOW)
        done, open_ = segment_of(rendered, "ACME-1"), segment_of(rendered, "ACME-2")
        self.assertTrue(done.style.strike and done.style.dim)
        self.assertFalse(open_.style.strike)
        self.assertEqual(segment_of(rendered, "gone").style.color.name, jira_rich.MUTED)
        self.assertIsNone(segment_of(rendered, "live").style)

    def test_a_key_is_a_link_that_opens_the_child(self):
        rendered = segment_of(jira_rich.render({**issue(), "children": [child("ACME-9", "kid")]}, now=NOW), "ACME-9")
        self.assertEqual(rendered.style.meta["@click"], "app.open_issue('ACME-9')")

    def test_an_unknown_type_gets_a_neutral_icon(self):
        out = self.render(children=[child("ACME-9", "probe", kind="Spike")])
        self.assertRegex(out, r"■ +ACME-9 +probe")

    def test_the_count_has_a_plus_when_the_page_limit_cut_the_list(self):
        self.assertIn("Child work items  1+", self.render(children=[child("ACME-9", "kid")], children_more=True))
        self.assertIn("0 of the first 1 done", self.render(children=[child("ACME-9", "kid")], children_more=True))

    def test_a_long_summary_takes_one_line(self):
        out = plain(jira_rich.render({**issue(), "children": [child("ACME-9", "word " * 40)]}, now=NOW), width=60)
        self.assertEqual(sum(1 for line in out.splitlines() if "word" in line), 1)
        self.assertIn("…", out)

    def test_a_failed_search_shows_one_muted_line_under_the_title(self):
        out = self.render(children=[], children_error="Jira returned 500 for the child search.")
        self.assertRegex(out, r"Child work items [─ ]*\nJira returned 500 for the child search\.")

    def test_a_page_with_no_children_key_or_no_children_shows_no_section(self):
        self.assertNotIn("Child work items", self.render())
        self.assertNotIn("Child work items", self.render(children=[]))


@unittest.skipUnless(rich, "Rich is not installed")
class RenderTest(unittest.TestCase):
    def render(self, data, width=100):
        return plain(jira_rich.render(data, now=NOW), width=width)

    def test_header(self):
        out = self.render(issue(parent={"key": "ACME-7", "fields": {"summary": "Multi-workspace",
                                                                      "issuetype": {"name": "Epic"}}},
                                labels=["AI-generated"]))
        self.assertIn("✔ Task  ACME-330  in  ◆ Epic ACME-7 Multi-workspace", out)
        self.assertIn("Cache the plan", out)
        self.assertRegex(out, r" IN PROGRESS +▲ High +@Sam Doe +updated 1 d ago")
        self.assertIn("#AI-generated", out)
        self.assertIn("https://example.atlassian.net/browse/ACME-330", out)

    def test_unassigned(self):
        self.assertIn("@Unassigned", self.render(issue(assignee=None)))

    def test_subtasks_show_progress_and_put_blocked_first_and_done_last(self):
        subtasks = [{"key": f"ACME-{n}", "fields": {"summary": f"sub {n}", "status": status(name, category)}}
                    for n, (name, category) in enumerate([("Closed", "done"), ("In Review", "indeterminate"),
                                                          ("Open", "new"), ("Blocked", "indeterminate")], 1)]
        out = self.render(issue(subtasks=subtasks))
        self.assertIn("Sub-tasks  4", out)
        self.assertIn("1 of 4 done", out)
        order = [out.index(f"sub {n}") for n in (4, 2, 3, 1)]
        self.assertEqual(order, sorted(order))

    def test_a_long_subtask_summary_takes_one_line(self):
        long = "word " * 40
        out = self.render(issue(subtasks=[{"key": "ACME-9", "fields": {
            "summary": long, "status": status("Open", "new")}}]), width=60)
        self.assertEqual(sum(1 for line in out.splitlines() if "word" in line), 1)
        self.assertIn("…", out)

    def test_linked_issues_with_the_relation(self):
        out = self.render(issue(issuelinks=[
            {"type": {"inward": "is blocked by", "outward": "blocks"},
             "inwardIssue": {"key": "DOC-7348", "fields": {"summary": "Count", "status": status("Closed", "done")}}},
            {"type": {"inward": "relates to", "outward": "relates to"},
             "outwardIssue": {"key": "ACME-244", "fields": {"summary": "Old keys", "status": status("Open", "new")}}}]))
        self.assertIn("Linked issues  2", out)
        self.assertRegex(out, r"is blocked by +DOC-7348 +CLOSED +Count")
        self.assertRegex(out, r"relates to +ACME-244 +OPEN +Old keys")

    def test_description_label_is_left_out_when_a_titled_panel_starts_it(self):
        out = self.render(issue(description=doc({"type": "panel", "attrs": {"panelType": "info"}, "content": [
            para(text("Description", {"type": "strong"})), para(text("Body."))]})))
        self.assertEqual(out.count("Description"), 1)

    def test_description_label_with_plain_text(self):
        out = self.render(issue(description=doc(para(text("Body.")))))
        self.assertRegex(out, r"Description ─+")

    def test_no_description(self):
        self.assertIn("No description.", self.render(issue()))

    def test_newest_5_comments_first(self):
        comments = [{"author": {"displayName": f"Person {n}"}, "created": f"2026-11-0{n}T10:00:00.000+0000",
                     "body": doc(para(text(f"comment {n}")))} for n in range(1, 8)]
        out = self.render(issue(comment={"total": 7, "comments": comments}))
        self.assertIn("Comments  newest 5 of 7", out)
        self.assertNotIn("comment 2", out)
        order = [out.index(f"comment {n}") for n in range(7, 2, -1)]
        self.assertEqual(order, sorted(order))
        self.assertIn("Person 3 1 d ago · 2026-11-03 10:00", out)

    def test_page_shows_the_error_above_the_last_good_issue(self):
        out = jira_rich.page(issue(), "Jira returned 401.", width=80, color=False, now=NOW)
        self.assertLess(out.index("Jira returned 401."), out.index("Cache the plan"))

    def test_page_with_only_an_error(self):
        self.assertIn("No Jira token", jira_rich.page(None, "No Jira token.", width=80, color=False, now=NOW))


@unittest.skipUnless(rich, "Rich is not installed")
class ClickActionTest(unittest.TestCase):
    def setUp(self):
        known_projects(self, "ACME")

    def metas(self, rendered):
        return [(rendered.plain[span.start:span.end], span.style.meta.get("@click")) for span in rendered.spans
                if not isinstance(span.style, str) and span.style.meta.get("@click")]

    def test_an_issue_key_opens_the_issue_in_the_pane(self):
        self.assertEqual(self.metas(jira_rich.issue_key("ACME-22")), [("ACME-22", "app.open_issue('ACME-22')")])

    def test_a_key_in_plain_text_opens_the_issue_in_the_pane(self):
        rendered = jira_rich.inline([text("See ACME-22.")])
        self.assertEqual(self.metas(rendered), [("ACME-22", "app.open_issue('ACME-22')")])

    def test_a_url_opens_the_browser(self):
        rendered = jira_rich.inline([text("the docs", {"type": "link", "attrs": {"href": "https://example.com/a?b=1"}}),
                                     text(" and https://example.com/c")])
        self.assertEqual(self.metas(rendered), [("the docs", "app.open_link('https://example.com/a?b=1')"),
                                                ("https://example.com/c", "app.open_link('https://example.com/c')")])

    def test_a_link_of_another_scheme_is_text_with_no_link_and_no_click(self):
        for href in ("file:///System/Applications/Calculator.app", "vscode://file/etc/hosts", "ssh://host/",
                     "smb://203.0.113.9/share", "javascript:alert(1)"):
            rendered = jira_rich.inline([text("the docs", {"type": "link", "attrs": {"href": href}})])
            self.assertEqual(rendered.plain, "the docs")
            self.assertEqual(self.metas(rendered), [])
            self.assertEqual([span.style.link for span in rendered.spans if not isinstance(span.style, str)
                              and span.style.link], [])

    def test_a_link_to_an_issue_opens_it_in_the_pane(self):
        href = "https://example.atlassian.net/browse/ACME-9"
        rendered = jira_rich.inline([text("the epic", {"type": "link", "attrs": {"href": href}})])
        self.assertEqual(self.metas(rendered), [("the epic", "app.open_issue('ACME-9')")])

    def test_a_link_to_an_issue_of_another_site_opens_the_browser_and_shows_its_host(self):
        for url in ("https://vendor.atlassian.net/browse/ACME-9", "https://evil.example/browse/ACME-9"):
            with self.subTest(url=url):
                linked = jira_rich.inline([text("the epic", {"type": "link", "attrs": {"href": url}}),
                                           text(f" and {url}")])
                self.assertEqual(self.metas(linked), [("the epic", f"app.open_link({url!r})"),
                                                      (url, f"app.open_link({url!r})")])
                card = jira_rich.inline([{"type": "inlineCard", "attrs": {"url": url}}])
                self.assertEqual(self.metas(card), [(card.plain, f"app.open_link({url!r})")])
                self.assertIn(url.split("/")[2], card.plain)

    def test_the_host_of_the_site_is_compared_without_case(self):
        href = "https://EXAMPLE.Atlassian.net/browse/ACME-9"
        rendered = jira_rich.inline([text("the epic", {"type": "link", "attrs": {"href": href}})])
        self.assertEqual(self.metas(rendered), [("the epic", "app.open_issue('ACME-9')")])
        card = jira_rich.inline([{"type": "inlineCard", "attrs": {"url": href}}])
        self.assertEqual((card.plain, self.metas(card)), ("ACME-9", [("ACME-9", "app.open_issue('ACME-9')")]))

    def test_a_link_to_a_host_that_only_starts_or_ends_like_the_site_opens_the_browser(self):
        for url in ("https://example.atlassian.net.evil.example/browse/ACME-9",
                    "https://xexample.atlassian.net/browse/ACME-9",
                    "https://example.atlassian.net@evil.example/browse/ACME-9", "https://[bad/browse/ACME-9"):
            with self.subTest(url=url):
                rendered = jira_rich.inline([text("the epic", {"type": "link", "attrs": {"href": url}})])
                self.assertEqual(self.metas(rendered), [("the epic", f"app.open_link({url!r})")])
                card = jira_rich.inline([{"type": "inlineCard", "attrs": {"url": url}}])
                self.assertEqual(self.metas(card), [(card.plain, f"app.open_link({url!r})")])

    SITE = "https://example.atlassian.net"
    KEY_URLS = (
        (f"{SITE}/browse/ACME-483", "ACME-483"),
        (f"{SITE}/browse/acme-483?focusedCommentId=1", "ACME-483"),
        (f"{SITE}/browse/MY_APP-12", "MY_APP-12"),
        (f"{SITE}/browse/%41CME-9", "ACME-9"),
        (f"{SITE}/jira/software/projects/ACME/boards/1?selectedIssue=ACME-9", "ACME-9"),
        (f"{SITE}/jira/software/c/projects/ACME/boards/12?a=1&selectedIssue=acme-9&b=2", "ACME-9"),
        (f"{SITE}/jira/your-work", None),
        (f"{SITE}/browse/ACME", None),
        (f"{SITE}/browse/ACME-1%", None),
        (f"{SITE}/browse/%E0%A4%A", None),
        (f"{SITE}/jira/b?selectedIssue=%", None),
        (f"{SITE}/jira/b?selectedIssue=%E0%A4%A", None),
        (f"{SITE}/jira/your-work?next=/browse/ACME-9", None),
        ("https://other.atlassian.net/browse/ACME-483", None),
        ("https://example.atlassian.net.evil.com/browse/ACME-483", None),
    )

    def test_an_issue_url_of_the_site_gives_the_key_that_the_cmd_click_rule_gives(self):
        for url, key in self.KEY_URLS:
            with self.subTest(url=url):
                self.assertEqual(jira_rich.site_key(url), key)

    def test_a_board_link_and_a_link_with_a_lowercase_key_open_the_issue_in_the_pane(self):
        for url in (f"{self.SITE}/jira/software/c/projects/ACME/boards/12?selectedIssue=ACME-9",
                    f"{self.SITE}/browse/acme-9"):
            with self.subTest(url=url):
                rendered = jira_rich.inline([text("the issue", {"type": "link", "attrs": {"href": url}})])
                self.assertEqual(self.metas(rendered), [("the issue", "app.open_issue('ACME-9')")])
                card = jira_rich.inline([{"type": "inlineCard", "attrs": {"url": url}}])
                self.assertEqual((card.plain, self.metas(card)), ("ACME-9", [("ACME-9", "app.open_issue('ACME-9')")]))


BAD_NODES = {
    "date": para({"type": "date", "attrs": {"timestamp": "9" * 30}}),
    "status color": para({"type": "status", "attrs": {"text": "lozenge", "color": ["blue"]}}),
    "mention text": para(text("ping "), {"type": "mention", "attrs": {"text": 5}}),
    "link href": para(text("linked", {"type": "link", "attrs": {"href": 5}})),
    "text": para({"type": "text", "text": 5}),
    "heading level": {"type": "heading", "attrs": {"level": "two"}, "content": [text("heading")]},
    "list order": {"type": "orderedList", "attrs": {"order": "a"},
                   "content": [{"type": "listItem", "content": [para(text("item"))]}]},
    "panel type": {"type": "panel", "attrs": {"panelType": ["info"]}, "content": [para(text("panel"))]},
    "code language": {"type": "codeBlock", "attrs": {"language": ["python"]}, "content": [text("code")]},
    "node": "not a node",
}


@unittest.skipUnless(rich, "Rich is not installed")
class BadValueTest(unittest.TestCase):
    def test_a_bad_value_in_one_node_shows_that_node_as_text_and_the_rest_of_the_page(self):
        for name, node in BAD_NODES.items():
            description = doc(para(text("before")), node, para(text("after")))
            for draw in (lambda: jira_rich.page(issue(description=description), None, width=80, color=False),
                         lambda: jira_view.render(issue(description=description))):
                with self.subTest(name):
                    page = draw()
                    self.assertIn("before", page)
                    self.assertIn("after", page)
                    for word in ("lozenge", "ping", "linked", "heading", "item", "panel", "code"):
                        if word in str(node):
                            self.assertIn(word, page.lower())

    def test_a_date_out_of_range_shows_its_raw_value(self):
        for stamp in ("9" * 30, "-99999999999999999", "1e400"):
            description = doc(para(text("due "), {"type": "date", "attrs": {"timestamp": stamp}}))
            self.assertIn(f"due {stamp}", jira_rich.page(issue(description=description), None, width=80, color=False))
            self.assertIn(f"due {stamp}", jira_view.render(issue(description=description)))
        description = doc(para(text("due "), {"type": "date", "attrs": {"timestamp": "1767225600000"}}))
        self.assertIn("due 2026-01-01", jira_rich.page(issue(description=description), None, width=80, color=False))


@unittest.skipUnless(rich, "Rich is not installed")
class PrintOnceTest(unittest.TestCase):
    def test_prints_the_page_and_exits_0(self):
        out = io.StringIO()
        code = jira_rich.print_once("ACME-330", out=out, load=lambda key: issue(), width=80, color=False)
        self.assertEqual(code, 0)
        self.assertIn("Cache the plan", out.getvalue())

    def test_an_error_exits_1(self):
        def load(key):
            raise jira_view.JiraViewError("no_token", jira_view.missing_token_line())

        out = io.StringIO()
        self.assertEqual(jira_rich.print_once("ACME-330", out=out, load=load, width=80, color=False), 1)
        self.assertIn("No Jira token", out.getvalue())


class RichCommandTest(unittest.TestCase):
    def test_restarts_through_uv_without_the_python_pin_of_the_pane_folder(self):
        argv = jira_view.rich_command(["/r/viewer/jira-view", "ACME-1"], {}, which=lambda name: "/bin/uv")
        self.assertEqual(argv, ["/bin/uv", "run", "--quiet", "--no-project", "--no-config", "--with", "rich>=14,<15",
                                "--with", "textual>=8,<9", "python3", "/r/viewer/jira-view", "ACME-1"])

    def test_no_uv_gives_none(self):
        self.assertIsNone(jira_view.rich_command(["/r/viewer/jira-view"], {}, which=lambda name: None))

    def test_no_second_restart(self):
        environ = {jira_view.RICH_RESTART_ENV: "1"}
        self.assertIsNone(jira_view.rich_command(["/r/viewer/jira-view"], environ, which=lambda name: "/bin/uv"))


if __name__ == "__main__":
    unittest.main()
