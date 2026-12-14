import base64
import http.client
import http.server
import inspect
import io
import json
import re
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import rich  # noqa: F401
except ImportError:
    rich = None

import jira_view
from tests import known_projects

jira_view.configure(jira_view.Settings(site="https://example.atlassian.net", email="me@example.com"))

if rich:
    from rich.console import Console
    from rich.traceback import Traceback

    import jira_rich
    import pr_rich

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def dev_value(summary):
    body = json.dumps({"cachedValue": {"errors": [], "summary": summary}, "isStale": True})
    return "{pullrequest={dataType=pullrequest, state=DRAFT, stateCount=1}, json=" + body + "}"


SUMMARY = {
    "pullrequest": {"overall": {"count": 1, "state": "DRAFT", "lastUpdated": "2026-12-03T11:20:59.000+0100"}},
    "build": {"overall": {"count": 16, "failedBuildCount": 2, "successfulBuildCount": 14}},
    "branch": {"overall": {"count": 0}},
    "deployment-environment": {"overall": {"count": 1, "topEnvironments": [{"title": "prod", "status": "DEPLOYED"}]}},
}


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_jira(fields_list, issue, projects=()):
    seen = []

    def urlopen(request, timeout):
        url = request if isinstance(request, str) else request.full_url
        seen.append(url)
        if url.endswith("/_edge/tenant_info"):
            return Response(json.dumps({"cloudId": "cid"}).encode())
        if url.endswith("/field"):
            if fields_list is None:
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return Response(json.dumps(fields_list).encode())
        if "/project/search?" in url:
            if projects is None:
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return Response(json.dumps({"values": [{"key": key} for key in projects], "isLast": True}).encode())
        return Response(json.dumps(issue).encode())

    return urlopen, seen


def issue_urls(seen):
    return [url for url in seen if "/issue/" in url]


DEV_FIELD = {"id": "customfield_10000",
             "schema": {"custom": "com.atlassian.jira.plugins.jira-development-integration-plugin:devsummarycf"}}


class ParseDevelopmentTest(unittest.TestCase):
    def test_keeps_the_overall_counts_of_each_category_with_items(self):
        dev = jira_view.parse_development(dev_value(SUMMARY))
        self.assertEqual(sorted(dev), ["build", "deployment-environment", "pullrequest"])
        self.assertEqual(dev["pullrequest"]["state"], "DRAFT")
        self.assertEqual(dev["build"]["failedBuildCount"], 2)

    def test_anything_else_gives_nothing(self):
        for raw in (None, "{}", "json={not json}", dev_value("nope"), 42):
            self.assertEqual(jira_view.parse_development(raw), {}, raw)


class FetchTest(unittest.TestCase):
    def setUp(self):
        jira_view._CLOUD_IDS.clear()
        jira_view._DEV_FIELDS.clear()
        jira_view._PROJECT_KEYS.clear()
        known_projects(self)

    def test_asks_for_the_development_field_of_the_site_and_parses_it(self):
        issue = {"key": "ACME-1", "fields": {"summary": "x", "customfield_10000": dev_value(SUMMARY)}}
        urlopen, seen = fake_jira([{"id": "summary", "schema": {}}, DEV_FIELD], issue)
        got = jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertIn("fields=" + jira_view.FIELDS + ",customfield_10000", issue_urls(seen)[-1])
        self.assertEqual(got["development"]["pullrequest"]["count"], 1)
        jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertEqual(sum(url.endswith("/field") for url in seen), 1, "the field id is cached")

    def test_a_failed_field_lookup_still_shows_the_issue_and_tries_again_later(self):
        urlopen, seen = fake_jira(None, {"key": "ACME-1", "fields": {"summary": "x"}})
        got = jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertEqual(got["development"], {})
        self.assertTrue(issue_urls(seen)[-1].endswith("fields=" + jira_view.FIELDS))
        jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertEqual(sum(url.endswith("/field") for url in seen), 2)

    def test_an_answer_that_is_not_an_issue_is_a_jira_error(self):
        for answer in ([], {"key": "ACME-1", "fields": [1]}):
            urlopen, _ = fake_jira([], answer)
            with self.assertRaises(jira_view.JiraViewError) as caught:
                jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
            self.assertEqual(caught.exception.code, "bad_response")

    def test_a_ref_that_is_not_a_key_reaches_no_url(self):
        urlopen, seen = fake_jira([], {"key": "ACME-1", "fields": {}})
        for ref in ("../../../../../x/serverInfo", "ACME-1/../../x", "ACME-1?fields=x", "ACME-1\n", ""):
            with self.assertRaises(jira_view.JiraViewError) as caught:
                jira_view.fetch(ref, token="t", urlopen=urlopen)
            self.assertEqual(caught.exception.code, "invalid_key")
        self.assertEqual(seen, [])

    def test_an_answer_that_stops_early_is_a_network_error(self):
        jira, _ = fake_jira([], {"key": "ACME-1", "fields": {}})

        class Cut(Response):
            def read(self, *args):
                raise http.client.IncompleteRead(b"")

        def urlopen(request, timeout):
            return Cut() if "/issue/" in getattr(request, "full_url", request) else jira(request, timeout)

        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertEqual(caught.exception.code, "network")


def kid(key):
    return {"key": key, "fields": {"summary": f"kid {key}", "status": {"name": "Open"}}}


def with_children(pages, issue, *, fail=None):
    """A fake Jira that answers the child search with `pages` (one answer per call) or the `fail` error."""
    jira, seen = fake_jira([], issue)
    queue = list(pages)

    def urlopen(request, timeout):
        url = request if isinstance(request, str) else request.full_url
        if "/search/jql?" not in url:
            return jira(request, timeout)
        seen.append(url)
        if fail:
            raise fail
        return Response(json.dumps(queue.pop(0)).encode()) if isinstance(queue[0], dict) else Response(queue.pop(0))

    return urlopen, seen


def searches(seen):
    return [url for url in seen if "/search/jql?" in url]


