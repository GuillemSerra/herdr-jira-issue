import io
import time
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

    import pr_rich

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
URL = "https://github.com/acme/web/pull/7"
DIFF = """diff --git a/src/a.ts b/src/a.ts
index 1..2 100644
--- a/src/a.ts
+++ b/src/a.ts
@@ -10,3 +10,3 @@ export const a = () => {
   keep();
-  old();
+  new();
diff --git a/src/b.ts b/src/b.ts
new file mode 100644
--- /dev/null
+++ b/src/b.ts
@@ -0,0 +1 @@
+export const b = 1;
"""
PR = {"number": 7, "title": "fix(ACME-483): enter the org", "url": URL, "state": "OPEN", "isDraft": True,
      "author": {"login": "sam"}, "body": "## Why\n\nThe user must land in the org.",
      "headRefName": "fix/ACME-483-relogin", "baseRefName": "master", "additions": 2, "deletions": 1,
      "changedFiles": 2, "reviewDecision": "REVIEW_REQUIRED", "updatedAt": "2026-12-03T11:00:00Z",
      "files": [{"path": "src/a.ts", "additions": 1, "deletions": 1}, {"path": "src/b.ts", "additions": 1, "deletions": 0}],
      "commits": [{"oid": "abcdef1234", "messageHeadline": "fix: enter the org", "authors": [{"login": "sam"}],
                   "committedDate": "2026-12-03T10:00:00Z"}],
      "reviews": [{"author": {"login": "kim"}, "state": "CHANGES_REQUESTED", "submittedAt": "2026-12-03T09:00:00Z",
                   "body": "Add a test."},
                  {"author": {"login": "ana"}, "state": "APPROVED", "submittedAt": "2026-12-03T10:00:00Z", "body": ""},
                  {"author": {"login": "ana"}, "state": "COMMENTED", "submittedAt": "2026-12-03T11:00:00Z",
                   "body": "Nit: rename it."}],
      "reviewRequests": [{"__typename": "User", "login": "lee"}],
      "code_owners": {"@acme/web": ["src/a.ts", "src/b.ts"], "@acme/core": ["src/b.ts"]},
      "team_members": {"@acme/web": ["Ana", "bo"], "@acme/core": ["zed"]},
      "comments": [{"author": {"login": "github-actions"}, "createdAt": "2026-12-03T08:00:00Z",
                    "body": "<h2>Code Coverage Report</h2><p>Coverage is <b>98%</b></p>"}],
      "statusCheckRollup": [{"name": "lint", "status": "COMPLETED", "conclusion": "FAILURE",
                             "detailsUrl": "https://github.com/acme/web/actions/runs/1"},
                            {"name": "test", "status": "IN_PROGRESS", "conclusion": ""},
                            {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}],
      "checks": {"failed": 1, "pending": 1, "passed": 1}, "labels": [{"name": "needs-review"}], "diff": DIFF}


def plain(renderable, width=100):
    console = Console(width=width, file=io.StringIO(), color_system=None, force_terminal=False)
    console.print(renderable)
    return console.file.getvalue()


def clicks(text):
    return [span.style.meta["@click"] for span in text.spans
            if not isinstance(span.style, str) and "@click" in span.style.meta]


