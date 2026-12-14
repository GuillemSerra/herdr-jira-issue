import asyncio
import http.client
import io
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import textual  # noqa: F401
    import rich  # noqa: F401
except ImportError:
    textual = None

import jira_view
from tests import known_projects

jira_view.configure(jira_view.Settings(site="https://example.atlassian.net", email="me@example.com"))

if textual:
    import jira_rich
    import jira_tui
    from textual.geometry import Offset
    from textual.selection import Selection
    from textual.widgets import OptionList, Static

NOW = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)
TEN = datetime(2026, 11, 4, 10, 0).timestamp()  # 10:00 in the local time of the test.


def status(name, category):
    return {"name": name, "statusCategory": {"key": category}}


def issue(key, summary, **fields):
    return {"key": key, "fields": {"summary": summary, "status": status("In Progress", "indeterminate"),
                                   "issuetype": {"name": "Task"}, **fields}}


HOME = issue("ACME-330", "Cache the plan",
             parent={"key": "ACME-7", "fields": {"summary": "Multi-workspace", "issuetype": {"name": "Epic"}}},
             subtasks=[{"key": "ACME-331", "fields": {"summary": "Add the key", "status": status("Open", "new")}}],
             issuelinks=[{"type": {"inward": "is blocked by", "outward": "blocks"},
                          "inwardIssue": {"key": "DOC-9", "fields": {"summary": "Count",
                                                                     "status": status("Closed", "done")}}}])
OTHERS = {"ACME-331": issue("ACME-331", "Add the key"), "ACME-7": issue("ACME-7", "Multi-workspace"),
          "DOC-9": issue("DOC-9", "Count")}


class Loader:
    def __init__(self, issues):
        self.issues = dict(issues)
        self.calls = []

    def __call__(self, key):
        self.calls.append(key)
        return self.answer(key)

    def answer(self, key):
        value = self.issues[key]
        if isinstance(value, Exception):
            raise value
        return value


class HeldLoader(Loader):
    def __init__(self, issues):
        super().__init__(issues)
        self.waiting, self.release = threading.Event(), threading.Event()

    def __call__(self, key):
        self.calls.append(key)
        self.waiting.set()
        self.release.wait(5)
        return self.answer(key)

    async def wait(self):
        await asyncio.to_thread(self.waiting.wait, 5)


async def settle(app, pilot):
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


def make_app(loader, **kwargs):
    return jira_tui.JiraApp("ACME-330", load=loader, interval=kwargs.pop("interval", 7200), now=lambda: NOW,
                            clock=kwargs.pop("clock", lambda: TEN), **kwargs)


def shown(app):
    page = app.screen.query_one("#page", Static)
    return "\n".join("".join(seg.text for seg in page.render_line(y)) for y in range(page.size.height))