class FetchChildrenTest(unittest.TestCase):
    def setUp(self):
        jira_view._CLOUD_IDS.clear()
        jira_view._DEV_FIELDS.clear()
        jira_view._PROJECT_KEYS.clear()
        known_projects(self)

    def fetch(self, pages, fields=None, **kwargs):
        urlopen, seen = with_children(pages, {"key": "ACME-1", "fields": fields or {"summary": "x"}}, **kwargs)
        return jira_view.fetch("ACME-1", token="t", urlopen=urlopen), seen

    def test_asks_for_the_children_by_parent_in_rank_order_and_keeps_them_with_the_issue(self):
        got, seen = self.fetch([{"issues": [kid("ACME-5"), kid("ACME-3")], "isLast": True}])
        self.assertEqual([child["key"] for child in got["children"]], ["ACME-5", "ACME-3"])
        self.assertFalse(got["children_more"])
        self.assertNotIn("children_error", got)
        url = urllib.parse.unquote(searches(seen)[0])
        self.assertIn("jql=parent = ACME-1 ORDER BY rank", url)
        self.assertIn("fields=summary,status,issuetype,assignee&maxResults", url)
        self.assertIn("maxResults=100", url)

    def test_follows_the_page_token_until_the_last_page(self):
        got, seen = self.fetch([{"issues": [kid("ACME-2")], "isLast": False, "nextPageToken": "t/2 =="},
                                {"issues": [kid("ACME-3")], "isLast": True}])
        self.assertEqual([child["key"] for child in got["children"]], ["ACME-2", "ACME-3"])
        self.assertEqual(len(searches(seen)), 2)
        self.assertNotIn("nextPageToken", searches(seen)[0])
        self.assertIn("nextPageToken=t%2F2%20%3D%3D", searches(seen)[1])

    def test_stops_at_the_page_limit_and_says_the_list_is_cut(self):
        pages = [{"issues": [kid(f"ACME-{n}")], "isLast": False, "nextPageToken": f"p{n}"} for n in range(2, 12)]
        got, seen = self.fetch(pages)
        self.assertEqual(len(searches(seen)), jira_view.CHILD_PAGE_LIMIT)
        self.assertEqual(len(got["children"]), jira_view.CHILD_PAGE_LIMIT)
        self.assertTrue(got["children_more"])

    def test_leaves_out_the_children_that_are_sub_tasks_of_the_issue(self):
        got, _ = self.fetch([{"issues": [kid("ACME-2"), kid("ACME-3"), kid("ACME-4")], "isLast": True}],
                            fields={"summary": "x", "subtasks": [kid("ACME-3")]})
        self.assertEqual([child["key"] for child in got["children"]], ["ACME-2", "ACME-4"])
        self.assertEqual([sub["key"] for sub in got["fields"]["subtasks"]], ["ACME-3"])

    def test_the_children_lose_control_characters_and_their_projects_are_seen(self):
        item = {"key": "KIDS-7", "fields": {"summary": "bad\x1b[31m"}}
        got, _ = self.fetch([{"issues": [item], "isLast": True}])
        self.assertEqual(got["children"][0]["fields"]["summary"], "bad[31m")
        self.assertIn("KIDS", jira_view.PROJECTS)

    def test_a_failed_search_keeps_the_page_and_names_the_error(self):
        failures = [urllib.error.HTTPError("u", 500, "Boom", {}, None), urllib.error.URLError("down"),
                    http.client.IncompleteRead(b"")]
        for failure in failures:
            got, _ = self.fetch([{}], fail=failure)
            self.assertEqual(got["children"], [], failure)
            self.assertTrue(got["children_error"], failure)
            self.assertEqual(got["fields"]["summary"], "x")
        got, _ = self.fetch([{}], fail=urllib.error.HTTPError("u", 500, "Boom", {}, None))
        self.assertIn("500", got["children_error"])

    def test_an_answer_that_is_not_a_child_list_keeps_the_page(self):
        for answer in ({"nothing": 1}, {"issues": "x", "isLast": True}, b"not json", b"[]"):
            got, _ = self.fetch([answer])
            self.assertEqual(got["children"], [], answer)
            self.assertTrue(got["children_error"], answer)

    def test_a_401_on_the_issue_call_keeps_its_error(self):
        jira, _ = fake_jira([], {})

        def urlopen(request, timeout):
            if "/issue/" in getattr(request, "full_url", request):
                raise urllib.error.HTTPError("u", 401, "No", {}, None)
            return jira(request, timeout)

        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertEqual(caught.exception.code, "token_expired")

    def test_the_markdown_view_lists_the_children(self):
        got, _ = self.fetch([{"issues": [kid("ACME-2")], "isLast": False, "nextPageToken": "p"}] * 5)
        out = jira_view.render(got)
        self.assertIn("## Child work items (5+)", out)
        self.assertIn("- ACME-2 [Open] kid ACME-2", out)
        self.assertNotIn("Child work items", jira_view.render({"key": "ACME-1", "fields": {}}))

    def test_the_markdown_view_puts_the_children_before_the_sub_tasks_and_names_a_search_error(self):
        page = {"key": "ACME-1", "fields": {"subtasks": [kid("ACME-3")]}, "children": [kid("ACME-2")]}
        out = jira_view.render(page)
        self.assertLess(out.index("## Child work items"), out.index("## Sub-tasks"))
        out = jira_view.render({"key": "ACME-1", "fields": {}, "children": [], "children_error": "Jira returned 500."})
        self.assertIn("## Child work items\n\nJira returned 500.", out)

    def test_all_the_pages_of_the_child_search_share_one_time_limit(self):
        now = [0.0]
        timeouts = []

        def urlopen(request, timeout):
            timeouts.append(timeout)
            now[0] += 8
            return Response(json.dumps({"issues": [kid(f"ACME-{len(timeouts)}")], "isLast": False,
                                        "nextPageToken": "p"}).encode())

        with self.assertRaises(TimeoutError):
            jira_view.child_search("ACME-1", "https://api", {}, urlopen, clock=lambda: now[0])
        self.assertEqual(timeouts, [jira_view.CHILD_TIME_LIMIT, jira_view.CHILD_TIME_LIMIT - 8,
                                    jira_view.CHILD_TIME_LIMIT - 16])


class ProjectSearch:
    def __init__(self, pages, *, clock=None, step=0.0):
        self.pages, self.clock, self.step = pages, clock, step
        self.jira, self.seen = fake_jira([], PROJECT_ISSUE)
        self.asked: list[tuple[str, float, dict]] = []

    def __call__(self, request, timeout):
        url = request if isinstance(request, str) else request.full_url
        if "/project/search?" not in url:
            return self.jira(request, timeout)
        self.asked.append((url, timeout, dict(request.header_items())))
        if self.clock:
            self.clock.now += self.step
        page = self.pages[min(len(self.asked), len(self.pages)) - 1]
        if isinstance(page, Exception):
            raise page
        return Response(json.dumps(page).encode())


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


PROJECT_ISSUE = {"key": "ACME-1", "fields": {
    "summary": "x", "parent": {"key": "EPIC-1"}, "subtasks": [{"key": "SUB-1"}],
    "issuelinks": [{"inwardIssue": {"key": "IN-1"}}, {"outwardIssue": {"key": "OUT-1"}}]}}