@unittest.skipUnless(rich, "Rich is not installed")
class PullRequestPageTest(unittest.TestCase):
    def setUp(self):
        known_projects(self, "ACME")

    def test_the_page_has_every_part_in_order(self):
        page = plain(pr_rich.render(PR, NOW))
        order = ["web#7", "fix(ACME-483): enter the org", "Reviewers", "Description", "The user must land",
                 "Checks", "Comments", "Commits", "Files", "Diff"]
        positions = [page.index(part) for part in order]
        self.assertEqual(positions, sorted(positions), page)

    def test_header_links_back_to_the_jira_issue(self):
        card = pr_rich.header(PR, NOW)
        top = card.renderable.renderables[0]
        self.assertIn("for ACME-483", top.plain)
        self.assertIn("app.open_issue('ACME-483')", clicks(top))
        text = plain(card)
        self.assertIn("fix/ACME-483-relogin → master", text)
        self.assertIn("✕ 1 failing  ● 1 running  review required", text)

    def test_issue_keys_come_from_the_title_and_the_branch(self):
        self.assertEqual(pr_rich.issue_keys({"title": "chore: bump", "headRefName": "feat/acme-12-x"}), ["ACME-12"])
        self.assertEqual(pr_rich.issue_keys({"title": "fix(ACME-1): a", "headRefName": "fix/ACME-1-a"}), ["ACME-1"])
        self.assertEqual(pr_rich.issue_keys({"title": "use UTF-8", "headRefName": "x"}), [])

    def test_issue_keys_of_a_project_with_an_underscore_come_from_the_title_and_the_branch(self):
        known_projects(self, "MY_APP", "ACME")
        pr = {"title": "fix(MY_APP-3): a", "headRefName": "feat/my_app-12-login"}
        self.assertEqual(pr_rich.issue_keys(pr), ["MY_APP-3", "MY_APP-12"])
        self.assertEqual(pr_rich.issue_keys({"title": "x", "headRefName": "fix_acme-5_login"}), ["ACME-5"])

    def test_issue_keys_are_only_of_the_users_projects(self):
        pr = {"title": "fix(WIDG-3): use UTF-8 and SHA-256", "headRefName": "fix/iso-8601-http-2"}
        self.assertEqual(pr_rich.issue_keys(pr), [])
        known_projects(self, "WIDG", "HTTP")
        self.assertEqual(pr_rich.issue_keys(pr), ["WIDG-3", "HTTP-2"])

    def test_failed_and_running_checks_by_name_and_passed_ones_as_a_count(self):
        text = plain(pr_rich.Group(*pr_rich.checks(PR)))
        self.assertIn("✕ lint", text)
        self.assertIn("● test", text)
        self.assertIn("✓ 1 check passed", text)
        self.assertNotIn("build", text)

    def test_reviewers_say_who_approved_and_who_is_missing(self):
        text = plain(pr_rich.Group(*pr_rich.review_section(PR, NOW)))
        rows = [line.split() for line in text.splitlines()[1:6]]
        self.assertEqual([row[:2] for row in rows], [["✕", "@kim"], ["✓", "@ana"], ["✓", "@acme/web"], ["●", "@lee"],
                                                     ["○", "@acme/core"]], text)
        self.assertRegex(text, r"✕ +@kim +changes requested +3 h ago")
        self.assertRegex(text, r"✓ +@ana +approved +2 h ago")
        self.assertRegex(text, r"✓ +@acme/web +approved +2 h ago +code owner of 2 files · by @ana")
        self.assertRegex(text, r"● +@lee +waiting")
        self.assertRegex(text, r"○ +@acme/core +not asked +code owner of 1 file · GitHub asks when the PR is ready")
        self.assertIn("Missing: an approval. Code owners without an approval: @acme/core.", text)

    def test_a_reviewer_asked_again_waits(self):
        pr = {"reviews": [{"author": {"login": "kim"}, "state": "COMMENTED", "submittedAt": "2026-12-03T09:00:00Z"}],
              "reviewRequests": [{"login": "kim"}, {"__typename": "Team", "name": "web", "slug": "acme/web"}]}
        text = plain(pr_rich.Group(*pr_rich.review_section(pr, NOW)))
        self.assertRegex(text, r"● +@kim +waiting +asked again after commented")
        self.assertRegex(text, r"● +@acme/web +waiting")

    def test_the_last_line_names_what_the_review_rules_miss(self):
        def last_line(**fields):
            return plain(pr_rich.Group(*pr_rich.review_section({**PR, **fields}, NOW))).strip().splitlines()[-1]

        self.assertEqual(last_line(reviewDecision="CHANGES_REQUESTED"), "✕ Blocked: @kim requested changes.")
        self.assertEqual(last_line(reviewDecision="APPROVED"), "✓ Nothing is missing: the approvals meet the review rules.")
        self.assertEqual(last_line(code_owners={}), "Missing: an approval.")
        empty = plain(pr_rich.Group(*pr_rich.review_section({"reviewDecision": "REVIEW_REQUIRED"}, NOW)))
        self.assertIn("Nobody reviewed it or is asked to review it.", empty)
        self.assertEqual(pr_rich.review_section({}, NOW), [])

    def test_review_bodies_are_in_the_comments(self):
        text = plain(pr_rich.Group(*pr_rich.conversation(PR, NOW)))
        self.assertIn("kim changes requested 3 h ago", text)
        self.assertIn("Add a test.", text)
        self.assertIn("ana commented 1 h ago", text)
        self.assertLess(text.index("Nit: rename it."), text.index("Add a test."))

    def lines(self, body, images=None):
        return [line.rstrip() for line in plain(pr_rich.body_view(body, images or {})).splitlines() if line.strip()]

    def test_html_comments_keep_their_text(self):
        self.assertIn("Coverage is 98%", plain(pr_rich.Group(*pr_rich.conversation(PR, NOW))))
        self.assertEqual(self.lines("<p>a < b and c > d</p>"), ["a < b and c > d"])

    def test_a_hostile_html_block_draws_in_linear_time(self):
        for unit in ("<h1>", "<summary>", "<h1", "<br", "<td", "<a", "</h2"):
            body = (unit * 65536)[:65536]
            started = time.perf_counter()
            self.lines(body)
            self.assertLess(time.perf_counter() - started, 3, f"{unit!r} x 65536 chars")

    def test_html_keeps_its_headings_summaries_breaks_and_cells(self):
        body = ("<h2 id='x'>Coverage</h2><details><summary>Files</summary><table><tr><td>a.ts</td><td>98%</td>"
                "</tr></table></details>Line<br/>next &amp; <!-- hidden --> <b>bold</b>")
        self.assertEqual(self.lines(body), ["Coverage", "▸ Files", "a.ts  98%", "Line", "next & bold"])
        console = Console(width=100, file=io.StringIO(), color_system="truecolor", force_terminal=True)
        bold = [segment.text.strip() for line in console.render_lines(pr_rich.body_view(body, {}))
                for segment in line if segment.style and segment.style.bold and segment.text.strip()]
        self.assertEqual(bold, ["Coverage"])

    def test_an_html_comment_is_hidden_in_an_html_block_and_in_a_paragraph(self):
        cases = (
            ("## Summary\n<!-- PR title format: <type>(<scope>): <subject> -->\nAdds the export.",
             ["Summary", "Adds the export."]),
            ("## Ticket\n<!-- Closes #<issue number> -->\nACME-1", ["Ticket", "ACME-1"]),
            ('## Screens\n<!-- Drag images here, or use <img src="..." width="400"> -->\nNone.', ["Screens", "None."]),
            ("## Notes\n<!-- Before -> after -->\nNone.", ["Notes", "None."]),
            ("## Plain\n<!-- Describe the change. -->\nNone.", ["Plain", "None."]),
            ("Adds export.\n<!--\nTODO: <owner> must review\n-->\n\nDone.", ["Adds export.", "Done."]),
            ("<div>a<!-- x > y <b> --> b<!-- no end <i>", ["a b"]),
            ("<!-- <b> --> after the comment", ["after the comment"]),
            ("Adds the export. <!-- <owner> -> notes -->", ["Adds the export."]),
            ("Adds the export. <!--\nTODO: <owner> must review\n-->", ["Adds the export."]),
        )
        for body, shown in cases:
            with self.subTest(body=body):
                self.assertEqual(self.lines(body), shown)

    def test_text_in_bot_html_shows_as_written(self):
        cases = (
            ("<ul>\n<li>call <code>__init__</code> once, set <code>max_retries</code>, not <code>*_retries*</code></li>"
             "\n</ul>", ["call __init__ once, set max_retries, not *_retries*"]),
            ("<p>Escape <code>&amp;lt;</code> as shown, and <code>a\\*b</code></p>",
             ["Escape &lt; as shown, and a\\*b"]),
            ("<details><summary>Example</summary>\n<pre><code>import x from 'y';\n  x.run();\nx.stop();\n"
             "</code></pre>\n</details>", ["▸ Example", "import x from 'y';", "  x.run();", "x.stop();"]),
            ("<sub>Commit <code>abc1234</code><br>Updated at 10:00 UTC<br/>Run 3</sub>",
             ["Commit abc1234", "Updated at 10:00 UTC", "Run 3"]),
            ("<p>Deployed to staging<br>Build 1234<br/>Took 3 min</p>",
             ["Deployed to staging", "Build 1234", "Took 3 min"]),
            ("<table><tr><td>lint<br>passed</td></tr></table>", ["lint", "passed"]),
            ("<p>1. not a list</p>\n<p># not a heading</p>", ["1. not a list", "# not a heading"]),
            ("<p>[no link](https://e.com) and **no bold** and `no code`</p>",
             ["[no link](https://e.com) and **no bold** and `no code`"]),
            ("<p>  many   spaces\n and\tlines  </p>", ["many spaces and lines"]),
            ("<p>a</p><script>alert(1)</script><style>p {}</style><p>b</p>", ["a", "b"]),
            ("<p>x</p> and 1 < 2 & 3 > 2", ["x", "and 1 < 2 & 3 > 2"]),
        )
        for body, shown in cases:
            with self.subTest(body=body):
                self.assertEqual([line.removeprefix(" ") for line in self.lines(body)], shown)

    def test_a_link_label_of_bot_html_that_ends_in_a_backslash_is_a_link(self):
        self.shown = "C:\\temp\\"
        self.assertEqual(self.clicks_of('<p><a href="https://e.com/a">C:\\temp\\</a></p>'),
                         ["app.open_link('https://e.com/a')"] * 3)

    def test_a_link_of_bot_html_opens_a_target_with_no_control_character(self):
        self.shown = "go"
        for body in ('<p><a href="https://e.com/a&#13;b&#x202e;c d">go</a></p>',
                     'text <a href="https://e.com/a&#13;b&#x202e;c d">go</a>'):
            with self.subTest(body=body):
                self.assertEqual(self.clicks_of(body), ["app.open_link('https://e.com/a%0Db%E2%80%AEc%20d')"] * 3)

    def test_bot_html_draws_no_control_character_that_an_entity_decodes_to(self):
        codes = (*range(1, 9), *range(11, 0x20), 0x7f, 0x81, 0x8d, 0x8f, 0x90, 0x9d)
        entities = "".join(f"&#{n};&#x{n:x};" for n in codes)
        cases = (
            (f"<p>a{entities}b</p>", ["ab"]),
            (f"<pre>\nx{entities}y\n  z\n</pre>", ["xy", "  z"]),
            (f"<p>call <code>f{entities}oo</code> now</p>", ["call foo now"]),
            (f'<p><a href="https://e.com/a">la{entities}bel</a></p>', ["label"]),
            (f"<div>\ntail {entities}end", ["tail end"]),
            (f"<details><summary>Sum{entities}mary</summary></details>", ["▸ Summary"]),
            (f"<h2>Head{entities}ing</h2>", ["Heading"]),
            (f"<p>tab\tkept and</p>\n<p>line {entities}two</p>", ["tab kept and", "line two"]),
        )
        for body, shown in cases:
            with self.subTest(body=body[:40]):
                lines = self.lines(body)
                self.assertIsNone(jira_view.CONTROL_RE.search("".join(lines)), repr(lines))
                self.assertEqual([line.removeprefix(" ") for line in lines], shown)

    def test_an_image_label_from_an_html_tag_draws_no_control_character_that_an_entity_decodes_to(self):
        for body in (f'<img alt="a&#x90;b&#x9d;c" src="{ASSET}{UA}">',
                     f'text <a href="https://e.com/x"><img alt="a&#x90;b&#x9d;c" src="{ASSET}{UA}"></a>'):
            with self.subTest(body=body[:30]):
                lines = self.lines(body)
                self.assertIsNone(jira_view.CONTROL_RE.search("".join(lines)), repr(lines))
                self.assertEqual(lines[-1].removeprefix("text "), "🖼 abc")

    def test_an_image_in_a_link_of_an_html_block_shows_its_label_as_the_link_then_the_image(self):
        shot = f'<p align="center">\n<a href="https://example.com/demo"><img alt="demo" src="{ASSET}{UA}" /></a>\n</p>'
        lines = self.lines(shot, {UA: SHOT})
        self.assertEqual([line for line in lines if CELL not in line], ["🖼 demo"])
        self.assertEqual([line.count(CELL) for line in lines], [0, 6, 6, 6])
        self.shown = "🖼 demo"
        self.assertEqual(self.clicks_of(shot, {UA: SHOT}), ["app.open_link('https://example.com/demo')"] * 3)
        pair = (f'<table>\n<tr><th>Before</th><th>After</th></tr>\n<tr>\n'
                f'<td><img alt="before" src="{ASSET}{UA}"></td>\n'
                f'<td><img alt="after" src="{ASSET}{UB}"></td>\n</tr>\n</table>\n\nDone.')
        lines = self.lines(pair, {UA: SHOT, UB: {**SHOT, "id": 0x010203}})
        self.assertEqual([line for line in lines if CELL not in line],
                         ["Before  After", "🖼 before   🖼 after", "Done."])
        self.assertEqual([line.count(CELL) for line in lines], [0, 0, 6, 6, 6, 6, 6, 6, 0])
        self.shown = "🖼 after"
        self.assertEqual(self.clicks_of(pair, {UB: SHOT}), [f"app.open_link('{ASSET}{UB}')"] * 3)

    def test_a_screenshot_changes_no_text_around_it_in_a_block_that_starts_with_spaces(self):
        bodies = {
            "an indented table": (f'<table>\n  <tr>\n    <th>Before</th>\n    <th>After</th>\n  </tr>\n  <tr>\n'
                                  f'    <td><img alt="before" src="{ASSET}{UA}" /></td>\n'
                                  f'    <td><img alt="after" src="{ASSET}{UB}" /></td>\n  </tr>\n</table>\n\nDone.', 2),
            "an indented paragraph": (f'<p align="center">\n    <img alt="demo" src="{ASSET}{UA}" />\n'
                                      f'    <img alt="demo two" src="{ASSET}{UB}" />\n</p>\n', 2),
            "indented details": (f'<details>\n  <summary>Screens</summary>\n    <img alt="one" src="{ASSET}{UA}">\n'
                                 f'    <p>Caption under one</p>\n</details>\n', 1),
        }
        for name, (body, count) in bodies.items():
            with self.subTest(name):
                drawn = self.lines(body, SHOTS)
                self.assertEqual([line for line in drawn if CELL not in line], self.lines(body))
                self.assertEqual(sum(line.count(CELL) for line in drawn), 18 * count)

    def placed(self, body, images=None):
        return ["<image>" if CELL in line else line.strip() for line in self.lines(body, images or ROWS)]

    def test_each_screenshot_follows_the_line_that_holds_it(self):
        def tag(alt, uuid):
            return f'<img width="300" alt="{alt}" src="{ASSET}{uuid}" />'

        cases = {
            "lines of one paragraph": (f"Before:\n{tag('before', UA)}\nAfter:\n{tag('after', UB)}\n",
                                       ["Before: 🖼 before", "<image>", "After: 🖼 after", "<image>"]),
            "bold Markdown lines": (f"**Before**\n![before]({ASSET}{UA})\n**After**\n![after]({ASSET}{UB})\n",
                                    ["Before 🖼 before", "<image>", "After 🖼 after", "<image>"]),
            "two screenshots on one line": (f"Both: ![a]({ASSET}{UA}) ![b]({ASSET}{UB})\nEnd.",
                                            ["Both: 🖼 a 🖼 b", "<image>", "<image>", "End."]),
            "steps of a tight list": (f"1. Open settings\n   {tag('settings', UA)}\n2. Click Save\n"
                                      f"   {tag('saved', UB)}\n3. See the toast\n   {tag('toast', UA)}\n",
                                      ["1 Open settings 🖼 settings", "<image>", "2 Click Save 🖼 saved", "<image>",
                                       "3 See the toast 🖼 toast", "<image>"]),
            "steps of a loose list": (f"1. Open settings\n\n   ![settings]({ASSET}{UA})\n\n2. Click Save\n\n"
                                      f"   ![saved]({ASSET}{UB})\n",
                                      ["1 Open settings", "🖼 settings", "<image>",
                                       "2 Click Save", "🖼 saved", "<image>"]),
            "HTML headings": (f"<h3>Before</h3>\n{tag('before', UA)}\n<h3>After</h3>\n{tag('after', UB)}\n",
                              ["Before", "🖼 before", "<image>", "After", "🖼 after", "<image>"]),
            "a nested list": (f"- Fixes:\n  - The login page\n    ![login]({ASSET}{UA})\n    now loads faster.\n"
                              f"- Other\n",
                              ["• Fixes:", "• The login page 🖼 login", "<image>", "now loads faster.", "• Other"]),
            "a block quote": (f"> Before the fix\n> ![b]({ASSET}{UA})\n> after text\n\nOutside.",
                              ["▌ Before the fix 🖼 b", "<image>", "▌ after text", "Outside."]),
            "a paragraph of lines": (f"Before ![a]({ASSET}{UA})\n    after ![b]({ASSET}{UB})\nend.",
                                     ["Before 🖼 a", "<image>", "after 🖼 b", "<image>", "end."]),
        }
        for name, (body, shown) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.placed(body), shown)

    def test_a_screenshot_that_is_not_loaded_yet_leaves_the_lines_of_its_paragraph_together(self):
        body = f"Before: ![before]({ASSET}{UA})\nAfter: ![after]({ASSET}{UB})\nEnd."
        self.assertEqual([line.strip() for line in self.lines(body)], ["Before: 🖼 before After: 🖼 after End."])
        self.assertEqual(self.placed(body, {UA: ROWS[UA]}),
                         ["Before: 🖼 before", "<image>", "After: 🖼 after End."])

    def test_a_screenshot_follows_its_line_in_a_paragraph_a_list_and_leaves_an_html_table_whole(self):
        body = (f"Intro ![a]({ASSET}{UA})\ncontinues here\n\n- one\n- two ![b]({ASSET}{UB})\n- three\n\n"
                f'<table>\n  <tr>\n    <td>x</td>\n  </tr>\n</table>\n\nEnd.')
        self.assertEqual(self.placed(body),
                         ["Intro 🖼 a", "<image>", "continues here", "• one", "• two 🖼 b", "<image>", "• three", "x",
                          "End."])

    def test_a_heading_screenshot_follows_the_heading_and_a_table_screenshot_follows_the_table(self):
        body = f"## Title ![t]({ASSET}{UA})\n\n| a | b |\n|---|---|\n| one | ![x]({ASSET}{UB}) |\n| two | 2 |\n"
        shown = self.placed(body)
        self.assertEqual(shown[:2], ["Title 🖼 t", "<image>"])
        self.assertEqual(shown[-1], "<image>")
        self.assertIn("two", shown[-2])

    def test_a_screenshot_in_a_code_block_shows_as_written_and_draws_no_image(self):
        body = f"Add the logo to the README:\n\n```md\n![logo]({ASSET}{UA})\n```\n"
        self.assertEqual(self.placed(body), ["Add the logo to the README:", f"![logo]({ASSET}{UA})"])
        self.assertEqual(jira_view.image_refs(body), [])

    def test_a_markdown_image_in_a_markdown_link_shows_its_label_as_the_link_then_the_image(self):
        body = f"[![login page]({ASSET}{UA})](https://example.com/demo)"
        self.assertEqual(self.placed(body), ["🖼 login page", "<image>"])
        self.shown = "🖼 login page"
        self.assertEqual(self.clicks_of(body, {UA: SHOT}), ["app.open_link('https://example.com/demo')"] * 3)

    def test_a_stray_or_escaped_backtick_changes_neither_the_hidden_nor_the_shown_screenshots(self):
        old = f'<img alt="old" src="{ASSET}{UA}">'
        new = f'<img alt="new" src="{ASSET}{UB}">'
        cases = (
            (f"## Changes\n- Map the ` key to search\n- Screenshot: <!-- {old} -->\n- Rename `foo` to `bar`\n\n{new}\n",
             ["Changes", "• Map the ` key to search", "• Screenshot:", "• Rename foo to bar", "🖼 new", "<image>"]),
            (f"Escape \\` in names.\n<!-- {old} -->\nUse `x` now.\n\n{new}\n",
             ["Escape ` in names.", "Use x now.", "🖼 new", "<image>"]),
            (f"- The ` key\n- Use `<!--` to open a comment\n- Shot: {new}\n- Close with `-->`\n",
             ["• The ` key", "• Use <!-- to open a comment", "• Shot: 🖼 new", "<image>", "• Close with -->"]),
        )
        for body, shown in cases:
            with self.subTest(body=body):
                self.assertEqual(self.placed(body), shown)

    def test_an_image_in_a_link_that_spans_lines_is_the_link_then_the_image(self):
        bodies = (f'<a href="https://example.com/demo">\n<img alt="demo" src="{ASSET}{UA}">\n</a>\n',
                  f'<p align="center">\n  <a href="https://example.com/demo">\n'
                  f'    <img alt="demo" src="{ASSET}{UA}" width="600">\n  </a>\n</p>\n')
        self.shown = "🖼 demo"
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.clicks_of(body, {UA: SHOT}), ["app.open_link('https://example.com/demo')"] * 3)
                drawn = self.lines(body, {UA: SHOT})
                self.assertEqual([line.count(CELL) for line in drawn], [0, 6, 6, 6])

    def test_diff_has_line_numbers_and_no_git_headers(self):
        text = plain(pr_rich.Group(*pr_rich.diff(PR)))
        self.assertIn("▍ 1/2 src/a.ts", text)
        self.assertIn("   10    keep();", text)
        self.assertIn("   11 -  old();", text)
        self.assertIn("   11 +  new();", text)
        self.assertIn("    1 +export const b = 1;", text)
        self.assertNotIn("index 1..2", text)
        self.assertNotIn("+++", text)

    def test_a_click_on_a_file_scrolls_to_its_diff(self):
        table = pr_rich.files(PR)[1]
        cells = table.columns[0]._cells
        self.assertEqual(clicks(cells[1]), ["app.scroll_to_text('▍ 2/2 ')"])

    def test_a_long_diff_stops_at_the_limit(self):
        long = "diff --git a/x b/x\n@@ -1 +1,3000 @@\n" + "\n".join(f"+line {n}" for n in range(3000))
        text = plain(pr_rich.Group(*pr_rich.diff({**PR, "diff": long})))
        self.assertIn(f"The diff stops at {pr_rich.DIFF_LINE_LIMIT} lines", text)
        self.assertNotIn("line 2500", text)

    def test_a_file_after_a_full_diff_is_named_as_cut(self):
        full = "diff --git a/x b/x\n" + "\n".join(f"+line {n}" for n in range(pr_rich.DIFF_LINE_LIMIT))
        text = plain(pr_rich.Group(*pr_rich.diff({**PR, "diff": full + "\ndiff --git a/y b/y\n+y"})))
        self.assertIn("The diff stops at", text)
        self.assertNotIn("2/2 y", text)
        text = plain(pr_rich.Group(*pr_rich.diff({**PR, "diff": full})))
        self.assertNotIn("The diff stops at", text)

    def test_pr_text_links_only_to_http_and_https_and_keeps_the_other_text(self):
        body = ("See [the docs](smb://evil.example/share), [ssh](ssh://evil.example/),"
                " ![shot](smb://evil.example/a.png), [the site](https://example.com/a) and [the page](http://example.com/b).")
        page = pr_rich.view({**PR, "body": body, "comments": [{"author": {"login": "x"}, "body": body}]}, None, NOW)
        console = Console(width=100, file=io.StringIO(), color_system="truecolor", force_terminal=True)
        targets = {segment.style.link for line in console.render_lines(page) for segment in line
                   if segment.style and segment.style.link}
        self.assertEqual({target for target in targets if not target.startswith(("https://", "http://"))}, set())
        self.assertLessEqual({"https://example.com/a", "http://example.com/b"}, targets)
        self.assertEqual(plain(page).count("See the docs, ssh, , the site and the page."), 2)

    def clicks_of(self, body, images=None):
        page = pr_rich.view({**PR, "body": body, "comments": [{"author": {"login": "x"}, "body": body}],
                             "reviews": [{"author": {"login": "y"}, "state": "COMMENTED", "body": body}],
                             "images": images or {}}, None, NOW)
        console = Console(width=200, file=io.StringIO(), color_system="truecolor", force_terminal=True)
        found = [(segment.text, (segment.style.meta or {}).get("@click")) for line in console.render_lines(page)
                 for segment in line if segment.style and segment.style.link]
        return [click for text, click in found if text.strip() == self.shown]

    def test_a_link_in_pr_text_clicks_like_the_same_link_on_an_issue_page(self):
        site = "https://example.atlassian.net/browse/ACME-9"
        cases = (
            ("[the issue](" + site + ")", "the issue", "app.open_issue('ACME-9')"),
            ("[vendor](https://vendor.atlassian.net/browse/ACME-9)", "vendor",
             "app.open_link('https://vendor.atlassian.net/browse/ACME-9')"),
            ("[the docs](https://example.com/a?b=1)", "the docs", "app.open_link('https://example.com/a?b=1')"),
            ("see " + site + " now", site, "app.open_issue('ACME-9')"),
            ("see https://example.com/c, now", "https://example.com/c", "app.open_link('https://example.com/c')"),
            ("fixes ACME-9.", "ACME-9", "app.open_issue('ACME-9')"),
        )
        for body, self.shown, action in cases:
            with self.subTest(body=body):
                self.assertEqual(self.clicks_of(body), [action] * 3)

    def test_a_key_of_a_project_that_is_not_the_users_and_a_link_of_another_scheme_are_not_clicks(self):
        body = "VEND-1 UTF-8 [the docs](smb://evil.example/share) [ssh](ssh://evil.example/)"
        page = pr_rich.view({**PR, "body": body}, None, NOW)
        console = Console(width=200, file=io.StringIO(), color_system="truecolor", force_terminal=True)
        clicks = [segment.text for line in console.render_lines(page) for segment in line
                  if segment.style and (segment.style.meta or {}).get("@click") and segment.text in body]
        self.assertEqual(clicks, [])

    def drawn(self, body):
        return plain(pr_rich.view({**PR, "body": body, "comments": [], "reviews": []}, None, NOW), width=200)

    def test_code_and_autolinks_show_as_written_and_only_html_tags_are_cut(self):
        body = ("See <https://example.atlassian.net/browse/ACME-14> for details.\n\n"
                "```ts\nconst rows: Array<string> = []\nfunction f<T>(x: T): Promise<T> {}\n```\n\n"
                "    <b>indented</b> &lt;kept&gt;\n\n"
                "Use `Map<String, Integer>` and `a &lt; b` here.\n\n"
                "Run `gh api repos/<owner>/<repo>/pulls`, mail <me@example.com>.\n\n"
                "<p>Bot <b>text</b><br>next</p>")
        text = self.drawn(body)
        for shown in ("See https://example.atlassian.net/browse/ACME-14 for details.",
                      "const rows: Array<string> = []", "function f<T>(x: T): Promise<T> {}",
                      "<b>indented</b> &lt;kept&gt;", "Use Map<String, Integer> and a &lt; b here.",
                      "Run gh api repos/<owner>/<repo>/pulls, mail me@example.com.", "Bot text"):
            self.assertIn(shown, text)
        self.assertNotIn("<b>text</b>", text)

    def test_an_autolink_clicks_like_the_same_link_in_a_markdown_link(self):
        cases = (
            ("see <https://example.atlassian.net/browse/ACME-9> now", "https://example.atlassian.net/browse/ACME-9",
             "app.open_issue('ACME-9')"),
            ("see <https://example.com/c?d=1> now", "https://example.com/c?d=1",
             "app.open_link('https://example.com/c?d=1')"),
        )
        for body, self.shown, action in cases:
            with self.subTest(body=body):
                self.assertEqual(self.clicks_of(body), [action] * 3)

    def test_a_link_in_the_html_of_a_comment_clicks_like_a_markdown_link(self):
        cases = (
            ('<p>Ready: <a href="https://vercel.com/a/b?x=1&amp;y=2">Preview</a> done</p>', "Preview",
             "app.open_link('https://vercel.com/a/b?x=1&y=2')"),
            ("Ready: <a href='https://example.com/p'>Preview</a> done", "Preview",
             "app.open_link('https://example.com/p')"),
            ('<a href="https://example.atlassian.net/browse/ACME-9">the ticket</a>', "the ticket",
             "app.open_issue('ACME-9')"),
            ('<ul><li><a HREF=https://example.com/q><b>Deep</b> [link]</a></li></ul>', "Deep [link]",
             "app.open_link('https://example.com/q')"),
        )
        for body, self.shown, action in cases:
            with self.subTest(body=body):
                self.assertEqual(self.clicks_of(body), [action] * 3)

    def test_a_link_of_another_scheme_in_the_html_of_a_comment_stays_text(self):
        body = ('<p>A <a href="javascript:alert(1)">one</a>, <a href="mailto:me@example.com">two</a>, '
                '<a href="/relative">three</a>, <a href="ssh://evil.example/">four</a>, <a>five</a> and '
                '<a href="https://example.com/ok">six</a>.</p>')
        page = pr_rich.view({**PR, "body": body}, None, NOW)
        console = Console(width=200, file=io.StringIO(), color_system="truecolor", force_terminal=True)
        links = {segment.style.link for line in console.render_lines(page) for segment in line
                 if segment.style and segment.style.link and segment.text in "one two three four five six"}
        self.assertEqual(links, {"https://example.com/ok"})
        self.assertIn("A one, two, three, four, five and six.", plain(page, width=200))

    def test_a_long_body_with_many_angle_brackets_and_code_spans_draws_at_once(self):
        units = ("`a<b>` <c> ", "<a href=\"https://e.com/x\">t</a>", "<`", "<a href=\"u\"", "<!-- <b> -->\n\n", "&lt;<",
                 "<!--", "<pre>", "<a href=\"https://e.com/x\">", "<!-- <b> --")
        for unit in units:
            body = (unit * 64000)[:64000]
            started = time.perf_counter()
            self.drawn(body)
            self.assertLess(time.perf_counter() - started, 3, f"{unit!r} x 64000 chars")

    def test_an_error_shows_above_the_last_good_page(self):
        text = plain(pr_rich.view(PR, "gh failed: no network", NOW))
        self.assertLess(text.index("GitHub error"), text.index("web#7"))