@unittest.skipUnless(textual, "Textual is not installed")
class JiraAppTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        known_projects(self, "ACME", "DOC")

    async def test_uses_the_terminal_colors(self):
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertTrue(app.native_ansi_color)

    async def test_shows_the_home_issue(self):
        loader = Loader({"ACME-330": HOME, **OTHERS})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-330")
            self.assertIn("Cache the plan", app.page_text())
            self.assertIn("ACME-330", app.status_text())
            self.assertIn("10:00", app.status_text())

    async def test_open_an_issue_then_go_back(self):
        loader = Loader({"ACME-330": HOME, **OTHERS})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action("open_issue('ACME-331')")
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-331")
            self.assertIn("Add the key", app.page_text())
            self.assertIn("ACME-330 › ACME-331", app.status_text())
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-330")
            self.assertIn("Cache the plan", app.page_text())

    async def test_back_on_the_home_issue_stays(self):
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-330")

    async def test_opening_the_current_issue_again_adds_no_step(self):
        loader = Loader({"ACME-330": HOME, **OTHERS})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action("open_issue('ACME-330')")
            await settle(app, pilot)
            self.assertEqual(app.trail, ["ACME-330"])

    async def test_a_key_of_a_project_with_an_underscore_opens(self):
        loader = Loader({"ACME-330": HOME, "MY_APP-12": issue("MY_APP-12", "Underscore")})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action("open_issue('MY_APP-12')")
            await settle(app, pilot)
            self.assertEqual(app.trail, ["ACME-330", "MY_APP-12"])
            self.assertIn("Underscore", app.page_text())

    async def test_a_ref_that_is_not_a_key_or_a_pr_link_opens_nothing(self):
        loader, prs = Loader({"ACME-330": HOME}), Loader({})
        app = make_app(loader, load_pr=prs)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            for ref in ("../../../../../x/serverInfo", "ACME-1/../../x", "acme-1", "https://github.com/../web/pull/7",
                        "https://github.com/acme/../pull/7", "https://github.com/acme/web/pull/7/../../8"):
                await app.run_action(f"open_issue({ref!r})")
                await app.run_action(f"open_pr({ref!r})")
                await settle(app, pilot)
            self.assertEqual((app.trail, loader.calls, prs.calls), (["ACME-330"], ["ACME-330"], []))

    async def test_going_back_uses_the_loaded_issue(self):
        loader = Loader({"ACME-330": HOME, **OTHERS})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action("open_issue('ACME-331')")
            await settle(app, pilot)
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertEqual(loader.calls, ["ACME-330", "ACME-331"])

    async def test_refresh_fetches_the_current_issue_again(self):
        loader = Loader({"ACME-330": HOME})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("r")
            await settle(app, pilot)
            self.assertEqual(loader.calls, ["ACME-330", "ACME-330"])

    async def test_an_error_keeps_the_last_good_page_and_shows_the_error(self):
        loader = Loader({"ACME-330": HOME})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            loader.issues["ACME-330"] = jira_view.JiraViewError("token_expired", "Jira returned 401.")
            await pilot.press("r")
            await settle(app, pilot)
            text = app.page_text()
            self.assertIn("Jira returned 401.", text)
            self.assertIn("Cache the plan", text)

    async def test_an_error_on_the_first_load_shows_the_error(self):
        app = make_app(Loader({"ACME-330": jira_view.JiraViewError("no_token", "No Jira token.")}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertIn("No Jira token.", app.page_text())

    async def test_a_load_that_fails_in_another_way_shows_an_error_and_the_pane_keeps_running(self):
        for error in (http.client.IncompleteRead(b""), AttributeError("'list' object has no attribute 'get'")):
            app = make_app(Loader({"ACME-330": error}))
            async with app.run_test(size=(100, 40)) as pilot:
                await settle(app, pilot)
                self.assertTrue(app.is_running)
                self.assertIn("ACME-330 did not load", app.page_text())

    async def test_a_jira_value_out_of_range_keeps_the_pane_running(self):
        date = {"type": "date", "attrs": {"timestamp": "9" * 30}}
        description = {"type": "doc", "content": [{"type": "paragraph", "content": [date]}]}
        app = make_app(Loader({"ACME-330": issue("ACME-330", "Cache the plan", description=description)}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertTrue(app.is_running)
            self.assertIn("9" * 30, app.page_text())

    async def test_go_to_lists_the_parent_subtasks_and_links_and_opens_the_choice(self):
        loader = Loader({"ACME-330": HOME, **OTHERS})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await settle(app, pilot)
            options = app.screen.query_one(OptionList)
            keys = [options.get_option_at_index(index).id for index in range(options.option_count)]
            self.assertEqual(keys, ["ACME-7", "ACME-331", "DOC-9"])
            await pilot.press("down", "enter")
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-331")

    async def test_go_to_lists_the_children_after_the_sub_tasks_and_before_the_links(self):
        page = {**HOME, "children": [{"key": "ACME-340", "fields": {"summary": "Kid", "status": status("Open", "new")}},
                                     {"key": "ACME-331", "fields": {"summary": "Sub as child"}}]}
        app = make_app(Loader({"ACME-330": page, **OTHERS}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await settle(app, pilot)
            options = app.screen.query_one(OptionList)
            keys = [options.get_option_at_index(index).id for index in range(options.option_count)]
            self.assertEqual(keys, ["ACME-7", "ACME-331", "ACME-340", "DOC-9"])
            self.assertIn("child", options.get_option_at_index(2).prompt.plain)

    async def test_go_to_works_for_a_saved_page_with_no_children_key(self):
        self.assertEqual([ref for ref, _ in jira_tui.related(HOME)], ["ACME-7", "ACME-331", "DOC-9"])

    async def test_go_to_with_nothing_to_go_to_names_the_children(self):
        app = make_app(Loader({"ACME-330": issue("ACME-330", "Alone")}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            with unittest.mock.patch.object(app, "notify") as notify:
                await pilot.press("g")
                await settle(app, pilot)
            self.assertIn("child work items", notify.call_args.args[0])

    async def test_a_child_opens_from_its_key_and_backspace_walks_the_trail_back_through_a_refetch(self):
        epic = {**issue("ACME-7", "Multi-workspace"),
                "children": [{"key": "ACME-330", "fields": {"summary": "Cache the plan"}},
                             {"key": "ACME-332", "fields": {"summary": "Second child",
                                                             "status": status("Open", "new"),
                                                             "issuetype": {"name": "Story"}}}]}
        loader = Loader({"ACME-330": HOME, "ACME-7": epic, "ACME-332": issue("ACME-332", "Second child")})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertIn("ACME-330", app.status_text())
            await pilot.press("g", "enter")
            await settle(app, pilot)
            self.assertEqual(app.status_text().split("  ·  ")[0], "ACME-330 › ACME-7")
            row, column = app.find_text("ACME-332")
            await pilot.click("#page", offset=(column + 1, row))
            await settle(app, pilot)
            self.assertEqual(app.status_text().split("  ·  ")[0], "ACME-330 › ACME-7 › ACME-332")
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertEqual(app.status_text().split("  ·  ")[0], "ACME-330 › ACME-7")
            await pilot.press("r")
            await settle(app, pilot)
            self.assertEqual(app.status_text().split("  ·  ")[0], "ACME-330 › ACME-7")
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertEqual(app.status_text().split("  ·  ")[0], "ACME-330")
            self.assertIn("Cache the plan", app.page_text())

    async def test_the_page_stays_visible_behind_the_go_to_list(self):
        from rich.console import Console
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await settle(app, pilot)
            box = app.screen.query_one(OptionList).region
            console = Console(width=100, height=40, file=io.StringIO(), color_system=None, record=True)
            console.print(app.screen._compositor.render_update(full=True, screen_stack=app._background_screens))
            rows = console.export_text().splitlines()
        outside = [row for y, row in enumerate(rows) if not box.y <= y < box.bottom]
        self.assertTrue(any("Cache the plan" in row for row in outside), "\n".join(rows))

    async def test_go_to_lists_an_issue_that_is_parent_and_link_one_time(self):
        link = {"type": {"inward": "is blocked by", "outward": "blocks"}, "outwardIssue": HOME["fields"]["parent"]}
        twice = {**HOME, "fields": {**HOME["fields"], "issuelinks": [link, *HOME["fields"]["issuelinks"], link]}}
        app = make_app(Loader({"ACME-330": twice, **OTHERS}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await settle(app, pilot)
            options = app.screen.query_one(OptionList)
            keys = [options.get_option_at_index(index).id for index in range(options.option_count)]
            self.assertEqual(keys, ["ACME-7", "ACME-331", "DOC-9"])
            self.assertTrue(app.is_running)

    async def test_go_to_shows_each_issue_on_one_line(self):
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(40, 20)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await settle(app, pilot)
            options = app.screen.query_one(OptionList)
            self.assertEqual(options.virtual_size.height, options.option_count)

    async def test_a_page_that_loads_while_go_to_is_open_shows_after_escape(self):
        loader = Loader({"ACME-330": HOME})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await pilot.pause()
            loader.issues["ACME-330"] = {**HOME, "fields": {**HOME["fields"], "summary": "Cache the plan twice"}}
            app.fetch("ACME-330")
            await settle(app, pilot)
            await pilot.press("escape")
            await pilot.pause()
            self.assertIn("Cache the plan twice", shown(app))

    async def test_go_to_closes_with_escape(self):
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("g")
            await settle(app, pilot)
            await pilot.press("escape")
            await settle(app, pilot)
            self.assertIsInstance(app.screen, jira_tui.JiraScreen)

    async def test_o_opens_the_current_issue_in_the_browser(self):
        opened = []
        app = make_app(Loader({"ACME-330": HOME}), browser=opened.append)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("o")
            await settle(app, pilot)
            self.assertEqual(opened, ["https://example.atlassian.net/browse/ACME-330"])

    async def test_open_link_action_opens_the_browser(self):
        opened = []
        app = make_app(Loader({"ACME-330": HOME}), browser=opened.append)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action("open_link('https://example.com/a?b=1')")
            self.assertEqual(opened, ["https://example.com/a?b=1"])

    async def test_open_link_runs_open_with_a_web_url_and_nothing_for_another_scheme(self):
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            with unittest.mock.patch("subprocess.run") as run, unittest.mock.patch("os.popen") as popen:
                for url in ("file:///System/Applications/Calculator.app", "vscode://file/etc/hosts", "ssh://h/"):
                    await app.run_action(f"open_link({url!r})")
                await app.run_action("open_link('https://example.com/a?b=1')")
            self.assertEqual([call.args[0] for call in run.call_args_list], [["open", "https://example.com/a?b=1"]])
            self.assertEqual(popen.call_args_list, [])

    async def test_a_click_on_an_issue_key_opens_it(self):
        loader = Loader({"ACME-330": HOME, **OTHERS})
        app = make_app(loader)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            row, column = app.find_text("ACME-331")
            await pilot.click("#page", offset=(column + 1, row))
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-331")

    async def test_review_opens_the_pr_in_the_pane_and_p_and_backspace_go_back_and_forth(self):
        url = "https://github.com/acme/web/pull/7"
        home = {**HOME, "pull_requests": [{"url": url, "number": 7, "title": "fix(ACME-330): cache",
                                           "state": "OPEN", "repository": {"name": "web"}}],
                "development": {"pullrequest": {"count": 1, "state": "OPEN"}}}
        pr = {"url": url, "number": 7, "title": "fix(ACME-330): cache", "state": "OPEN",
              "headRefName": "fix/ACME-330-cache", "baseRefName": "main", "body": "Why: speed."}
        prs = Loader({url: pr})
        app = make_app(Loader({"ACME-330": home}), load_pr=prs)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            row, column = app.find_text("▶ Review")
            await pilot.click("#page", offset=(column + 3, row))
            await settle(app, pilot)
            self.assertEqual(app.current, url)
            self.assertIn("Why: speed.", app.page_text())
            self.assertIn("ACME-330 › web#7", app.status_text())
            await pilot.press("p")
            await settle(app, pilot)
            self.assertEqual(app.trail, ["ACME-330"], "p on the PR goes back to its issue, not a new step")
            await pilot.press("p")
            await settle(app, pilot)
            self.assertEqual(app.current, url)
            self.assertEqual(prs.calls, [url], "the PR page is loaded one time")
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertEqual(app.current, "ACME-330")
            self.assertIn("Cache the plan", app.page_text())

    async def test_a_click_on_a_file_scrolls_to_its_diff(self):
        url = "https://github.com/acme/web/pull/7"
        body = "\n".join(f"+line {n}" for n in range(80))
        diff = f"diff --git a/a.ts b/a.ts\n@@ -0,0 +1 @@\n+first\ndiff --git a/b.ts b/b.ts\n@@ -0,0 +1,80 @@\n{body}"
        pr = {"url": url, "title": "x", "state": "OPEN", "diff": diff,
              "files": [{"path": "a.ts", "additions": 1}, {"path": "b.ts", "additions": 80}]}
        app = make_app(Loader({"ACME-330": HOME}), load_pr=Loader({url: pr}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action(f"open_pr({url!r})")
            await settle(app, pilot)
            row, column = app.find_text("b.ts")
            await pilot.click("#page", offset=(column + 1, row))
            await settle(app, pilot)
            anchor_row, _ = app.find_text("▍ 2/2 ")
            self.assertEqual(app.screen.query_one("#scroll").scroll_y, anchor_row)

    async def test_p_on_a_pr_page_goes_back_to_the_issue_before_it_whatever_keys_the_pr_names(self):
        url = "https://github.com/acme/web/pull/9"
        home = {**HOME, "pull_requests": [{"url": url, "number": 9, "title": "t", "state": "OPEN"}]}
        for title, branch in (("ACME-1 and ACME-330 shared fix", "acme-1-x"), ("Fix the cache", "fix/cache")):
            with self.subTest(title=title):
                pr = {"url": url, "number": 9, "title": title, "state": "OPEN", "headRefName": branch, "body": "x"}
                app = make_app(Loader({"ACME-330": home, "ACME-1": issue("ACME-1", "Other")}),
                               load_pr=Loader({url: pr}))
                async with app.run_test(size=(100, 40)) as pilot:
                    await settle(app, pilot)
                    await pilot.press("p")
                    await settle(app, pilot)
                    self.assertEqual(app.trail, ["ACME-330", url])
                    await pilot.press("p")
                    await settle(app, pilot)
                    self.assertEqual(app.trail, ["ACME-330"])
                    self.assertIn("Cache the plan", app.page_text())

    async def test_p_without_a_pr_says_so(self):
        app = make_app(Loader({"ACME-330": HOME}))
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await pilot.press("p")
            await settle(app, pilot)
            self.assertEqual(app.trail, ["ACME-330"])

    async def test_o_on_a_pr_page_opens_the_pr(self):
        url = "https://github.com/acme/web/pull/7"
        opened = []
        app = make_app(Loader({"ACME-330": HOME}), load_pr=Loader({url: {"url": url, "title": "x"}}),
                       browser=opened.append)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action(f"open_pr({url!r})")
            await settle(app, pilot)
            await pilot.press("o")
            self.assertEqual(opened, [url])

    async def test_a_pr_page_with_images_sends_each_image_one_time(self):
        url = "https://github.com/acme/web/pull/7"
        with tempfile.TemporaryDirectory() as folder:
            images = {}
            for n, uuid in enumerate(("a", "b"), start=1):
                path = Path(folder) / f"{uuid}.png"
                path.write_bytes(b"\x89PNG-" + uuid.encode())
                images[uuid] = {"path": str(path), "width": 8, "height": 18, "id": n, "cols": 1, "rows": 1}
            images["gone"] = {"path": f"{folder}/gone.png", "width": 8, "height": 18, "id": 3, "cols": 1, "rows": 1}
            pr = {"url": url, "title": "x", "state": "OPEN", "body": "text", "images": images}
            writes = []
            app = make_app(Loader({"ACME-330": HOME}), load_pr=Loader({url: pr}), write=writes.append)
            async with app.run_test(size=(100, 40)) as pilot:
                await settle(app, pilot)
                await app.run_action(f"open_pr({url!r})")
                await settle(app, pilot)
                self.assertEqual(len(writes), 2, "a missing file is skipped")
                self.assertTrue(all(w.startswith("\x1b_Ga=T,U=1,i=") and "q=2" in w for w in writes))
                await pilot.press("r")
                await settle(app, pilot)
                await pilot.press("backspace")
                await app.run_action(f"open_pr({url!r})")
                await settle(app, pilot)
                self.assertEqual(app.current, url)
                self.assertEqual(len(writes), 2, "a refresh or a second visit sends nothing")

    async def test_the_timer_refreshes(self):
        loader = Loader({"ACME-330": HOME})
        app = make_app(loader, interval=0.05)
        async with app.run_test(size=(100, 40)) as pilot:
            for _ in range(100):
                if len(loader.calls) >= 2:
                    break
                await pilot.pause(0.05)
            self.assertGreaterEqual(len(loader.calls), 2)


PR7, PR8 = "https://github.com/acme/web/pull/7", "https://github.com/acme/api/pull/8"
WITH_PRS = {**HOME, "pull_requests": [{"url": PR7, "number": 7, "title": "fix(ACME-330): seven", "state": "OPEN"},
                                      {"url": PR8, "number": 8, "title": "fix(ACME-330): eight", "state": "OPEN"}]}
PR_PAGES = {PR7: {"url": PR7, "title": "fix(ACME-330): seven", "state": "OPEN", "body": "Body of seven."},
            PR8: {"url": PR8, "title": "fix(ACME-330): eight", "state": "OPEN", "body": "Body of eight."}}


@unittest.skipUnless(textual, "Textual is not installed")
class BackgroundLoadTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_pr_pages_of_an_issue_load_one_at_a_time_in_page_order_without_a_change_on_screen(self):
        prs = HeldLoader(PR_PAGES)
        app = make_app(Loader({"ACME-330": WITH_PRS}), load_pr=prs)
        async with app.run_test(size=(100, 40)) as pilot:
            await prs.wait()
            await pilot.pause()
            await pilot.pause()
            self.assertEqual(prs.calls, [PR7], "one PR page loads at a time")
            self.assertEqual(app.status_text(), "ACME-330  ·  fetched 10:00")
            prs.release.set()
            await settle(app, pilot)
            self.assertEqual(prs.calls, [PR7, PR8])
            self.assertEqual(app.trail, ["ACME-330"])
            self.assertIn("Cache the plan", shown(app))
            await pilot.press("r")
            await settle(app, pilot)
            self.assertEqual(prs.calls, [PR7, PR8], "a loaded PR page does not load again")

    async def test_a_failed_background_pr_load_keeps_the_issue_page_and_the_pane(self):
        prs = Loader({PR7: http.client.IncompleteRead(b""), PR8: PR_PAGES[PR8]})
        app = make_app(Loader({"ACME-330": WITH_PRS}), load_pr=prs)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertTrue(app.is_running)
            self.assertIn("Cache the plan", shown(app))
            await app.run_action(f"open_pr({PR7!r})")
            await settle(app, pilot)
            self.assertIn("web#7 did not load", app.page_text())

    async def test_a_loaded_pr_page_shows_at_once_with_no_new_load(self):
        prs = Loader(PR_PAGES)
        app = make_app(Loader({"ACME-330": WITH_PRS}), load_pr=prs)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            await app.run_action(f"open_pr({PR7!r})")
            await pilot.pause()
            self.assertIn("Body of seven.", shown(app))
            await settle(app, pilot)
            self.assertEqual(prs.calls, [PR7, PR8])

    async def test_going_to_a_pr_page_that_loads_waits_for_that_load(self):
        prs = HeldLoader(PR_PAGES)
        app = make_app(Loader({"ACME-330": WITH_PRS}), load_pr=prs)
        async with app.run_test(size=(100, 40)) as pilot:
            await prs.wait()
            await app.run_action(f"open_pr({PR7!r})")
            await pilot.pause()
            self.assertIn("Loading web#7", shown(app))
            self.assertIn("loading…", app.status_text())
            prs.release.set()
            await settle(app, pilot)
            self.assertEqual(prs.calls, [PR7, PR8], "no second load of web#7")
            self.assertIn("Body of seven.", shown(app))

    async def test_a_page_older_than_a_minute_shows_at_once_and_loads_again(self):
        clock = [TEN]
        issues, prs = Loader({"ACME-330": WITH_PRS}), HeldLoader(PR_PAGES)
        prs.release.set()
        app = make_app(issues, load_pr=prs, clock=lambda: clock[0])
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            clock[0] += jira_tui.FRESH_SECONDS + 1
            prs.release.clear()
            await app.run_action(f"open_pr({PR7!r})")
            await pilot.pause()
            self.assertIn("Body of seven.", shown(app))
            self.assertIn("loading…", app.status_text())
            self.assertEqual(prs.calls, [PR7, PR8, PR7])
            prs.release.set()
            await settle(app, pilot)
            clock[0] += jira_tui.FRESH_SECONDS + 1
            await pilot.press("backspace")
            await pilot.pause()
            self.assertIn("Cache the plan", shown(app))
            await settle(app, pilot)
            self.assertEqual(issues.calls, ["ACME-330", "ACME-330"], "back loads an old page again")


@unittest.skipUnless(textual, "Textual is not installed")
class SavedPageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Path(self.dir.name) / "pages"
        known_projects(self)

    async def test_a_saved_page_links_the_keys_of_the_projects_in_its_issue_data_when_the_load_fails(self):
        note = {"type": "doc", "content": [{"type": "paragraph", "content": [
            {"type": "text", "text": "See ACME-2, EPIC-3, SUB-4, IN-5 and OUT-6. Not WIDG-7 or UTF-8."}]}]}
        saved = issue("ACME-1", "Cache the plan", description=note, parent={"key": "EPIC-1", "fields": {}},
                      subtasks=[{"key": "SUB-1", "fields": {}}],
                      issuelinks=[{"inwardIssue": {"key": "IN-1"}}, {"outwardIssue": {"key": "OUT-1"}}])
        jira_view.write_page(self.store, "ACME-1", TEN, saved)
        app = jira_tui.JiraApp("ACME-1", load=Loader({"ACME-1": jira_view.JiraViewError("network", "No Jira.")}),
                               now=lambda: NOW, clock=lambda: TEN, page_store=self.store)
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            page = app.screen.query_one("#page", Static)
            clicks = {seg.style.meta.get("@click") for y in range(page.size.height) for seg in page.render_line(y)
                      if seg.style}
            opened = {click[len("app.open_issue('"):-2] for click in clicks if str(click).startswith("app.open_issue")}
        self.assertTrue({"ACME-2", "EPIC-3", "SUB-4", "IN-5", "OUT-6"} <= opened, opened)
        self.assertFalse({"WIDG-7", "UTF-8"} & opened, opened)

    async def test_the_next_start_shows_the_saved_page_until_the_fresh_page_comes(self):
        first = make_app(Loader({"ACME-330": HOME}), page_store=self.store)
        async with first.run_test(size=(100, 40)) as pilot:
            await settle(first, pilot)
        fresh = issue("ACME-330", "Store the plan")
        loader = HeldLoader({"ACME-330": fresh})
        second = make_app(loader, page_store=self.store, clock=lambda: TEN + 3600)
        async with second.run_test(size=(100, 40)) as pilot:
            await loader.wait()
            await pilot.pause()
            self.assertIn("Cache the plan", shown(second))
            self.assertEqual(second.status_text(), "ACME-330  ·  saved 10:00  ·  loading…")
            loader.release.set()
            await settle(second, pilot)
            self.assertIn("Store the plan", shown(second))
            self.assertEqual(second.status_text(), "ACME-330  ·  fetched 11:00")
        self.assertEqual(jira_view.read_page(self.store, "ACME-330"), (TEN + 3600, fresh))

    async def test_a_failed_load_keeps_the_saved_page_and_shows_the_error(self):
        jira_view.write_page(self.store, "ACME-330", datetime(2026, 11, 3, 10, 0).timestamp(), HOME)
        app = make_app(Loader({"ACME-330": jira_view.JiraViewError("network", "Jira is not reachable.")}),
                       page_store=self.store)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            text = shown(app)
            self.assertIn("Jira is not reachable.", text)
            self.assertIn("Cache the plan", text)
            self.assertEqual(app.status_text(), "ACME-330  ·  saved Nov 3 10:00")

    async def test_a_page_that_does_not_draw_shows_an_error_and_a_later_pane_shows_the_fresh_page(self):
        draw = jira_rich.view

        def view(page, error, now):
            if ((page or {}).get("fields") or {}).get("summary") == "Broken page":
                raise RecursionError("maximum recursion depth exceeded")
            return draw(page, error, now)

        broken = issue("ACME-330", "Broken page")
        first = make_app(Loader({"ACME-330": broken}), page_store=self.store)
        with unittest.mock.patch.object(jira_rich, "view", view):
            async with first.run_test(size=(100, 40)) as pilot:
                await settle(first, pilot)
                self.assertTrue(first.is_running)
                self.assertIn("ACME-330 did not draw: RecursionError.", shown(first))
            self.assertIsNone(jira_view.read_page(self.store, "ACME-330"))
            jira_view.write_page(self.store, "ACME-330", TEN, broken)
            loader = HeldLoader({"ACME-330": issue("ACME-330", "Fixed page")})
            second = make_app(loader, page_store=self.store)
            async with second.run_test(size=(100, 40)) as pilot:
                await loader.wait()
                await pilot.pause()
                self.assertIn("ACME-330 did not draw: RecursionError.", shown(second))
                loader.release.set()
                await settle(second, pilot)
                self.assertTrue(second.is_running)
                self.assertIn("Fixed page", shown(second))

    async def test_without_a_page_store_the_app_saves_no_page(self):
        key = f"ZZ-{uuid.uuid4().int % 10**9}"
        app = jira_tui.JiraApp(key, load=Loader({key: issue(key, "Not saved")}), now=lambda: NOW)
        async with app.run_test(size=(100, 40)) as pilot:
            await settle(app, pilot)
            self.assertIn("Not saved", shown(app))
        self.assertIsNone(jira_view.read_page(jira_view.PAGE_STORE, key))

VA, VB = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ASSET = "https://github.com/user-attachments/assets/"
PR_URL = "https://github.com/acme/web/pull/7"


@unittest.skipUnless(textual, "Textual is not installed")
class VideoPlaybackTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.folder = Path(self.dir.name)
        self.frames = []
        for n in range(3):
            path = self.folder / f"{n}.png"
            path.write_bytes(b"\x89PNG-%d" % n)
            self.frames.append(path)
        self.writes, self.opened, self.cuts = [], [], []

    def entry(self, uuid, id_):
        return {"path": str(self.folder / "poster.png"), "width": 8, "height": 18, "id": id_, "cols": 1, "rows": 1,
                "video": str(self.folder / f"{uuid}.mp4")}

    def pr(self, body=None, **extra):
        body = body or f"First\n{ASSET}{VA}\n\nSecond\n{ASSET}{VB}"
        return {"url": PR_URL, "title": "x", "state": "OPEN", "body": body,
                "images": {VA: self.entry(VA, 5), VB: self.entry(VB, 6)}, **extra}

    def frames_of(self, image):
        self.cuts.append(image["video"])
        if self.no_ffmpeg:
            raise jira_view.JiraViewError("no_ffmpeg", "no ffmpeg")
        if self.failure:
            raise self.failure
        return self.frames

    no_ffmpeg = False
    failure = None

    async def open_page(self, pilot, app):
        await settle(app, pilot)
        await app.run_action(f"open_pr({PR_URL!r})")
        await settle(app, pilot)
        self.writes.clear()

    def app(self, pr):
        return make_app(Loader({"ACME-330": HOME}), load_pr=Loader({PR_URL: pr}), write=self.writes.append,
                        frames=self.frames_of, opener=self.opened.append, frame_interval=3600)

    def sent(self):
        return [w for w in self.writes if "a=T,U=1,i=5," in w]

    def payloads(self):
        import base64
        return [base64.b64decode(w.split(";", 1)[1].split("\x1b")[0]) for w in self.sent()]

    async def test_play_sends_the_frames_in_order_and_keeps_the_last_one(self):
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            app._step()
            app._step()
            app._step()
            self.assertEqual(self.payloads(), [b"\x89PNG-0", b"\x89PNG-1", b"\x89PNG-2"])
            self.assertTrue(app.player.done)
            await app.run_action(f"play_video({VA!r})")
            self.assertEqual(self.payloads()[-1], b"\x89PNG-0", "the next play starts at the first frame")

    async def test_pause_stops_the_writes_and_play_goes_on_from_the_same_frame(self):
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            self.assertEqual(len(self.sent()), 1)
            await app.run_action(f"play_video({VA!r})")
            app._step()
            self.assertEqual(len(self.sent()), 1, "a paused video writes nothing")
            await app.run_action(f"play_video({VA!r})")
            app._step()
            self.assertEqual(self.payloads(), [b"\x89PNG-0", b"\x89PNG-1"])
            self.assertEqual(self.cuts, [str(self.folder / f"{VA}.mp4")], "the frames are cut one time")

    async def test_the_v_key_plays_the_first_video_then_the_last_one_played(self):
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await pilot.press("v")
            await settle(app, pilot)
            self.assertEqual(app.player.uuid, VA)
            await app.run_action(f"play_video({VB!r})")
            await settle(app, pilot)
            self.assertEqual(app.player.uuid, VB, "one video plays at a time")
            await pilot.press("v")
            self.assertTrue(app.player.paused and app.player.uuid == VB)

    async def test_going_to_another_page_stops_the_writes_and_a_refresh_does_not(self):
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            await pilot.press("r")
            await settle(app, pilot)
            self.assertIsNotNone(app.player)
            (self.folder / "poster.png").write_bytes(b"\x89PNG-poster")
            await pilot.press("backspace")
            await settle(app, pilot)
            self.assertIsNone(app.player)
            self.assertEqual(self.payloads()[-1], b"\x89PNG-poster", "the page shows the poster again")
            before = len(self.writes)
            app._step()
            self.assertEqual(len(self.writes), before)

    async def test_the_frames_of_a_page_left_during_the_cut_do_not_play(self):
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            app._cut(PR_URL, VA, app.pages[PR_URL]["images"][VA], self.frames, None)
            self.assertIsNotNone(app.player)
            await pilot.press("backspace")
            app._cut(PR_URL, VA, app.pages[PR_URL]["images"][VA], self.frames, None)
            self.assertIsNone(app.player)

    async def test_the_poster_cells_keep_the_color_of_their_image_id_on_screen(self):
        from rich.color import ColorTriplet
        from textual.widgets import Static
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            page = app.screen.query_one("#page", Static)
            colors = {seg.style.color.triplet for y in range(page.size.height) for seg in page.render_line(y)
                      if "\U0010EEEE" in seg.text}
            self.assertEqual(colors, {ColorTriplet(0, 0, 5), ColorTriplet(0, 0, 6)})

    async def test_without_ffmpeg_the_opener_gets_the_video_file(self):
        self.no_ffmpeg = True
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            self.assertEqual(self.opened, [str(self.folder / f"{VA}.mp4")])
            self.assertEqual(self.sent(), [])

    def toasts(self, app):
        from textual.widgets._toast import Toast
        return [(content.plain, [str(span.style) for span in content.spans])
                for content in (Toast(notification).render() for notification in app._notifications)]

    async def test_a_failed_cut_shows_the_text_of_ffmpeg_as_text_in_the_toast(self):
        message = "ffmpeg could not cut a.mp4: Unsafe file name '[@click=app.quit]CLICK-ME[/]'"
        self.failure = jira_view.JiraViewError("ffmpeg_failed", message)
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            self.assertEqual(self.toasts(app), [(message, [])])

    async def test_any_failure_of_the_cut_shows_an_error_toast_and_the_pane_keeps_running(self):
        self.failure = OSError("No space left on device")
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            self.assertTrue(app.is_running)
            self.assertEqual(self.toasts(app), [("The video did not play: OSError.", [])])
            self.failure = None
            await app.run_action(f"play_video({VA!r})")
            await settle(app, pilot)
            self.assertEqual(app.player.uuid, VA, "a second play cuts again")

    async def test_open_video_calls_the_opener(self):
        app = self.app(self.pr())
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await app.run_action(f"open_video({VB!r})")
            self.assertEqual(self.opened, [str(self.folder / f"{VB}.mp4")])

    async def test_a_video_in_a_list_item_keeps_its_two_buttons_and_each_click_runs_its_action(self):
        app = self.app(self.pr(f"- First\n  {ASSET}{VA}\n- Second"))
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            self.assertLess(app.find_text("▶ Play")[0], app.find_text("Second")[0])
            row, column = app.find_text("Open in QuickTime")
            await pilot.click("#page", offset=(column + 1, row))
            await settle(app, pilot)
            self.assertEqual(self.opened, [str(self.folder / f"{VA}.mp4")])
            row, column = app.find_text("▶ Play")
            await pilot.click("#page", offset=(column + 1, row))
            await settle(app, pilot)
            self.assertEqual(app.player.uuid, VA)

    async def test_v_on_a_page_without_a_video_does_nothing(self):
        app = self.app({"url": PR_URL, "title": "x", "state": "OPEN", "body": "text", "images": {}})
        async with app.run_test(size=(100, 40)) as pilot:
            await self.open_page(pilot, app)
            await pilot.press("v")
            await settle(app, pilot)
            self.assertEqual((self.writes, self.cuts), ([], []))

    def talk(self, videos, **extra):
        comments = [{"author": {"login": f"u{n}"}, "createdAt": f"2026-11-0{n}T10:00:00Z",
                     "body": f"ok {n}" + (f"\n{ASSET}{videos[n]}" if n in videos else "")} for n in range(1, 8)]
        return self.pr("No video here.", comments=comments, **extra)

    async def press_v(self, pr):
        app = self.app(pr)
        async with app.run_test(size=(100, 60)) as pilot:
            await self.open_page(pilot, app)
            await pilot.press("v")
            await settle(app, pilot)
            return [Path(cut).stem for cut in self.cuts], app.player and app.player.uuid, self.toasts(app)

    async def test_v_says_that_the_page_has_no_video_when_only_a_comment_that_the_page_hides_holds_one(self):
        cut, playing, toasts = await self.press_v(self.talk({1: VA}))
        self.assertEqual((cut, playing, [text for text, _ in toasts]), ([], None, ["This page has no video."]))

    async def test_v_plays_the_video_that_the_page_draws_when_an_older_comment_hides_another(self):
        cut, playing, _ = await self.press_v(self.talk({1: VA, 7: VB}))
        self.assertEqual((cut, playing), ([VB], VB))

    async def test_v_plays_the_video_at_the_top_of_the_screen_not_the_oldest_one(self):
        cut, playing, _ = await self.press_v(self.talk({3: VA, 7: VB}))
        self.assertEqual((cut, playing), ([VB], VB))

    async def test_v_plays_the_video_of_the_description_before_the_video_of_a_comment(self):
        pr = self.talk({7: VB})
        pr["body"] = f"Demo\n{ASSET}{VA}"
        cut, playing, _ = await self.press_v(pr)
        self.assertEqual((cut, playing), ([VA], VA))

    async def test_v_plays_the_video_of_a_review_and_not_the_video_of_a_review_not_sent(self):
        review = {"author": {"login": "kim"}, "state": "COMMENTED", "submittedAt": "2026-11-09T10:00:00Z",
                  "body": f"Look\n{ASSET}{VB}"}
        pending = {"author": {"login": "me"}, "state": "PENDING", "submittedAt": "2026-11-10T10:00:00Z",
                   "body": f"Draft\n{ASSET}{VA}"}
        cut, playing, _ = await self.press_v(self.talk({}, reviews=[pending, review]))
        self.assertEqual((cut, playing), ([VB], VB))
        self.cuts.clear()
        cut, playing, toasts = await self.press_v(self.talk({}, reviews=[pending]))
        self.assertEqual((cut, playing, [text for text, _ in toasts]), ([], None, ["This page has no video."]))


@unittest.skipUnless(textual, "Textual is not installed")
class QuitTest(unittest.TestCase):
    def setUp(self):
        known_projects(self, "ACME", "DOC")

    def test_ctrl_q_quits_in_under_a_second_while_a_load_waits(self):
        loader = HeldLoader({"ACME-330": HOME})
        self.addCleanup(loader.release.set)
        app = make_app(loader)
        pressed = []

        async def quit_while_loading(pilot):
            await asyncio.to_thread(loader.waiting.wait, 5)
            pressed.append(time.monotonic())
            await pilot.press("ctrl+q")

        guard = threading.Timer(3, lambda: app.call_from_thread(app.exit))
        guard.start()
        app.run(headless=True, auto_pilot=quit_while_loading)
        quit_after = time.monotonic() - pressed[0]
        guard.cancel()
        self.assertLess(quit_after, 1)

    def test_ctrl_c_copies_a_selection_of_the_status_line_and_the_pane_stays_open(self):
        app = make_app(Loader({"ACME-330": HOME}))
        copied, running = [], []
        app.copy_to_clipboard = copied.append

        async def select_and_copy(pilot):
            await settle(app, pilot)
            line = app.screen.query_one("#status", Static)
            app.screen.selections = {line: Selection(Offset(0, 0), Offset(8, 0))}
            await pilot.press("ctrl+c")
            await pilot.pause(0.2)
            running.append(app.is_running)
            app.exit()

        app.run(headless=True, auto_pilot=select_and_copy)
        self.assertEqual(running, [True])
        self.assertEqual(copied, ["ACME-330"])


if __name__ == "__main__":
    unittest.main()