PROJECT_TEXT = "ACME-2 EPIC-2 SUB-2 IN-2 OUT-2 WIDG-2 UTF-8 SHA-256 ISO-8601 HTTP-2"
ISSUE_DATA_KEYS = ["ACME-2", "EPIC-2", "SUB-2", "IN-2", "OUT-2"]


def last_page(*keys):
    return {"values": [{"key": key} for key in keys], "isLast": True}


@unittest.skipUnless(rich, "Rich is not installed")
class ProjectsTest(unittest.TestCase):
    def setUp(self):
        jira_view._CLOUD_IDS.clear()
        jira_view._DEV_FIELDS.clear()
        jira_view._PROJECT_KEYS.clear()
        known_projects(self)

    def linked(self, value=PROJECT_TEXT):
        rendered = jira_rich.inline([{"type": "text", "text": value}])
        return [rendered.plain[span.start:span.end] for span in rendered.spans
                if not isinstance(span.style, str) and str(span.style.meta.get("@click")).startswith("app.open_issue")]

    def test_a_key_is_a_link_when_its_project_is_one_of_the_users_jira_projects(self):
        jira = ProjectSearch([last_page("WIDG", "x/../y", "ACME\x1b")])
        jira_view.fetch("ACME-1", token="t", urlopen=jira)
        self.assertEqual(self.linked(), [*ISSUE_DATA_KEYS, "WIDG-2"])
        [(url, _, headers)] = jira.asked
        self.assertEqual(url, "https://api.atlassian.com/ex/jira/cid/rest/api/3/project/search"
                              "?maxResults=100&startAt=0")
        self.assertEqual(headers["Authorization"], "Basic " + base64.b64encode(b"me@example.com:t").decode())
        jira_view.fetch("ACME-1", token="t", urlopen=jira)
        self.assertEqual(len(jira.asked), 1, "Jira is asked once per process")

    def test_a_word_shaped_like_a_key_stays_text_unless_the_user_has_that_project(self):
        jira_view.fetch("ACME-1", token="t", urlopen=ProjectSearch([last_page("WIDG")]))
        self.assertEqual(self.linked("UTF-8, SHA-256, ISO-8601 and HTTP-2"), [])
        jira_view._PROJECT_KEYS.clear()
        jira_view.fetch("ACME-1", token="t", urlopen=ProjectSearch([last_page("UTF", "ISO")]))
        self.assertEqual(self.linked("UTF-8, SHA-256, ISO-8601 and HTTP-2"), ["UTF-8", "ISO-8601"])

    def test_the_pr_page_finds_the_keys_of_its_title_and_branch_by_the_same_rule(self):
        jira_view.fetch("ACME-1", token="t", urlopen=ProjectSearch([last_page("WIDG")]))
        pr = {"title": "fix(WIDG-3): use UTF-8 for EPIC-4", "headRefName": "fix/sha-256-acme-5"}
        self.assertEqual(pr_rich.issue_keys(pr), ["WIDG-3", "EPIC-4", "ACME-5"])

    def test_jira_is_asked_page_by_page_until_the_last_page_and_at_most_ten_pages(self):
        more = {"values": [{"key": "WIDG"}], "isLast": False}
        jira = ProjectSearch([more, last_page("GADG")])
        jira_view.fetch("ACME-1", token="t", urlopen=jira)
        self.assertEqual([url.rsplit("startAt=", 1)[1] for url, _, _ in jira.asked], ["0", "1"])
        self.assertEqual(self.linked("WIDG-1 GADG-1"), ["WIDG-1", "GADG-1"])
        jira_view._PROJECT_KEYS.clear()
        endless = ProjectSearch([more])
        jira_view.fetch("ACME-1", token="t", urlopen=endless)
        self.assertEqual(len(endless.asked), jira_view.PROJECT_PAGE_LIMIT)

    def test_a_failed_lookup_shows_the_page_with_the_projects_of_its_issue_data_and_is_not_asked_again(self):
        for failure in (urllib.error.HTTPError("u", 403, "Forbidden", {}, None), TimeoutError("timed out"),
                        urllib.error.URLError("refused"), {"values": "not a list"}, ["not", "a", "page"]):
            with self.subTest(failure=failure):
                known_projects(self)
                jira_view._PROJECT_KEYS.clear()
                jira = ProjectSearch([failure])
                issue = jira_view.fetch("ACME-1", token="t", urlopen=jira)
                self.assertEqual(issue["fields"]["summary"], "x")
                self.assertEqual(self.linked(), ISSUE_DATA_KEYS)
                jira_view.fetch("ACME-1", token="t", urlopen=jira)
                self.assertEqual(len(jira.asked), 1, "a failed lookup does not delay the next load")

    def test_issue_data_of_another_shape_gives_the_projects_that_it_can(self):
        for fields in ({"parent": "EPIC-1", "subtasks": {"key": "SUB-1"}, "issuelinks": "IN-1"},
                       {"parent": None, "subtasks": [None, "SUB-1", {"key": 7}],
                        "issuelinks": [None, {"inwardIssue": 3}]},
                       {"parent": {"key": "EPIC-1"}, "subtasks": None, "issuelinks": [{"outwardIssue": {"key": "x"}}]}):
            with self.subTest(fields=fields):
                self.assertLessEqual(jira_view.seen_projects({"key": "ACME-1", "fields": fields}), {"ACME", "EPIC"})
        self.assertEqual(jira_view.seen_projects({"key": "ACME-1", "fields": [1]}), {"ACME"})
        self.assertEqual(jira_view.seen_projects({"url": "https://github.com/acme/web/pull/7"}), set())

    def test_a_slow_lookup_stops_at_its_time_limit_one_time_and_keeps_the_keys_that_it_read(self):
        clock = Clock()
        jira = ProjectSearch([{"values": [{"key": "WIDG"}], "isLast": False}], clock=clock, step=2.0)
        self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock),
                         frozenset({"WIDG"}))
        timeouts = [timeout for _, timeout, _ in jira.asked]
        self.assertEqual(timeouts, [jira_view.PROJECT_TIME_LIMIT, jira_view.PROJECT_TIME_LIMIT - 2,
                                    jira_view.PROJECT_TIME_LIMIT - 4])
        self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock),
                         frozenset({"WIDG"}))
        self.assertEqual(len(jira.asked), 3, "the next load does not wait for the lookup again")

    def test_the_keys_of_the_pages_read_before_a_failure_stay_and_the_search_runs_again_after_a_refresh(self):
        pages = [{"values": [{"key": f"P{page}"}], "isLast": False} for page in range(6)]
        for failure in (TimeoutError("timed out"), urllib.error.URLError("refused")):
            with self.subTest(failure=failure):
                jira_view._PROJECT_KEYS.clear()
                clock = Clock()
                jira = ProjectSearch([*pages, failure], clock=clock, step=0.5)
                partial = frozenset(f"P{page}" for page in range(6))
                self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock), partial)
                self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock), partial)
                self.assertEqual(len(jira.asked), 7, "the next load does not wait for the search again")
                clock.now += jira_view.DEFAULT_INTERVAL
                jira.pages, jira.asked = [*pages, last_page("P6")], []
                self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock),
                                 partial | {"P6"})
                clock.now += jira_view.DEFAULT_INTERVAL
                jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock)
                self.assertEqual(len(jira.asked), 7, "a full search is not run again")

    def test_a_failed_search_runs_again_at_the_first_refresh_of_the_pane_not_the_second(self):
        for failure in (TimeoutError("timed out"), urllib.error.URLError("refused")):
            with self.subTest(failure=failure):
                jira_view._PROJECT_KEYS.clear()
                clock = Clock()
                pane_start = clock.now
                clock.now += 2.0
                jira = ProjectSearch([failure], clock=clock, step=3.0)
                jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock)
                self.assertEqual(len(jira.asked), 1)
                clock.now = pane_start + jira_view.DEFAULT_INTERVAL - 600
                jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock)
                self.assertEqual(len(jira.asked), 1, "a load well before the refresh does not search")
                jira.pages = [last_page("WIDG")]
                clock.now = pane_start + jira_view.DEFAULT_INTERVAL + 1.0
                self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock),
                                 frozenset({"WIDG"}))
                self.assertEqual(len(jira.asked), 2)

    def test_a_server_that_returns_fewer_projects_than_asked_still_gives_all_its_projects(self):
        names = [f"P{number:03d}" for number in range(180)]
        pages = [{"values": [{"key": key} for key in names[start:start + 50]], "isLast": start + 50 >= len(names)}
                 for start in range(0, len(names), 50)]
        jira = ProjectSearch(pages)
        self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira), frozenset(names))
        self.assertEqual([url.rsplit("startAt=", 1)[1] for url, _, _ in jira.asked], ["0", "50", "100", "150"])
        jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=lambda: 10 ** 9)
        self.assertEqual(len(jira.asked), 4, "a search that read the last page is complete")

    def test_a_search_that_did_not_read_a_last_page_is_not_complete_and_runs_again(self):
        endless = {"values": [{"key": "WIDG"}], "isLast": False}
        for name, pages, asked in (("empty page", [endless, {"values": [], "isLast": False}], 2),
                                   ("no isLast", [{"values": [{"key": "WIDG"}]}, {"values": []}], 2),
                                   ("page limit", [endless], jira_view.PROJECT_PAGE_LIMIT)):
            with self.subTest(name):
                jira_view._PROJECT_KEYS.clear()
                clock = Clock()
                jira = ProjectSearch(pages)
                self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock),
                                 frozenset({"WIDG"}))
                self.assertEqual(len(jira.asked), asked)
                clock.now += jira_view.DEFAULT_INTERVAL
                jira_view.project_keys("https://api.example", {}, urlopen=jira, clock=clock)
                self.assertGreater(len(jira.asked), asked, "a search with no last page runs again")

    def paged(self, total, *, cap=50, fail_at=None):
        names = [f"P{number:03d}" for number in range(total)]
        asked: list[int] = []

        def urlopen(request, timeout):
            start = int(request.full_url.rsplit("startAt=", 1)[1])
            asked.append(start)
            if start == fail_at:
                raise urllib.error.URLError("refused")
            page = names[start:start + cap]
            return Response(json.dumps({"values": [{"key": key} for key in page],
                                        "isLast": start + cap >= total}).encode())
        return names, asked, urlopen

    def test_a_site_with_more_than_ten_pages_of_projects_gets_all_its_keys_over_the_next_refreshes(self):
        names, asked, urlopen = self.paged(620)
        clock = Clock()
        found = jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock)
        self.assertEqual((asked, len(found)), (list(range(0, 500, 50)), 500))
        clock.now += jira_view.DEFAULT_INTERVAL
        found = jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock)
        self.assertEqual((asked[10:], found), ([500, 550, 600], frozenset(names)))
        clock.now += jira_view.DEFAULT_INTERVAL
        jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock)
        self.assertEqual(len(asked), 13, "a search that read the last page is complete")

    def test_a_search_that_fails_goes_on_from_the_page_that_failed(self):
        names, asked, urlopen = self.paged(200, fail_at=100)
        clock = Clock()
        found = jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock)
        self.assertEqual((asked, len(found)), ([0, 50, 100], 100))
        clock.now += jira_view.DEFAULT_INTERVAL
        names, asked, urlopen = self.paged(200)
        self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock),
                         frozenset(names[:100] + names[100:]))
        self.assertEqual(asked, [100, 150])

    def test_a_search_that_stops_at_the_time_limit_goes_on_from_the_page_where_it_stopped(self):
        names, asked, inner = self.paged(200)
        clock = Clock()

        def urlopen(request, timeout):
            clock.now += 2.0
            return inner(request, timeout)
        found = jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock)
        self.assertEqual((asked, len(found)), ([0, 50, 100], 150))
        clock.now += jira_view.DEFAULT_INTERVAL
        self.assertEqual(jira_view.project_keys("https://api.example", {}, urlopen=urlopen, clock=clock),
                         frozenset(names))
        self.assertEqual(asked[3:], [150])