ASSET = "https://github.com/user-attachments/assets/"
UA, UB = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
SHOT = {"path": "/tmp/a.png", "width": 48, "height": 54, "id": 0x2A7F31, "cols": 6, "rows": 3}
CELL = "\U0010EEEE"
SHOTS = {UA: SHOT, UB: {**SHOT, "id": 0x010203}}
ROW = {**SHOT, "rows": 1}
ROWS = {UA: ROW, UB: {**ROW, "id": 0x010203}}


@unittest.skipUnless(rich, "Rich is not installed")
class PullRequestImagesTest(unittest.TestCase):
    def page(self, body, images, **extra):
        return plain(pr_rich.render({**PR, "body": body, "images": images, **extra}, NOW))

    def test_an_image_of_the_description_draws_its_link_text_and_rows_times_cols_cells(self):
        out = self.page(f'See:\n\n<img width="3" alt="the login" src="{ASSET}{UA}" />\n\nAfter.', {UA: SHOT})
        self.assertIn("🖼 the login", out)
        self.assertEqual(out.count(CELL), 18)
        lines = [line for line in out.splitlines() if line.strip()]
        link = next(n for n, line in enumerate(lines) if "🖼 the login" in line)
        self.assertEqual([line.count(CELL) for line in lines[link + 1:link + 4]], [6, 6, 6])
        self.assertIn("After.", "\n".join(lines[link + 4:]))
        self.assertNotIn("<img", out)

    def test_a_markdown_image_without_alt_says_image(self):
        out = self.page(f"![]({ASSET}{UA})", {UA: SHOT})
        self.assertIn("🖼 image", out)
        self.assertEqual(out.count(CELL), 18)

    def test_an_image_in_a_table_keeps_the_table_and_draws_after_its_last_row(self):
        body = f"| a | b |\n|---|---|\n| one | ![x]({ASSET}{UA}) |\n| two | 2 |\n\nEnd."
        lines = [line for line in self.page(body, {UA: SHOT}).splitlines() if line.strip()]
        two = next(n for n, line in enumerate(lines) if "two" in line)
        shown = next(n for n, line in enumerate(lines) if "🖼 x" in line)
        self.assertLess(shown, two)
        self.assertEqual([line.count(CELL) for line in lines[two + 1:two + 5]].count(6), 3)
        self.assertEqual(sum(line.count(CELL) for line in lines[:two + 1]), 0)

    def test_an_unknown_image_draws_only_its_link_text(self):
        out = self.page(f"![lost]({ASSET}{UB})", {UA: SHOT})
        self.assertIn("🖼 lost", out)
        self.assertEqual(out.count(CELL), 0)

    def test_a_badge_without_an_asset_uuid_is_not_an_image(self):
        out = self.page("![build](https://img.shields.io/x.svg) text", {UA: SHOT})
        self.assertNotIn("🖼", out)

    def test_a_screenshot_in_an_html_comment_is_hidden_with_the_comment(self):
        repo = "https://github.com/acme/web/blob/main/docs/old.png"
        key = jira_view.image_refs(f"![x]({repo})")[0].uuid
        images = {UA: SHOT, key: SHOT}
        bodies = (f"Summary.\n\n<!-- ![old]({ASSET}{UA}) -->\n\nDone.",
                  f'Summary.\n\n<!--\nOld screenshot:\n<img alt="old" src="{ASSET}{UA}">\nkeep for later\n-->\n\nDone.',
                  f"Summary.\n\n<!--\n![old]({repo})\n-->\n\nDone.")
        for body in bodies:
            with self.subTest(body=body):
                out = self.page(body, images)
                self.assertEqual(out.count(CELL), 0)
                self.assertNotIn("🖼", out)
                self.assertNotIn("keep for later", out)
                self.assertNotIn("-->", out)
                self.assertEqual([line.strip() for line in out.splitlines() if "Summary." in line or "Done." in line],
                                 ["Summary.", "Done."])

    def test_a_screenshot_after_a_comment_start_in_code_still_shows(self):
        body = f"Use `<!--` to start a comment.\n\n![shot]({ASSET}{UA})\n\n```\n<!--\n```\n\n![two]({ASSET}{UB})"
        out = self.page(body, {UA: SHOT, UB: {**SHOT, "id": 0x010203}})
        self.assertEqual(out.count(CELL), 36)
        self.assertIn("🖼 shot", out)
        self.assertIn("🖼 two", out)

    def test_a_body_with_no_image_draws_as_before(self):
        self.assertEqual(self.page("## Why\n\nText.", {UA: SHOT}), plain(pr_rich.render({**PR, "body": "## Why\n\nText."}, NOW)))

    def test_images_in_a_comment_and_a_review_draw_in_their_panel(self):
        comments = [{"author": {"login": "bot"}, "createdAt": "2026-12-03T08:00:00Z", "body": f"![c]({ASSET}{UA})"}]
        reviews = [{"author": {"login": "kim"}, "state": "COMMENTED", "submittedAt": "2026-12-03T09:00:00Z",
                    "body": f"Look: ![r]({ASSET}{UB})"}]
        out = self.page("x", {UA: SHOT, UB: {**SHOT, "id": 0x010203}}, comments=comments, reviews=reviews)
        self.assertEqual(out.count(CELL), 36)
        self.assertIn("🖼 r", out)

    def test_a_narrow_pane_crops_the_image_and_keeps_the_rows(self):
        out = plain(pr_rich.render({**PR, "body": f"![w]({ASSET}{UA})", "images": {UA: {**SHOT, "cols": 40}}}, NOW),
                    width=30)
        self.assertEqual(sum(1 for line in out.splitlines() if CELL in line), 3)


@unittest.skipUnless(rich, "Rich is not installed")
class PullRequestDescriptionTest(unittest.TestCase):
    def setUp(self):
        known_projects(self, "ACME")

    def draw(self, body, images=None):
        pr = {"url": URL, "title": "t", "state": "OPEN", "body": body, "images": images or {}}
        out = plain(pr_rich.render(pr, NOW), width=200)
        lines = out.splitlines()
        start = next(n for n, line in enumerate(lines) if line.startswith("Description"))
        return out, [line.strip() for line in lines[start + 1:] if line.strip()]

    def test_a_description_that_starts_with_an_indented_code_block_draws_the_code_as_written(self):
        link = f"![before]({ASSET}{UA})"
        out, lines = self.draw(f"    $ make test\n    FAILED test_login\n    {link}\n\nThe fix is below.", {UA: SHOT})
        self.assertEqual(lines, ["$ make test", "FAILED test_login", link, "The fix is below."])
        self.assertEqual((out.count(CELL), out.count("🖼")), (0, 0))

    def test_blank_lines_around_the_description_do_not_change_what_it_draws(self):
        for body in ("\n\nText\n\n", " \t\n\r\nText  \r\n\r\n"):
            with self.subTest(body=body):
                self.assertEqual(self.draw(body), self.draw("Text"))
        self.assertEqual(self.draw("\n\n    code\n")[1], ["code"])

    def test_a_description_of_only_blank_lines_says_that_there_is_no_description(self):
        for body in ("", None, "  ", "\n\n", " \t\r\n \n"):
            with self.subTest(body=body):
                self.assertEqual(self.draw(body)[1], ["No description."])