class Recorder(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        if self.server.moved and self.path.startswith("/rest/"):
            self.send_response(302)
            self.send_header("Location", self.server.moved + "/other" + self.path)
            self.end_headers()
            return
        body = json.dumps({"values": [{"key": "WIDG"}], "isLast": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(rich, "Rich is not installed")
class JiraRedirectTest(unittest.TestCase):
    AUTH = {"Authorization": "Basic ZmFrZTpmYWtl"}

    def setUp(self):
        jira_view._DEV_FIELDS.clear()
        jira_view._PROJECT_KEYS.clear()
        self.addCleanup(jira_view._DEV_FIELDS.clear)
        self.addCleanup(jira_view._PROJECT_KEYS.clear)

    def server(self, moved=""):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        server.seen, server.moved = [], moved
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_a_jira_call_refuses_a_redirect_to_another_host_so_the_token_stays_with_jira(self):
        other = self.server()
        jira = self.server(moved=f"http://localhost:{other.server_port}")
        api = f"http://127.0.0.1:{jira.server_port}/rest/api/3"
        self.assertEqual(jira_view.project_keys(api, self.AUTH), frozenset())
        self.assertIsNone(jira_view.development_field(api, self.AUTH))
        for call in (jira_view.cloud_id, jira_view.development_field, jira_view.project_keys, jira_view.fetch,
                     jira_rich.load):
            with self.subTest(call=call.__name__):
                urlopen = inspect.signature(call).parameters["urlopen"].default
                with self.assertRaises(urllib.error.URLError):
                    urlopen(urllib.request.Request(f"{api}/issue/ACME-1", headers=self.AUTH), timeout=5)
        self.assertEqual(other.seen, [])

    def test_a_jira_call_follows_a_redirect_on_the_same_host(self):
        jira = self.server()
        jira.moved = f"http://127.0.0.1:{jira.server_port}"
        api = f"http://127.0.0.1:{jira.server_port}/rest/api/3"
        self.assertEqual(jira_view.project_keys(api, self.AUTH), frozenset({"WIDG"}))
        self.assertEqual([path for path, _ in jira.seen],
                         ["/rest/api/3/project/search?maxResults=100&startAt=0",
                          "/other/rest/api/3/project/search?maxResults=100&startAt=0"])


LONG_TOKEN = "ATATT3xSECRET" + "0123456789" * 18


@unittest.skipUnless(rich, "Rich is not installed")
class TokenInTracebackTest(unittest.TestCase):
    def setUp(self):
        jira_view._CLOUD_IDS.clear()
        jira_view._DEV_FIELDS.clear()
        jira_view._PROJECT_KEYS.clear()
        known_projects(self)

    def test_a_crash_inside_fetch_shows_its_locals_but_no_part_of_the_token(self):
        token = jira_view.read_token(run=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, LONG_TOKEN, ""))
        jira, _ = fake_jira([], {})

        def urlopen(request, timeout):
            if "/issue/" in getattr(request, "full_url", request):
                raise RuntimeError("boom")
            return jira(request, timeout)

        try:
            jira_view.fetch("ACME-1", token=token, urlopen=urlopen)
        except RuntimeError as exc:
            error = exc
        console = Console(file=io.StringIO(), width=400, color_system=None)
        console.print(Traceback.from_exception(type(error), error, error.__traceback__, show_locals=True,
                                               locals_max_length=5))
        text = console.file.getvalue()
        basic = base64.b64encode(f"me@example.com:{LONG_TOKEN}".encode()).decode()
        self.assertIn("api.atlassian.com", text)
        self.assertIn("token", text)
        for secret in (LONG_TOKEN[:12], basic[:16], basic[-16:]):
            self.assertNotIn(secret, text)


@unittest.skipUnless(rich, "Rich is not installed")
class DevelopmentSectionTest(unittest.TestCase):
    def plain(self, issue):
        console = Console(width=80, file=io.StringIO(), color_system=None, force_terminal=False)
        console.print(jira_rich.render(issue, NOW))
        return console.file.getvalue()

    def test_shows_each_category_like_the_jira_panel(self):
        issue = {"key": "ACME-1", "fields": {"summary": "x"},
                 "development": jira_view.parse_development(dev_value(SUMMARY))}
        page = self.plain(issue)
        self.assertIn("Development", page)
        self.assertRegex(page, r"1 pull request +DRAFT +1 h ago")
        self.assertIn("16 builds  ✕ 2 failing", page)
        self.assertIn("deployed to prod", page)
        self.assertNotIn("branch", page)
        self.assertLess(page.index("Development"), page.index("Description"))

    def test_all_builds_passing(self):
        issue = {"key": "ACME-1", "fields": {"summary": "x"},
                 "development": {"build": {"count": 3, "failedBuildCount": 0, "successfulBuildCount": 3}}}
        self.assertIn("3 builds  ✓ all passing", self.plain(issue))

    def test_no_development_info_means_no_section(self):
        self.assertNotIn("Development", self.plain({"key": "ACME-1", "fields": {"summary": "x"}}))


PR = {"number": 7, "title": "fix(ACME-1): the fix", "url": "https://github.com/acme/web/pull/7", "state": "open",
      "isDraft": True, "repository": {"name": "web"}, "author": {"login": "sam"}, "updatedAt": "2026-12-03T11:00:00Z"}
VIEW = {"state": "OPEN", "headRefName": "fix/ACME-1-x", "baseRefName": "main", "reviewDecision": "REVIEW_REQUIRED",
        "additions": 10, "deletions": 2, "changedFiles": 3,
        "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                              {"status": "COMPLETED", "conclusion": "SKIPPED"}]}


def fake_gh(search, view=VIEW, code=0):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        body = search if argv[1] == "search" else view
        return subprocess.CompletedProcess(argv, code, json.dumps(body), "boom")

    return run, calls


class PullRequestsTest(unittest.TestCase):
    def setUp(self):
        jira_view.configure(jira_view.Settings("https://example.atlassian.net", "me@example.com", github_owner="acme"))

    def tearDown(self):
        jira_view.configure(jira_view.Settings("https://example.atlassian.net", "me@example.com"))

    def test_searches_the_owner_and_adds_branch_size_checks_and_review(self):
        run, calls = fake_gh([PR])
        prs = jira_view.pull_requests("ACME-1", run=run, which=lambda name: "/bin/gh")
        self.assertEqual(calls[0][:5], ["gh", "search", "prs", '"ACME-1"', "--owner"])
        self.assertEqual(calls[0][5], "acme")
        self.assertEqual(prs[0]["headRefName"], "fix/ACME-1-x")
        self.assertEqual(prs[0]["state"], "OPEN")
        self.assertEqual(prs[0]["checks"], {"failed": 0, "pending": 0, "passed": 2})

    def test_drops_a_pr_that_names_another_key(self):
        other = {**PR, "title": "fix(ACME-10): other", "body": "Found in a ACME-10 test."}
        run, _ = fake_gh([other], {**VIEW, "headRefName": "fix/ACME-10"})
        self.assertEqual(jira_view.pull_requests("ACME-1", run=run, which=lambda name: "/bin/gh"), [])

    def test_keeps_a_pr_whose_description_names_the_key_as_jira_does(self):
        sub_task_pr = {**PR, "title": "feat: a countdown", "body": "Part of ACME-1, entry E3."}
        run, calls = fake_gh([sub_task_pr], {**VIEW, "headRefName": "feat/ACME-10-countdown"})
        prs = jira_view.pull_requests("ACME-1", run=run, which=lambda name: "/bin/gh")
        self.assertEqual([pr["number"] for pr in prs], [7])
        self.assertIn("body", calls[0][calls[0].index("--json") + 1].split(","))

    def test_no_owner_or_no_gh_gives_no_prs(self):
        run, calls = fake_gh([PR], code=1)
        self.assertEqual(jira_view.pull_requests("ACME-1", run=run, which=lambda name: None), [])
        jira_view.configure(jira_view.Settings("https://example.atlassian.net", "me@example.com"))
        calls.clear()
        self.assertEqual(jira_view.pull_requests("ACME-1", run=run, which=lambda name: "/bin/gh"), [])
        self.assertEqual(calls, [])

    def test_a_gh_error_is_a_gh_error(self):
        for search, view in (((1, "gh auth login"), (0, "")), ((0, json.dumps([PR])), (1, "HTTP 502")),
                             ((0, "not json"), (0, ""))):
            def run(argv, **kwargs):
                code, out = search if argv[1] == "search" else view
                return subprocess.CompletedProcess(argv, code, out if code == 0 else "", out)

            with self.assertRaises(jira_view.JiraViewError) as caught:
                jira_view.pull_requests("ACME-1", run=run, which=lambda name: "/bin/gh")
            self.assertEqual(caught.exception.code, "gh_failed")
            self.assertIn("pull requests", caught.exception.message)

    def test_check_counts(self):
        rollup = [{"status": "COMPLETED", "conclusion": "FAILURE"}, {"status": "IN_PROGRESS", "conclusion": ""},
                  {"state": "PENDING"}, {"state": "SUCCESS"}, {"status": "COMPLETED", "conclusion": "NEUTRAL"}]
        self.assertEqual(jira_view.check_counts(rollup), {"failed": 1, "pending": 2, "passed": 2})



TOKEN = "tok-3f9a1c"


@unittest.skipUnless(rich, "Rich is not installed")
class IssueLoadTest(unittest.TestCase):
    def setUp(self):
        jira_view._PROJECT_KEYS.clear()
        known_projects(self)
        jira_view.configure(jira_view.Settings("https://example.atlassian.net", "me@example.com", github_owner="acme"))

    def tearDown(self):
        jira_view.configure(jira_view.Settings("https://example.atlassian.net", "me@example.com"))

    def load(self, before_issue, before_search):
        jira, _ = fake_jira([], {"key": "ACME-1", "fields": {"summary": "The fix"}})
        gh, _ = fake_gh([PR])

        def urlopen(request, timeout):
            if "/issue/" in getattr(request, "full_url", request):
                before_issue()
            return jira(request, timeout)

        def run(argv, **kwargs):
            if argv[0] == "security":
                return subprocess.CompletedProcess(argv, 0, f"{TOKEN}\n", "")
            if argv[1] == "search":
                before_search()
            return gh(argv, **kwargs)

        return jira_rich.load("ACME-1", run=run, which=lambda name: "/bin/gh", urlopen=urlopen)

    def test_the_issue_and_the_pr_search_run_at_the_same_time(self):
        both = threading.Barrier(2, timeout=5)
        issue = self.load(both.wait, both.wait)
        self.assertEqual(issue["fields"]["summary"], "The fix")
        self.assertEqual([pr["number"] for pr in issue["pull_requests"]], [7])

    def test_a_saved_issue_page_holds_no_token(self):
        with tempfile.TemporaryDirectory() as folder:
            jira_view.write_page(Path(folder), "ACME-1", 1000, self.load(lambda: None, lambda: None))
            [path] = Path(folder).iterdir()
            self.assertNotIn(TOKEN, path.read_text())

    def test_a_failed_pr_search_shows_an_error_line_in_the_development_part(self):
        jira, _ = fake_jira([], {"key": "ACME-1", "fields": {"summary": "The fix"}})

        def run(argv, **kwargs):
            if argv[0] == "security":
                return subprocess.CompletedProcess(argv, 0, f"{TOKEN}\n", "")
            return subprocess.CompletedProcess(argv, 1, "", "To get started with GitHub CLI, please run: gh auth login")

        issue = jira_rich.load("ACME-1", run=run, which=lambda name: "/bin/gh", urlopen=jira)
        page = jira_rich.page(issue, None, width=200, color=False)
        self.assertIn("The fix", page)
        self.assertRegex(page, r"Development ─*\n.*pull requests.*gh auth login")

    def test_a_jira_error_raises_while_the_pr_search_still_runs(self):
        searching, release, searched = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def search():
            searching.set()
            release.wait(5)
            searched.set()

        def expired():
            searching.wait(5)
            raise urllib.error.HTTPError("https://api.atlassian.com/x", 401, "Unauthorized", {}, None)

        with self.assertRaises(jira_view.JiraViewError) as caught:
            self.load(expired, search)
        self.assertEqual(caught.exception.code, "token_expired")
        self.assertTrue(searching.is_set(), "the search started before Jira answered")
        self.assertFalse(searched.is_set(), "the error did not wait for the search")

@unittest.skipUnless(rich, "Rich is not installed")
class PullRequestRowsTest(unittest.TestCase):
    def test_one_pr_has_its_state_and_the_review_button_only_on_the_pull_request_line(self):
        pr = {**PR, **VIEW, "checks": {"failed": 0, "pending": 0, "passed": 2}}
        issue = {"key": "ACME-1", "fields": {"summary": "x"}, "pull_requests": [pr],
                 "development": {"pullrequest": {"count": 1, "state": "DRAFT"}}}
        rows = jira_rich.development(issue, NOW)
        self.assertRegex(rows[1].plain, r"1 pull request +DRAFT +▶ Review")
        self.assertEqual(rows[2].plain, "  #7 web  fix(ACME-1): the fix")
        self.assertEqual(rows[3].plain,
                         "    fix/ACME-1-x → main  +10 −2  3 files  ✓ 2 checks passed  review required  @sam  1 h ago")
        self.assertEqual(clicks(rows[1]), {f"app.open_pr({PR['url']!r})"})
        links = {span.style.link for span in rows[2].spans if not isinstance(span.style, str) and span.style.link}
        self.assertEqual(links, {PR["url"]})

    def test_many_prs_each_have_their_state_and_review_button(self):
        other = {**PR, "number": 8, "url": "https://github.com/acme/api/pull/8", "state": "MERGED", "isDraft": False}
        issue = {"key": "ACME-1", "fields": {"summary": "x"}, "pull_requests": [PR, other],
                 "development": {"pullrequest": {"count": 2, "state": "OPEN"}}}
        rows = jira_rich.development(issue, NOW)
        self.assertNotIn("Review", rows[1].plain)
        self.assertRegex(rows[2].plain, r"#7 web +DRAFT +fix\(ACME-1\): the fix +▶ Review")
        self.assertRegex(rows[4].plain, r"#8 web +MERGED")
        self.assertEqual(clicks(rows[4]), {"app.open_pr('https://github.com/acme/api/pull/8')"})

    def test_prs_show_also_when_jira_has_no_pr_count(self):
        issue = {"key": "ACME-1", "fields": {"summary": "x"}, "pull_requests": [{**PR, "state": "MERGED"}]}
        page = "\n".join(row.plain for row in jira_rich.development(issue, NOW)[1:])
        self.assertRegex(page, r"1 pull request +MERGED +▶ Review")
        self.assertEqual(page.count("MERGED"), 1)


def clicks(text):
    return {span.style.meta["@click"] for span in text.spans if not isinstance(span.style, str)
            and "@click" in span.style.meta and "open_pr" in span.style.meta["@click"]}


class PullRequestPageFetchTest(unittest.TestCase):
    def test_runs_gh_pr_view_and_gh_pr_diff(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            out = "diff --git a/x b/x\n+y" if argv[2] == "diff" else json.dumps({**PR, **VIEW})
            return subprocess.CompletedProcess(argv, 0, out, "")

        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual(sorted(argv[2] for argv in calls if argv[1] == "pr"), ["diff", "view"])
        self.assertEqual(page["diff"], "diff --git a/x b/x\n+y")
        self.assertEqual(page["checks"]["passed"], 2)

    @unittest.skipUnless(rich, "Rich is not installed")
    def test_a_failed_diff_keeps_the_page_and_the_diff_part_shows_the_error(self):
        too_big = "could not find pull request diff: HTTP 406: Sorry, the diff exceeded the maximum number of lines"
        for diff in (subprocess.CompletedProcess([], 1, "", too_big), subprocess.TimeoutExpired("gh", 60)):
            def run(argv, **kwargs):
                if argv[1:3] == ["pr", "view"]:
                    return subprocess.CompletedProcess(argv, 0, json.dumps({**PR, **VIEW, "body": "The why."}), "")
                if argv[1:3] == ["pr", "diff"]:
                    if isinstance(diff, Exception):
                        raise diff
                    return diff
                return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404)")

            page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
            console = Console(width=200, file=io.StringIO(), color_system=None)
            console.print(pr_rich.view(page, None, NOW))
            text = console.file.getvalue()
            self.assertIn("The why.", text)
            self.assertRegex(text, r"Diff\W+\n.*(HTTP 406|took too long)")

    def test_errors_name_the_pr(self):
        def run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "GraphQL: Could not resolve to a PullRequest")

        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertIn("Could not resolve", caught.exception.message)
        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.pull_request_page(PR["url"], run=run, which=lambda name: None)
        self.assertEqual(caught.exception.code, "no_gh")

    def test_code_owners_and_images_load_at_the_same_time(self):
        both = threading.Barrier(2, timeout=5)
        shot = f"https://github.com/user-attachments/assets/{uuid.uuid4()}"
        pr = {**PR, **VIEW, "body": f"![shot]({shot})", "files": [{"path": "a.ts"}]}

        def run(argv, **kwargs):
            if argv[1] == "pr":
                return subprocess.CompletedProcess(argv, 0, "" if argv[2] == "diff" else json.dumps(pr), "")
            if argv[-1].startswith("repos/acme/web/contents/.github/CODEOWNERS"):
                both.wait()
                content = base64.b64encode(b"* @kim").decode()
                return subprocess.CompletedProcess(argv, 0, json.dumps({"content": content}), "")
            if argv[-1] == "repos/acme/web/pulls/7":
                both.wait()
                return subprocess.CompletedProcess(argv, 0, json.dumps({"body_html": ""}), "")
            return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404)")

        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual(page["code_owners"], {"@kim": ["a.ts"]})
        self.assertEqual(page["images"], {})

    def test_pr_refs(self):
        self.assertTrue(jira_view.is_pr("https://github.com/acme/web/pull/7"))
        self.assertFalse(jira_view.is_pr("ACME-7"))
        self.assertEqual(jira_view.pr_label("https://github.com/acme/web/pull/7"), "web#7")
        self.assertEqual(jira_view.pr_label("ACME-7"), "ACME-7")

class CodeOwnersTest(unittest.TestCase):
    def test_patterns_follow_the_github_rules(self):
        cases = {
            "*": (["a.md", "src/a.ts"], []),
            "*.js": (["a.js", "src/x/a.js"], ["a.ts", "a.jsx"]),
            "/build/logs/": (["build/logs/a.log", "build/logs/x/b.log"], ["src/build/logs/a.log", "build/logs"]),
            "docs/*": (["docs/a.md"], ["docs/x/a.md", "src/docs/a.md"]),
            "apps/": (["apps/a.ts", "src/apps/a.ts"], ["apps.ts"]),
            "/docs/": (["docs/a.md", "docs/x/a.md"], ["src/docs/a.md"]),
            "**/logs": (["logs/a", "x/logs/a", "x/y/logs/a"], ["xlogs/a"]),
            "/apps/github": (["apps/github", "apps/github/a.ts"], ["apps/githubx/a.ts"]),
            "/src/NotFound.tsx": (["src/NotFound.tsx"], ["src/NotFound.tsx.bak", "x/src/NotFound.tsx"]),
            "/a/**/b": (["a/b", "a/x/b", "a/x/y/b/c.ts"], ["x/a/b", "a/bx"]),
            "**/a/*": (["a/x", "q/a/x", "a/b/a/c"], ["a/b/c"]),
            "/x/**/a/*/b/**/c.md": (["x/a/q/b/c.md", "x/a/a/q/b/z/c.md"], ["x/a/q/c.md", "x/a/b/c.md"]),
            "docs/**.md": (["docs/a.md"], ["docs/x/a.md"]),
        }
        for pattern, (owned, other) in cases.items():
            regex = jira_view.owner_pattern(pattern)
            for path in owned:
                self.assertTrue(regex.fullmatch(path), f"{pattern} must own {path}")
            for path in other:
                self.assertFalse(regex.fullmatch(path), f"{pattern} must not own {path}")

    def test_hostile_patterns_take_linear_time(self):
        hostile = (["/" + "**/" * n + "z" for n in (5, 10, 20)] + ["a/" + "**/" * n + "z" for n in (8, 14)]
                   + ["*" + "a*" * n + "b" for n in (12, 25, 40)] + ["**/a/" * n + "z" for n in (6, 8, 12)]
                   + ["?*" * 20 + "b", "**/" + "*a" * 15 + "*/**/z", "/" + "*/" * 15 + "z", "/" + "a*/**/" * 6 + "b",
                      "*a*a*a*a*a*a*a*a/**/*b*b*b*b*b*b*b*/c", "**/" + "a*" * 10 + "/" + "**/b*" * 5 + "/z.md",
                      "/" + "**/*" * 10 + "/z/", "*" + "a?*" * 15 + "b", "/" + "**/a*" * 12 + "/q"])
        paths = (["a/" * 30 + "b", "a" * 60, "/".join(["a"] * 40) + "/q", "x/" + "a" * 58]
                 + [f"{'a/' * (n % 30)}{'a' * (n % 50)}{n}" for n in range(296)])
        start = time.monotonic()
        jira_view.code_owners("".join(f"{pattern} @kim\n" for pattern in hostile), paths)
        self.assertEqual((len(hostile), len(paths)), (20, 300))
        self.assertLess(time.monotonic() - start, 1)

    def test_the_last_rule_wins_and_a_rule_without_owners_clears_the_owners(self):
        text = "# Owners\n*  @acme/all\n/src/ @acme/web  # the app\n/src/gen/\n\n*.md @kim @acme/docs\n"
        owners = jira_view.code_owners(text, ["src/a.ts", "src/b.ts", "src/gen/x.ts", "README.md", "Makefile"])
        self.assertEqual(owners, {"@acme/web": ["src/a.ts", "src/b.ts"], "@kim": ["README.md"],
                                  "@acme/docs": ["README.md"], "@acme/all": ["Makefile"]})
        self.assertEqual(list(owners), ["@acme/web", "@kim", "@acme/docs", "@acme/all"])

    def fake_gh(self, codeowners=None, members=None):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            if argv[1] == "pr":
                out = "" if argv[2] == "diff" else json.dumps(
                    {**PR, **VIEW, "baseRefName": "release/1", "files": [{"path": "src/a.ts"}, {"path": "b.md"}]})
            elif argv[2] == "repos/acme/web/contents/CODEOWNERS?ref=release%2F1" and codeowners:
                out = json.dumps({"content": base64.b64encode(codeowners.encode()).decode()})
            elif argv[2].startswith("orgs/acme/teams/web/members") and members is not None:
                out = json.dumps([{"login": login} for login in members])
            else:
                return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404)")
            return subprocess.CompletedProcess(argv, 0, out, "")

        return run, calls

    def test_the_page_reads_codeowners_of_the_base_branch_and_the_members_of_owner_teams(self):
        run, calls = self.fake_gh("/src/ @acme/web\n*.md @kim\n", members=["ana"])
        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual(page["code_owners"], {"@acme/web": ["src/a.ts"], "@kim": ["b.md"]})
        self.assertEqual(page["team_members"], {"@acme/web": ["ana"]})
        self.assertIn("repos/acme/web/contents/.github/CODEOWNERS?ref=release%2F1", [argv[2] for argv in calls])

    def test_a_team_that_is_not_a_github_slug_is_not_looked_up(self):
        owners = "/src/ @acme/web/../../../../user/emails @acme/web?x=1 @../web @acme/web\n"
        run, calls = self.fake_gh(owners, members=["ana"])
        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual([argv[2] for argv in calls if argv[2].startswith("orgs/")],
                         ["orgs/acme/teams/web/members?per_page=100"])
        self.assertEqual(page["team_members"], {"@acme/web": ["ana"]})
        self.assertEqual(len(page["code_owners"]), 4)

    def test_without_codeowners_or_team_access_the_page_still_loads(self):
        run, _ = self.fake_gh()
        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual((page["code_owners"], page["team_members"]), ({}, {}))
        run, _ = self.fake_gh("/src/ @acme/web\n")
        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual((page["code_owners"], page["team_members"]), ({"@acme/web": ["src/a.ts"]}, {}))