@unittest.skipUnless(rich, "Rich is not installed")
class PullRequestVideosTest(unittest.TestCase):
    CLIP = {**SHOT, "video": "/tmp/a.mp4"}

    def segments(self, body, images):
        console = Console(width=100, file=io.StringIO(), color_system="truecolor", force_terminal=True)
        return [segment for line in console.render_lines(pr_rich.body_view(body, images)) for segment in line]

    def click_of(self, segment):
        return (segment.style.meta or {}).get("@click") if segment.style else None

    def buttons_of(self, segments):
        clicks = map(self.click_of, segments)
        return [click for click in clicks if click and click.startswith(("app.play_video", "app.open_video"))]

    def test_a_video_draws_its_link_two_buttons_and_the_poster_cells(self):
        out = plain(pr_rich.body_view(f"Demo:\n{ASSET}{UA}\nAfter.", {UA: self.CLIP}))
        lines = [line for line in out.splitlines() if line.strip()]
        link = next(n for n, line in enumerate(lines) if "🎬 video" in line)
        self.assertIn("▶ Play", lines[link + 1])
        self.assertIn("Open in QuickTime", lines[link + 1])
        self.assertEqual([line.count(CELL) for line in lines[link + 2:link + 5]], [6, 6, 6])
        self.assertIn("After.", out)
        self.assertEqual(out.count(CELL), 18)

    def test_the_buttons_click_to_the_app_and_the_poster_does_not(self):
        segments = self.segments(f"{ASSET}{UA}", {UA: self.CLIP})
        self.assertEqual(self.buttons_of(segments), [f"app.play_video('{UA}')", f"app.open_video('{UA}')"])
        poster = [segment for segment in segments if CELL in segment.text]
        self.assertEqual(sum(segment.text.count(CELL) for segment in poster), 18)
        self.assertEqual([self.click_of(segment) for segment in poster if self.click_of(segment)], [])

    def test_a_video_in_a_list_item_draws_its_buttons_and_poster_inside_the_item(self):
        body = f"- First\n  {ASSET}{UA}\n- Second"
        out = plain(pr_rich.body_view(body, {UA: self.CLIP}))
        lines = [" ".join(line.split()) for line in out.splitlines() if line.strip()]
        self.assertEqual([line if CELL not in line else "<poster>" for line in lines],
                         ["• First 🎬 video", "▶ Play Open in QuickTime", "<poster>", "<poster>", "<poster>",
                          "• Second"])
        self.assertEqual(self.buttons_of(self.segments(body, {UA: self.CLIP})),
                         [f"app.play_video('{UA}')", f"app.open_video('{UA}')"])

    def test_a_video_tag_draws_its_alt_as_the_link(self):
        out = plain(pr_rich.body_view(f'<video alt="the demo" src="{ASSET}{UA}" controls></video>', {UA: self.CLIP}))
        self.assertIn("🎬 the demo", out)
        self.assertNotIn("<video", out)

    def test_an_unknown_video_draws_only_its_link(self):
        out = plain(pr_rich.body_view(f"{ASSET}{UB}", {UA: self.CLIP}))
        self.assertIn("🎬 video", out)
        self.assertNotIn("Play", out)
        self.assertEqual(out.count(CELL), 0)

    def test_an_asset_link_inside_a_sentence_stays_text(self):
        out = plain(pr_rich.body_view(f"see {ASSET}{UA} here", {UA: self.CLIP}))
        self.assertNotIn("🎬", out)
        self.assertEqual(out.count(CELL), 0)

    def test_a_video_and_an_image_in_one_body_draw_both(self):
        out = plain(pr_rich.body_view(f"![s]({ASSET}{UB})\n\n{ASSET}{UA}", {UA: self.CLIP, UB: {**SHOT, "id": 0x010203}}))
        self.assertEqual(out.count(CELL), 36)
        self.assertEqual(out.count("▶ Play"), 1)


if __name__ == "__main__":
    unittest.main()