if __name__ == "__main__":
    unittest.main()


ESCAPES = "\x1b]0;TITLE\x07\x1b[2J\x1b]52;c;eA==\x1b\\\x9b31m\x00"
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def texts(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in texts(item)]
    if isinstance(value, list):
        return [text for item in value for text in texts(item)]
    return []


@unittest.skipUnless(rich, "Rich is not installed")
class ControlCharacterTest(unittest.TestCase):
    def setUp(self):
        jira_view._CLOUD_IDS.clear()
        jira_view._DEV_FIELDS.clear()
        jira_view._PROJECT_KEYS.clear()
        known_projects(self)

    def test_jira_text_reaches_the_page_as_text_without_control_characters(self):
        link = {"type": "link", "attrs": {"href": f"https://example.com/{ESCAPES}"}}
        issue = {"key": "ACME-1", "fields": {
            "summary": f"Fix{ESCAPES} login\tnow",
            "description": {"type": "doc", "content": [{"type": "paragraph", "content": [
                {"type": "text", "text": f"see{ESCAPES}", "marks": [link]}]}]},
            "comment": {"total": 1, "comments": [{"author": {"displayName": f"Ann{ESCAPES}"}, "body": {
                "type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": ESCAPES}]}]}}]}}}
        urlopen, _ = fake_jira([], issue)
        got = jira_view.fetch("ACME-1", token="t", urlopen=urlopen)
        self.assertEqual([text for text in texts(got) if CONTROL.search(text)], [])
        self.assertEqual(got["fields"]["summary"], "Fix]0;TITLE[2J]52;c;eA==\\31m login\tnow")
        page = jira_rich.page(got, None, width=200, color=False) + jira_view.render(got)
        self.assertNotIn("\x1b", page)
        self.assertIn("]0;TITLE", page)

    def test_gh_text_and_the_diff_reach_the_page_without_control_characters(self):
        pr = {**PR, **VIEW, "title": f"fix{ESCAPES}", "body": f"body{ESCAPES}\nnext",
              "commits": [{"oid": "abcdef1", "messageHeadline": f"commit{ESCAPES}"}],
              "files": [{"path": f"a{ESCAPES}.ts"}]}

        def run(argv, **kwargs):
            if argv[1] == "pr":
                out = f"diff --git a/x b/x\n+new{ESCAPES}\n" if argv[2] == "diff" else json.dumps(pr)
                return subprocess.CompletedProcess(argv, 0, out, "")
            return subprocess.CompletedProcess(argv, 1, "", f"gh: Not Found{ESCAPES}")

        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual([text for text in texts(page) if CONTROL.search(text)], [])
        self.assertEqual(page["body"], "body]0;TITLE[2J]52;c;eA==\\31m\nnext")
        self.assertIn("+new]0;TITLE", page["diff"])

    def test_codeowners_text_reaches_the_page_without_control_characters(self):
        run, _ = CodeOwnersTest.fake_gh(None, f"/src/ @acme/web{ESCAPES}\n*.md @kim\n", members=["ana"])
        page = jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertEqual(list(page["code_owners"]), ["@acme/web]0;TITLE[2J]52;c;eA==\\31m", "@kim"])
        console = Console(width=200, file=io.StringIO(), color_system=None)
        console.print(pr_rich.view(page, None, NOW))
        self.assertNotIn("\x1b", console.file.getvalue())

    def test_an_error_line_has_no_control_characters(self):
        def run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 1, "", f"gh: Not Found{ESCAPES}")

        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.pull_request_page(PR["url"], run=run, which=lambda name: "/bin/gh")
        self.assertIsNone(CONTROL.search(caught.exception.message))
