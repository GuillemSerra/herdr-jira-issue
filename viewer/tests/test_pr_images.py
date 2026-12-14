import http.client
import http.server
import io
import json
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import rich  # noqa: F401
except ImportError:
    raise unittest.SkipTest("Rich is not installed")

import jira_view
import pr_rich
from rich.console import Console

URL = "https://github.com/acme/web/pull/7"
A, B, C = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
           "33333333-3333-4333-8333-333333333333")
SIGNED_HOST = "https://private-user-images.githubusercontent.com/1/9"


def signed(uuid):
    return f"{SIGNED_HOST}-{uuid}.png?jwt=abc&amp;x=1"


def png(width, height):
    return b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", width, height) + b"\0" * 8


def gif(width, height):
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\0" * 3


def jpeg(width, height):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
    return b"\xff\xd8" + app0 + b"\xff\xc0" + struct.pack(">HBHH", 17, 8, height, width) + b"\0" * 12


def webp(width, height):
    sizes = (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", 22) + b"WEBPVP8X" + struct.pack("<I", 10) + b"\0" * 4 + sizes


def asset(uuid):
    return f"https://github.com/user-attachments/assets/{uuid}"


def img_html(uuid, src=None):
    return f'<a href="{asset(uuid)}"><img src="{src or signed(uuid)}" data-canonical-src="{asset(uuid)}"></a>'


class FakeGh:
    def __init__(self, html, size=(728, 524), fail_sips=(), fail_poster=()):
        self.html, self.size, self.fail_sips, self.fail_poster = html, size, set(fail_sips), set(fail_poster)
        self.api, self.sips, self.posters = [], [], []

    def __call__(self, argv, **kwargs):
        if argv[0] == "qlmanage":
            video = Path(argv[-1])
            self.posters.append(argv)
            if video.suffix == ".webm":
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            if any(uuid in video.name for uuid in self.fail_poster):
                return subprocess.CompletedProcess(argv, 1, "", "bad")
            (Path(argv[argv.index("-o") + 1]) / f"{video.name}.png").write_bytes(png(960, 540))
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "ffmpeg":
            self.posters.append(argv)
            if any(uuid in argv[argv.index("-i") + 1] for uuid in self.fail_poster):
                return subprocess.CompletedProcess(argv, 1, "", "bad")
            Path(argv[-1]).write_bytes(png(960, 540))
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "sips":
            out = Path(argv[argv.index("--out") + 1])
            source = Path(argv[-3] if "--out" in argv else "")
            self.sips.append(argv)
            if any(uuid in str(source) for uuid in self.fail_sips):
                return subprocess.CompletedProcess(argv, 1, "", "bad")
            out.write_bytes(png(*(self.size if "-Z" not in argv else (1600, 1152))))
            return subprocess.CompletedProcess(argv, 0, "", "")
        endpoint = argv[-1]
        self.api.append(endpoint)
        for ending, body in self.html.items():
            if endpoint.endswith(ending):
                return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")
        return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found")


class PagingGh(FakeGh):
    def __init__(self, lists, html=None):
        super().__init__(html or {})
        self.lists = lists

    def __call__(self, argv, **kwargs):
        path, _, query = argv[-1].partition("?")
        if argv[0] != "gh" or path not in self.lists:
            return super().__call__(argv, **kwargs)
        self.api.append(argv[-1])
        options = urllib.parse.parse_qs(query)
        size, page = int(options.get("per_page", ["30"])[0]), int(options.get("page", ["1"])[0])
        items = self.lists[path][(page - 1) * size:page * size]
        return subprocess.CompletedProcess(argv, 0, json.dumps(items), "")


class Fetch:
    def __init__(self, fail=()):
        self.urls, self.fail, self.limits = [], set(fail), []

    def __call__(self, url, *limits):
        self.urls.append(url)
        self.limits.append(limits)
        if any(uuid in url for uuid in self.fail):
            raise OSError("down")
        return png(728, 524)


class PrImagesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = Path(self.dir.name) / "images"

    def pr_images(self, pr, gh, fetch):
        return jira_view.pr_images(URL, pr, gh, fetch, self.cache)

    def test_a_body_with_no_image_makes_no_call(self):
        gh, fetch = FakeGh({}), Fetch()
        self.assertEqual(self.pr_images({"body": "text ![badge](https://img.shields.io/x.svg)", "comments": [
            {"body": "ok"}]}, gh, fetch), {})
        self.assertEqual((gh.api, fetch.urls), ([], []))

    def test_reads_body_html_only_of_the_bodies_with_an_image_and_fills_the_shape(self):
        pr = {"body": f"![shot]({asset(A)})", "comments": [{"body": "plain"}],
              "reviews": [{"body": f'<img width="1" src="{asset(B)}" />'}]}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A)}, "/pulls/7/reviews?per_page=100": [{"body_html": img_html(B)}]})
        fetch = Fetch()
        images = self.pr_images(pr, gh, fetch)
        self.assertEqual(sorted(gh.api), ["repos/acme/web/pulls/7", "repos/acme/web/pulls/7/reviews?per_page=100"])
        self.assertEqual(set(images), {A, B})
        one = images[A]
        self.assertEqual((one["width"], one["height"], one["cols"]), (728, 524, 80))
        self.assertTrue(0 < one["id"] < 1 << 24)
        self.assertEqual(Path(one["path"]), self.cache / f"{A}.png")
        self.assertTrue(Path(one["path"]).is_file())
        self.assertIn(f"{SIGNED_HOST}-{A}.png?jwt=abc&x=1", fetch.urls, "the &amp; of the HTML is a plain &")

    def test_a_link_to_another_host_is_not_downloaded(self):
        pr = {"body": f"![a]({asset(A)}) ![b]({asset(B)})"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A) + img_html(B, f"https://evil.example/{B}.png")}})
        fetch = Fetch()
        images = self.pr_images(pr, gh, fetch)
        self.assertEqual(set(images), {A})
        self.assertTrue(all("evil.example" not in url for url in fetch.urls))

    def test_a_link_without_https_is_not_downloaded(self):
        pr = {"body": f"![a]({asset(A)})"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A, f"http://private-user-images.githubusercontent.com/{A}.png")}})
        fetch = Fetch()
        self.assertEqual(self.pr_images(pr, gh, fetch), {})
        self.assertEqual(fetch.urls, [])

    def test_a_cached_image_is_not_downloaded_or_asked_for_again(self):
        pr = {"body": f"![a]({asset(A)})"}
        gh, fetch = FakeGh({"/pulls/7": {"body_html": img_html(A)}}), Fetch()
        self.pr_images(pr, gh, fetch)
        again_gh, again_fetch = FakeGh({}), Fetch()
        images = self.pr_images(pr, again_gh, again_fetch)
        self.assertEqual(set(images), {A})
        self.assertEqual((again_gh.api, again_fetch.urls, again_gh.sips), ([], [], []))

    def test_one_failed_image_leaves_the_others(self):
        pr = {"body": f"![a]({asset(A)}) ![b]({asset(B)}) ![c]({asset(C)})"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A) + img_html(B) + img_html(C)}}, fail_sips=[C])
        images = self.pr_images(pr, gh, Fetch(fail=[B]))
        self.assertEqual(set(images), {A})
        self.assertFalse((self.cache / f"{B}.png").exists() or (self.cache / f"{C}.png").exists())

    def test_a_download_that_stops_early_leaves_that_image_out(self):
        pr = {"body": f"![a]({asset(A)}) ![b]({asset(B)})"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A) + img_html(B)}})

        def fetch(url, *limits):
            if B in url:
                raise http.client.IncompleteRead(b"")
            return png(728, 524)

        self.assertEqual(set(self.pr_images(pr, gh, fetch)), {A})

    def test_a_body_with_30_images_runs_at_most_6_downloads_at_one_time(self):
        uuids = [f"{n:08x}-1111-4111-8111-111111111111" for n in range(30)]
        pr = {"body": "\n".join(f"![x]({asset(uuid)})" for uuid in uuids)}
        gh = FakeGh({"/pulls/7": {"body_html": "".join(img_html(uuid) for uuid in uuids)}})
        lock, running = threading.Lock(), {"now": 0, "most": 0}

        def fetch(url, *limits):
            with lock:
                running["now"] += 1
                running["most"] = max(running["most"], running["now"])
            time.sleep(0.05)
            with lock:
                running["now"] -= 1
            return png(728, 524)

        self.assertEqual(set(self.pr_images(pr, gh, fetch)), set(uuids))
        self.assertLessEqual(running["most"], 6)

    def test_a_failed_gh_call_gives_no_image_and_no_error(self):
        pr = {"body": f"![a]({asset(A)})"}
        self.assertEqual(self.pr_images(pr, FakeGh({}), Fetch()), {})

    def test_a_large_image_is_shrunk_to_1600_px(self):
        pr = {"body": f"![a]({asset(A)})"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A)}}, size=(3200, 2304))
        images = self.pr_images(pr, gh, Fetch())
        self.assertEqual((images[A]["width"], images[A]["height"]), (1600, 1152))
        self.assertEqual(sum("-Z" in argv for argv in gh.sips), 1)

    def test_an_image_above_the_pixel_limit_or_of_another_format_shows_as_its_link_without_sips(self):
        for name, data in (("png", png(16000, 16000)), ("gif", gif(9000, 9000)), ("jpeg", jpeg(10000, 5000)),
                           ("webp", webp(8000, 8000)), ("bmp", b"BM" + b"\0" * 60), ("short", b"\xff\xd8\xff")):
            with self.subTest(name):
                self.cache = Path(self.dir.name) / name
                gh = FakeGh({"/pulls/7": {"body_html": img_html(A)}})
                self.assertEqual(self.pr_images({"body": f"![a]({asset(A)})"}, gh, lambda url, *limits: data), {})
                self.assertEqual(gh.sips, [])

    def test_a_png_gif_jpeg_or_webp_under_the_pixel_limit_reaches_sips(self):
        for name, data in (("png", png(5000, 8000)), ("gif", gif(640, 480)), ("jpeg", jpeg(3840, 2160)),
                           ("webp", webp(1200, 900))):
            with self.subTest(name):
                self.cache = Path(self.dir.name) / name
                gh = FakeGh({"/pulls/7": {"body_html": img_html(A)}})
                self.assertEqual(set(self.pr_images({"body": f"![a]({asset(A)})"}, gh, lambda url, *limits: data)),
                                 {A})
                self.assertEqual(len(gh.sips), 1)

    def test_image_refs_find_html_and_markdown_and_skip_a_link_without_uuid(self):
        body = f'<img width="3" alt="one" src="{asset(A)}" />\n\n![two]({asset(B)})\n![b](https://x.io/b.svg)'
        refs = jira_view.image_refs(body)
        self.assertEqual([(r.uuid, r.kind, r.alt, r.src) for r in refs],
                         [(A, "image", "one", asset(A)), (B, "image", "two", asset(B))])


def video_html(uuid, suffix=".mp4"):
    return f'<video src="{SIGNED_HOST}-{uuid}{suffix}?jwt=abc&amp;x=1" controls></video>'


class DrawnConversationImagesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = Path(self.dir.name) / "images"
        self.uuids = [f"{n}{n}{n}{n}{n}{n}{n}{n}-1111-4111-8111-111111111111" for n in range(1, 9)]

    def comments(self, shots):
        return [{"author": {"login": f"u{n}"}, "createdAt": f"2026-11-0{n}T10:00:00Z",
                 "body": f"Shot {n}" + (f"\n![s{n}]({asset(self.uuids[n - 1])})" if n in shots else "")}
                for n in range(1, 9)]

    def load(self, pr, html):
        gh, fetch = FakeGh(html), Fetch()
        return jira_view.pr_images(URL, pr, gh, fetch, self.cache), gh, fetch

    def drawn(self, pr):
        console = Console(width=100, file=io.StringIO(), color_system=None)
        console.print(pr_rich.Group(*pr_rich.conversation(pr, None)))
        return [n for n in range(1, 9) if f"Shot {n}" in console.file.getvalue()]

    def test_the_page_downloads_only_the_screenshots_of_the_comments_that_it_draws(self):
        pr = {"body": "No shots.", "comments": self.comments(set(range(1, 9)))}
        images, gh, fetch = self.load(pr, {"/comments?per_page=100": [{"body_html": img_html(u)} for u in self.uuids]})
        self.assertEqual(self.drawn(pr), [4, 5, 6, 7, 8])
        self.assertEqual([n for n in range(1, 9) if self.uuids[n - 1] in images], [4, 5, 6, 7, 8])
        self.assertEqual((len(fetch.urls), len(gh.sips)), (5, 5))
        self.assertEqual(gh.api, ["repos/acme/web/issues/7/comments?per_page=100"])

    def test_a_screenshot_in_a_comment_that_the_page_hides_makes_no_gh_call_and_no_download(self):
        pr = {"body": "No shots.", "comments": self.comments({1})}
        images, gh, fetch = self.load(pr, {"/comments?per_page=100": [{"body_html": img_html(self.uuids[0])}]})
        self.assertEqual((images, gh.api, fetch.urls, gh.sips), ({}, [], [], []))

    def test_a_screenshot_in_a_review_that_the_page_does_not_draw_makes_no_gh_call_and_no_download(self):
        pending = {"author": {"login": "me"}, "state": "PENDING", "submittedAt": "2026-11-09T10:00:00Z",
                   "body": f"![draft]({asset(A)})"}
        old = {"author": {"login": "kim"}, "state": "COMMENTED", "submittedAt": "2026-10-01T10:00:00Z",
               "body": f"![old]({asset(B)})"}
        pr = {"body": "No shots.", "comments": self.comments(set())[1:6], "reviews": [pending, old]}
        html = {"/reviews?per_page=100": [{"body_html": img_html(A) + img_html(B)}]}
        images, gh, fetch = self.load(pr, html)
        self.assertEqual((images, gh.api, fetch.urls, gh.sips), ({}, [], [], []))

    def test_a_screenshot_in_a_review_that_the_page_draws_loads_with_one_call_for_the_reviews(self):
        review = {"author": {"login": "kim"}, "state": "COMMENTED", "submittedAt": "2026-11-09T10:00:00Z",
                  "body": f"![new]({asset(A)})"}
        pr = {"body": "No shots.", "comments": self.comments({1, 2, 8}), "reviews": [review]}
        html = {"/comments?per_page=100": [{"body_html": img_html(u)} for u in self.uuids],
                "/reviews?per_page=100": [{"body_html": img_html(A)}]}
        images, gh, fetch = self.load(pr, html)
        self.assertEqual(set(images), {A, self.uuids[7]})
        self.assertEqual(sorted(gh.api), ["repos/acme/web/issues/7/comments?per_page=100",
                                          "repos/acme/web/pulls/7/reviews?per_page=100"])


class PagedListsImagesTest(unittest.TestCase):
    COMMENTS = "repos/acme/web/issues/7/comments"
    REVIEWS = "repos/acme/web/pulls/7/reviews"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = Path(self.dir.name) / "images"

    def uuid(self, n):
        return f"{n:08d}-1111-4111-8111-111111111111"

    def comments(self, count, shots):
        pr = [{"author": {"login": f"u{n}"}, "createdAt": f"2026-11-01T{n // 60:02d}:{n % 60:02d}:00Z",
               "body": f"Comment {n}" + (f"\n![s{n}]({asset(self.uuid(n))})" if n in shots else "")}
              for n in range(1, count + 1)]
        rest = [{"body_html": img_html(self.uuid(n)) if n in shots else f"<p>Comment {n}</p>"}
                for n in range(1, count + 1)]
        return pr, rest

    def reviews(self, count, shots):
        pr = [{"author": {"login": f"r{n}"}, "state": "APPROVED" if n in shots else "COMMENTED",
               "submittedAt": f"2026-11-01T{n // 60:02d}:{n % 60:02d}:00Z",
               "body": f"LGTM\n![s{n}]({asset(self.uuid(n))})" if n in shots else ""} for n in range(1, count + 1)]
        rest = [{"body_html": img_html(self.uuid(n)) if n in shots else ""} for n in range(1, count + 1)]
        return pr, rest

    def load(self, pr, lists):
        gh, fetch = PagingGh(lists), Fetch()
        return jira_view.pr_images(URL, pr, gh, fetch, self.cache), gh, fetch

    def test_100_comments_make_the_call_for_the_first_page(self):
        comments, rest = self.comments(100, {100})
        images, gh, fetch = self.load({"body": "No shots.", "comments": comments}, {self.COMMENTS: rest})
        self.assertEqual((set(images), len(fetch.urls)), ({self.uuid(100)}, 1))
        self.assertEqual(gh.api, [f"{self.COMMENTS}?per_page=100"])

    def test_the_screenshot_of_the_newest_of_101_comments_loads_from_page_2(self):
        comments, rest = self.comments(101, {101})
        images, gh, fetch = self.load({"body": "No shots.", "comments": comments}, {self.COMMENTS: rest})
        self.assertEqual((set(images), len(fetch.urls)), ({self.uuid(101)}, 1))
        self.assertEqual(gh.api, [f"{self.COMMENTS}?per_page=100&page=2"])

    def test_the_screenshots_of_the_newest_5_of_250_comments_load_from_page_3_with_one_call(self):
        shots = set(range(246, 251))
        comments, rest = self.comments(250, shots | {1, 150})
        images, gh, fetch = self.load({"body": "No shots.", "comments": comments}, {self.COMMENTS: rest})
        self.assertEqual((set(images), len(fetch.urls)), ({self.uuid(n) for n in shots}, 5))
        self.assertEqual(gh.api, [f"{self.COMMENTS}?per_page=100&page=3"])

    def test_the_drawn_comments_on_2_pages_make_one_call_for_each_page(self):
        comments, rest = self.comments(102, {1, 98, 102})
        images, gh, fetch = self.load({"body": "No shots.", "comments": comments}, {self.COMMENTS: rest})
        self.assertEqual(set(images), {self.uuid(98), self.uuid(102)})
        self.assertEqual(sorted(gh.api), [f"{self.COMMENTS}?per_page=100", f"{self.COMMENTS}?per_page=100&page=2"])

    def test_the_screenshot_of_the_newest_of_101_reviews_loads_from_page_2(self):
        reviews, rest = self.reviews(101, {101})
        images, gh, fetch = self.load({"body": "No shots.", "reviews": reviews}, {self.REVIEWS: rest})
        self.assertEqual((set(images), len(fetch.urls)), ({self.uuid(101)}, 1))
        self.assertEqual(gh.api, [f"{self.REVIEWS}?per_page=100&page=2"])

    def test_a_drawn_review_on_page_1_asks_page_1_only_when_empty_reviews_follow_it(self):
        reviews, rest = self.reviews(250, {3})
        images, gh, fetch = self.load({"body": "No shots.", "reviews": reviews}, {self.REVIEWS: rest})
        self.assertEqual((set(images), len(fetch.urls)), ({self.uuid(3)}, 1))
        self.assertEqual(gh.api, [f"{self.REVIEWS}?per_page=100"])

    def test_a_page_that_is_in_the_cache_makes_no_call(self):
        comments, rest = self.comments(250, {250})
        pr, lists = {"body": "No shots.", "comments": comments}, {self.COMMENTS: rest}
        self.load(pr, lists)
        images, gh, fetch = self.load(pr, lists)
        self.assertEqual((set(images), gh.api, fetch.urls), ({self.uuid(250)}, [], []))


class HtmlCommentImagesTest(unittest.TestCase):
    SHOT = f"![x]({asset(A)})"

    def refs(self, body):
        return [ref.uuid for ref in jira_view.image_refs(body)]

    def test_an_image_or_a_repo_file_inside_an_html_comment_is_not_a_reference(self):
        repo = "https://github.com/acme/web/blob/main/docs/old.png"
        bodies = (f"Summary.\n\n<!-- ![old]({asset(A)}) -->\n\nDone.",
                  f'<!--\nOld screenshot:\n<img alt="old" src="{asset(A)}">\nkeep for later\n-->',
                  f"<!--\n![old]({repo})\n-->", f"Done.\n<!--\n![old]({asset(A)})", f"x <!-- ![old]({asset(A)}) --> y",
                  f"<!--\n![old]({asset(A)})\n--!>")
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.refs(body), [])
                with tempfile.TemporaryDirectory() as folder:
                    gh, fetch = FakeGh({}), Fetch()
                    self.assertEqual(jira_view.pr_images(URL, {"body": body}, gh, fetch, Path(folder)), {})
                self.assertEqual((gh.api, fetch.urls), ([], []))

    def test_an_image_next_to_an_html_comment_is_a_reference(self):
        cases = ((f"<!-- ![old]({asset(A)}) -->\n\n![new]({asset(B)})", [B]),
                 (f"![a]({asset(A)})\n<!-- c -->\n![b]({asset(B)})", [A, B]),
                 (f"<!--> ![a]({asset(A)})", []), (f"<!---> ![a]({asset(A)})", []))
        for body, uuids in cases:
            with self.subTest(body=body):
                self.assertEqual(self.refs(body), uuids)

    def test_a_comment_start_in_code_or_in_text_is_not_a_comment(self):
        bodies = (f"Use `<!--` to start a comment.\n\n{self.SHOT}", f"Use ``a `<!--` b`` here\n{self.SHOT}",
                  f"```\n<!--\n```\n\n{self.SHOT}", f"~~~html\n<!--\n~~~~\n{self.SHOT}",
                  f"   ```\n<!--\n```\n{self.SHOT}", f"Use <!-- to start a comment.\n\n{self.SHOT}",
                  f"`<!--`\n\n`<!--`\n\n{self.SHOT}")
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.refs(body), [A])

    def test_a_comment_after_code_still_hides_its_image(self):
        bodies = (f"`code`\n<!--\n{self.SHOT}\n-->", f"```\ncode\n```\n<!--\n{self.SHOT}\n-->",
                  f"Use `a` and `b`. <!-- {self.SHOT} -->", f"A ` b\n\n<!-- {self.SHOT} -->\n\nC ` d",
                  f"```\n<!--\n```\n<!--\n{self.SHOT}")
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.refs(body), [])

    def test_a_stray_or_escaped_backtick_changes_no_comment(self):
        old = f'<img alt="old" src="{asset(A)}">'
        new = f'<img alt="new" src="{asset(B)}">'
        bodies = (f"## Changes\n- Map the ` key to search\n- Screenshot: <!-- {old} -->\n"
                  f"- Rename `foo` to `bar`\n\n{new}\n",
                  f"Escape \\` in names.\n<!-- {old} -->\nUse `x` now.\n\n{new}\n",
                  f"- The ` key\n- Use `<!--` to open a comment\n- Shot: {new}\n- Close with `-->`\n")
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual([ref.alt for ref in jira_view.image_refs(body)], ["new"])

    def test_an_image_in_code_is_not_a_reference(self):
        bodies = (f"Add it:\n\n```md\n{self.SHOT}\n```\n", f"~~~\n{self.SHOT}\n~~~", f"    {self.SHOT}",
                  f"Write `{self.SHOT}` in the README.", f'```html\n<img alt="a" src="{asset(A)}">\n```',
                  f"```\n{asset(A)}\n```", f"Use `{asset(A)}` here.")
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.refs(body), [])

    def test_the_search_for_comments_takes_linear_time_on_a_hostile_body(self):
        ticks = "".join("`" * n + " " for n in range(1, 340))
        for tail, bound in (("", 0.5), (f"\n![x]({asset(A)})", 3)):
            for unit in ("<!--", "x <!-- ", "`<!--", "``` ", "```\n", "~~~a\n", "<!-->", "<!--" + ticks, ticks + "<!--",
                         "\n\n`", "`a <!-- b\n\n", "<!-- --"):
                body = (unit * 65536)[:65536 - len(tail)] + tail
                started = time.perf_counter()
                jira_view.image_refs(body)
                self.assertLess(time.perf_counter() - started, bound, f"{unit[:12]!r} x 65536 chars{tail[:1]!r}")


class PrVideosTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = Path(self.dir.name) / "images"

    def pr_images(self, pr, gh, fetch, which=lambda name: f"/bin/{name}"):
        return jira_view.pr_images(URL, pr, gh, fetch, self.cache, which=which)

    def test_image_refs_find_a_bare_asset_line_and_a_video_tag_as_videos(self):
        body = (f"intro\n{asset(A)}\nsee {asset(B)} in a sentence\n"
                f'<video src="{asset(C)}" controls></video>\n![shot]({asset(B)})\n<img src="{asset(B)}">')
        refs = jira_view.image_refs(body)
        self.assertEqual([(r.uuid, r.kind) for r in refs], [(A, "video"), (C, "video"), (B, "image"), (B, "image")])
        self.assertEqual([r.src for r in refs[:2]], [asset(A), asset(C)])

    def test_a_video_line_with_a_windows_line_end_is_a_video(self):
        body = f"intro\r\n{asset(A)}\r\noutro"
        refs = jira_view.image_refs(body)
        self.assertEqual([(r.uuid, r.kind, r.src) for r in refs], [(A, "video", asset(A))])

    def test_a_video_gets_its_poster_and_its_file(self):
        pr = {"body": f"look\n{asset(A)}\n![s]({asset(B)})"}
        gh = FakeGh({"/pulls/7": {"body_html": video_html(A) + img_html(B)}})
        fetch = Fetch()
        images = self.pr_images(pr, gh, fetch)
        self.assertEqual(set(images), {A, B})
        video = images[A]
        self.assertEqual(Path(video["path"]), self.cache / f"{A}.png")
        self.assertEqual(Path(video["video"]), self.cache / f"{A}.mp4")
        self.assertTrue(Path(video["video"]).is_file() and Path(video["path"]).is_file())
        self.assertEqual((video["width"], video["height"], video["cols"], video["rows"]), (960, 540, 80, 20))
        self.assertNotIn("video", images[B])
        self.assertIn((jira_view.VIDEO_MAX_BYTES, jira_view.VIDEO_TIMEOUT), [limits for limits in fetch.limits if limits])
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), sorted([f"{A}.png", f"{A}.mp4", f"{B}.png"]))

    def test_the_suffix_of_the_signed_link_names_the_video_file(self):
        gh = FakeGh({"/pulls/7": {"body_html": video_html(A, ".mov")}})
        images = self.pr_images({"body": asset(A)}, gh, Fetch())
        self.assertEqual(Path(images[A]["video"]), self.cache / f"{A}.mov")

    def test_a_cached_video_makes_no_call_and_no_download(self):
        pr = {"body": asset(A)}
        self.pr_images(pr, FakeGh({"/pulls/7": {"body_html": video_html(A)}}), Fetch())
        gh, fetch = FakeGh({}), Fetch()
        images = self.pr_images(pr, gh, fetch)
        self.assertEqual(Path(images[A]["video"]), self.cache / f"{A}.mp4")
        self.assertEqual((gh.api, fetch.urls, gh.posters), ([], [], []))

    def test_a_failed_poster_leaves_the_video_out_and_keeps_the_images(self):
        pr = {"body": f"{asset(A)}\n![s]({asset(B)})"}
        gh = FakeGh({"/pulls/7": {"body_html": video_html(A) + img_html(B)}}, fail_poster=[A])
        images = self.pr_images(pr, gh, Fetch())
        self.assertEqual(set(images), {B})
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), [f"{A}.noposter", f"{B}.png"])

    def test_a_webm_video_gets_its_poster_from_ffmpeg_and_plays(self):
        gh = FakeGh({"/pulls/7": {"body_html": video_html(A, ".webm")}})
        images = self.pr_images({"body": asset(A)}, gh, Fetch())
        self.assertEqual(Path(images[A]["video"]), self.cache / f"{A}.webm")
        self.assertEqual((images[A]["width"], images[A]["height"]), (960, 540))
        self.assertEqual([argv[0] for argv in gh.posters], ["ffmpeg"])

    def test_a_webm_video_without_ffmpeg_shows_its_link_without_a_download(self):
        gh, fetch = FakeGh({"/pulls/7": {"body_html": video_html(A, ".webm")}}), Fetch()
        self.assertEqual(self.pr_images({"body": asset(A)}, gh, fetch, which=lambda name: None), {})
        self.assertEqual((fetch.urls, gh.posters), ([], []))

    def test_a_video_with_no_poster_is_not_downloaded_or_asked_for_again(self):
        for suffix in (".mp4", ".webm"):
            with self.subTest(suffix):
                self.cache = Path(self.dir.name) / suffix
                pr = {"body": asset(A)}
                self.pr_images(pr, FakeGh({"/pulls/7": {"body_html": video_html(A, suffix)}}, fail_poster=[A]), Fetch())
                gh, fetch = FakeGh({"/pulls/7": {"body_html": video_html(A, suffix)}}), Fetch()
                self.assertEqual(self.pr_images(pr, gh, fetch), {})
                self.assertEqual((gh.api, fetch.urls, gh.posters), ([], [], []))

    def test_a_poster_tool_that_times_out_or_is_killed_leaves_no_marker_and_the_next_load_shows_the_video(self):
        def timeout(argv):
            raise subprocess.TimeoutExpired(argv, 30)

        def killed(argv):
            return subprocess.CompletedProcess(argv, -9, "", "")

        for failure in (timeout, killed):
            with self.subTest(failure.__name__):
                self.cache = Path(self.dir.name) / failure.__name__
                pr, html = {"body": asset(A)}, {"/pulls/7": {"body_html": video_html(A)}}
                gh = FakeGh(html)
                busy = lambda argv, **kwargs: failure(argv) if argv[0] == "qlmanage" else gh(argv, **kwargs)
                self.assertEqual(self.pr_images(pr, busy, Fetch()), {})
                self.assertEqual(list(self.cache.glob("*.noposter")), [])
                fetch = Fetch()
                images = self.pr_images(pr, FakeGh(html), fetch)
                self.assertEqual(Path(images[A]["video"]), self.cache / f"{A}.mp4")
                self.assertEqual(len(fetch.urls), 1)

    def test_a_failed_video_download_leaves_the_video_out(self):
        gh = FakeGh({"/pulls/7": {"body_html": video_html(A)}})
        self.assertEqual(self.pr_images({"body": asset(A)}, gh, Fetch(fail=[A])), {})

    def test_two_panes_that_load_one_pr_at_the_same_time_both_get_each_image_and_video(self):
        meet = {"sips": threading.Barrier(2, timeout=5), "qlmanage": threading.Barrier(2, timeout=5)}

        class Together(FakeGh):
            def __call__(self, argv, **kwargs):
                done = super().__call__(argv, **kwargs)
                if argv[0] in meet:
                    meet[argv[0]].wait()
                return done

        pr = {"body": f"![a]({asset(A)})\n{asset(B)}"}
        html = {"/pulls/7": {"body_html": img_html(A) + video_html(B)}}
        panes = [{}, {}]

        def pane(index):
            panes[index] = self.pr_images(pr, Together(html), Fetch())

        threads = [threading.Thread(target=pane, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual([sorted(found) if isinstance(found, dict) else found for found in panes], [[A, B], [A, B]])
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), [f"{A}.png", f"{B}.mp4", f"{B}.png"])


class VideoFramesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.video = Path(self.dir.name) / f"{A}.mp4"
        self.video.write_bytes(b"video")
        self.image = {"video": str(self.video), "cols": 80, "rows": 24}
        self.calls = []

    def fake_run(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0] == "ffmpeg":
            out = Path(argv[-1])
            for n in range(1, 4):
                (out.parent / (out.name % n)).write_bytes(png(640, 360))
        return subprocess.CompletedProcess(argv, 0, "", "")

    def test_cuts_one_time_and_then_reads_the_cache(self):
        first = jira_view.video_frames(self.image, self.fake_run, lambda name: "/bin/ffmpeg")
        again = jira_view.video_frames(self.image, self.fake_run, lambda name: None)
        self.assertEqual([p.name for p in first], ["0001.png", "0002.png", "0003.png"])
        self.assertEqual(again, first)
        self.assertEqual(len(self.calls), 1)
        argv = self.calls[0]
        self.assertEqual(argv[argv.index("-vf") + 1], "fps=8,scale=640:-2")
        self.assertEqual(sorted(path.name for path in self.video.parent.iterdir()), [f"{A}.frames", f"{A}.mp4"])

    def test_without_ffmpeg_it_raises_no_ffmpeg(self):
        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.video_frames(self.image, self.fake_run, lambda name: None)
        self.assertEqual(caught.exception.code, "no_ffmpeg")

    def test_a_failed_cut_raises_and_leaves_no_folder(self):
        def fail(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "bad file")
        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.video_frames(self.image, fail, lambda name: "/bin/ffmpeg")
        self.assertEqual(caught.exception.code, "ffmpeg_failed")
        self.assertEqual([path.name for path in self.video.parent.iterdir()], [f"{A}.mp4"])

    def test_two_panes_that_cut_one_video_at_the_same_time_both_play_it(self):
        meet = threading.Barrier(2, timeout=5)

        def together(argv, **kwargs):
            done = self.fake_run(argv, **kwargs)
            meet.wait()
            return done

        panes = [[], []]

        def pane(index):
            frames = jira_view.video_frames(self.image, together, lambda name: "/bin/ffmpeg")
            panes[index] = [path.name for path in frames]

        threads = [threading.Thread(target=pane, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(panes, [["0001.png", "0002.png", "0003.png"]] * 2)
        self.assertEqual(sorted(path.name for path in self.video.parent.iterdir()), [f"{A}.frames", f"{A}.mp4"])

    def test_a_stale_frames_folder_without_frames_is_cut_again(self):
        stale = self.video.parent / f"{A}.frames"
        stale.mkdir()
        (stale / "notes.txt").write_text("left over")
        frames = jira_view.video_frames(self.image, self.fake_run, lambda name: "/bin/ffmpeg")
        self.assertEqual([path.name for path in frames], ["0001.png", "0002.png", "0003.png"])


if __name__ == "__main__":
    unittest.main()


BRANCH = "chore/ACME-480-pr-media"
VIDEO_PATH = ".pr-media/acme-480/e3-idle.mp4"
GIF_PATH = ".pr-media/acme-480/e3-countdown.gif"
REPO = "https://github.com/acme/web"
VIDEO_LINK = f"{REPO}/blob/{BRANCH}/{VIDEO_PATH}?raw=true"
GIF_LINK = f"{REPO}/blob/{BRANCH}/{GIF_PATH}?raw=true"
REPO_BODY = f"Video: {VIDEO_LINK}\n![]({GIF_LINK})\n"
DOWNLOAD_HOST = "https://raw.githubusercontent.com/acme/web/sha"


class RepoGh(FakeGh):
    def __init__(self, **kwargs):
        super().__init__({}, **kwargs)
        self.contents = []

    def __call__(self, argv, **kwargs):
        endpoint = argv[-1]
        if "/contents/" not in endpoint:
            return super().__call__(argv, **kwargs)
        self.api.append(endpoint)
        self.contents.append(endpoint)
        if "ref=chore%2FACME-480-pr-media" not in endpoint:
            return subprocess.CompletedProcess(argv, 1, "", "No commit found for the ref chore (HTTP 404)")
        path = endpoint.split("/contents/")[1].split("?")[0]
        body = {"type": "file", "size": 9, "download_url": f"{DOWNLOAD_HOST}/{path}?token=secret"}
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")


class RepoFileRefsTest(unittest.TestCase):
    def test_a_repo_video_and_a_repo_image_are_references_with_a_stable_key(self):
        refs = jira_view.image_refs(REPO_BODY)
        video_key = jira_view.repo_key("acme", "web", f"{BRANCH}/{VIDEO_PATH}")
        gif_key = jira_view.repo_key("acme", "web", f"{BRANCH}/{GIF_PATH}")
        self.assertEqual([(r.uuid, r.kind) for r in refs], [(video_key, "video"), (gif_key, "image")])
        self.assertEqual([r.src for r in refs], [VIDEO_LINK, GIF_LINK])
        self.assertRegex(video_key, jira_view.UUID_RE)

    def test_the_forms_of_one_file_link_have_one_key(self):
        forms = [f"{REPO}/blob/{BRANCH}/{GIF_PATH}", f"{REPO}/raw/{BRANCH}/{GIF_PATH}",
                 f"https://raw.githubusercontent.com/acme/web/{BRANCH}/{GIF_PATH}?token=x"]
        keys = {jira_view.image_refs(f"![]({form})")[0].uuid for form in forms}
        self.assertEqual(len(keys), 1)

    def test_a_bare_repo_image_link_in_a_sentence_is_not_a_reference(self):
        self.assertEqual(jira_view.image_refs(f"see {REPO}/blob/main/a/shot.png for it"), [])

    def test_a_bare_repo_video_link_in_a_sentence_ends_before_the_full_stop(self):
        body = f"Watch {REPO}/blob/main/a/clip.mp4?raw=true."
        refs = jira_view.image_refs(body)
        self.assertEqual([(r.kind, r.src) for r in refs], [("video", f"{REPO}/blob/main/a/clip.mp4?raw=true")])

    def test_a_repo_video_link_in_a_markdown_link_or_an_attribute_is_not_a_bare_match(self):
        link = f"{REPO}/blob/main/a/clip.mp4"
        self.assertEqual(jira_view.image_refs(f"[clip]({link})"), [])
        self.assertEqual(jira_view.image_refs(f'<a href="{link}">clip</a>'), [])
        self.assertEqual(jira_view.image_refs(f"<{link}>"), [])

    def test_other_suffixes_and_hosts_are_not_references(self):
        self.assertEqual(jira_view.image_refs(f"![]({REPO}/blob/main/a/notes.txt)\n![](https://example.com/a.png)"), [])

    def test_a_repo_link_with_a_dot_dot_dot_or_empty_segment_makes_no_gh_call(self):
        links = ["https://github.com/acme/web/blob/main/../../../../user/emails/a.png",
                 "https://github.com/acme/web/blob/main/%2e%2e/%2E%2E/orgs/x/members/a.png",
                 "https://raw.githubusercontent.com/acme/web/main/./a.png",
                 "https://github.com/acme/web/blob/main//a.png",
                 "https://github.com/acme/../blob/main/a.png",
                 "https://github.com/%2e%2e/web/blob/main/a.png",
                 "https://github.com/acme%2F../web/blob/main/a.png"]
        body = "\n".join(f"![x]({link})" for link in links)
        self.assertEqual(jira_view.image_refs(body), [])
        gh = FakeGh({})
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(jira_view.pr_images(URL, {"body": body}, gh, Fetch(), Path(folder)), {})
        self.assertEqual(gh.api, [])

    def test_image_refs_take_linear_time_on_a_hostile_body(self):
        for tail, bound in (("", 0.5), (f"\n{asset(A)}", 3)):
            for size in (8192, 65536):
                for unit in ("![x](a", "![x](<a", "![", "![x](a b", "<img ", "<video "):
                    body = (unit * size)[:size - len(tail)] + tail
                    started = time.perf_counter()
                    jira_view.image_refs(body)
                    self.assertLess(time.perf_counter() - started, bound, f"{unit!r} x {size} chars{tail[:1]!r}")

    def test_the_asset_rules_still_hold(self):
        refs = jira_view.image_refs(f"![]({asset(A)})\n{asset(B)}")
        self.assertEqual([(r.uuid, r.kind) for r in refs], [(A, "image"), (B, "video")])


class RepoFilesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = Path(self.dir.name) / "images"
        self.pr = {"body": REPO_BODY}

    def load(self, gh, fetch):
        return jira_view.pr_images(URL, self.pr, gh, fetch, self.cache)

    def test_the_branch_with_a_slash_is_found_and_both_files_load(self):
        gh, fetch = RepoGh(), Fetch()
        images = self.load(gh, fetch)
        video_key = jira_view.repo_key("acme", "web", f"{BRANCH}/{VIDEO_PATH}")
        gif_key = jira_view.repo_key("acme", "web", f"{BRANCH}/{GIF_PATH}")
        self.assertEqual(set(images), {video_key, gif_key})
        self.assertEqual(Path(images[video_key]["video"]), self.cache / f"{video_key}.mp4")
        self.assertTrue(Path(images[video_key]["video"]).is_file() and Path(images[video_key]["path"]).is_file())
        self.assertNotIn("video", images[gif_key])
        self.assertTrue(Path(images[gif_key]["path"]).is_file())
        self.assertEqual(sorted(url.split("?")[0] for url in fetch.urls),
                         sorted([f"{DOWNLOAD_HOST}/{VIDEO_PATH}", f"{DOWNLOAD_HOST}/{GIF_PATH}"]))
        self.assertTrue(any(c.endswith("?ref=chore") for c in gh.contents))
        self.assertEqual(sum(c.endswith("?ref=chore%2FACME-480-pr-media") for c in gh.contents), 2)

    def test_the_branch_of_a_repo_is_found_one_time_for_all_its_files(self):
        gh = RepoGh()
        self.pr = {"body": "\n".join(f"![]({REPO}/blob/{BRANCH}/shots/{n}.png)" for n in range(5))}
        self.assertEqual(len(self.load(gh, Fetch())), 5)
        self.assertEqual(sum(c.endswith("?ref=chore") for c in gh.contents), 1)
        self.assertEqual(len(gh.contents), 6)

    def test_a_page_shows_at_most_20_repo_files_and_asks_gh_only_for_those(self):
        gh = RepoGh()
        self.pr = {"body": "\n".join(f"![]({REPO}/blob/{BRANCH}/shots/{n}.png)" for n in range(300)),
                   "comments": [{"body": f"![]({REPO}/blob/{BRANCH}/shots/0.png)"}]}
        images = self.load(gh, Fetch())
        first = [jira_view.repo_key("acme", "web", f"{BRANCH}/shots/{n}.png") for n in range(20)]
        self.assertEqual(set(images), set(first))
        self.assertLessEqual(len(gh.contents), 21)

    def test_the_20_repo_files_of_a_page_are_the_first_20_in_the_order_that_the_page_draws_them(self):
        def link(name):
            return f"![]({REPO}/blob/{BRANCH}/shots/{name}.png)"

        review = {"state": "COMMENTED", "submittedAt": "2026-11-02T10:00:00Z", "body": "\n".join(map(link, range(20)))}
        comment = {"createdAt": "2026-11-01T10:00:00Z", "body": link("late")}
        self.pr = {"body": "", "comments": [comment], "reviews": [review]}
        images = self.load(RepoGh(), Fetch())
        self.assertEqual(set(images), {jira_view.repo_key("acme", "web", f"{BRANCH}/shots/{n}.png") for n in range(20)})

    def test_a_body_with_only_repo_files_reads_no_body_html(self):
        gh = RepoGh()
        self.load(gh, Fetch())
        self.assertEqual([c for c in gh.api if "/contents/" not in c], [])

    def test_cached_files_make_no_gh_call_and_no_download(self):
        self.load(RepoGh(), Fetch())
        gh, fetch = RepoGh(), Fetch()
        self.assertEqual(len(self.load(gh, fetch)), 2)
        self.assertEqual((gh.api, fetch.urls), ([], []))

    def test_a_file_with_no_branch_split_that_answers_is_left_out(self):
        gh = RepoGh()
        self.pr = {"body": f"![]({REPO}/blob/no/such/branch/dir/shot.png)"}
        self.assertEqual(self.load(gh, Fetch()), {})
        self.assertLessEqual(len(gh.contents), 4)

    def test_a_download_link_of_another_host_is_not_downloaded(self):
        class Evil(RepoGh):
            def __call__(self, argv, **kwargs):
                done = super().__call__(argv, **kwargs)
                if "/contents/" in argv[-1] and done.returncode == 0:
                    body = {"type": "file", "download_url": "https://evil.example/x.png"}
                    return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")
                return done
        fetch = Fetch()
        self.assertEqual(self.load(Evil(), fetch), {})
        self.assertEqual(fetch.urls, [])

    def test_a_saved_page_holds_no_signed_link(self):
        images = self.load(RepoGh(), Fetch())
        store = Path(self.dir.name) / "pages"
        jira_view.write_page(store, URL, 1000, {"images": images})
        saved = "".join(path.read_text() for path in store.iterdir())
        self.assertNotIn("token=", saved)
        self.assertIn(next(iter(images)), saved)


class RedirectTest(unittest.TestCase):
    def follow(self, target):
        request = urllib.request.Request("https://github.com/acme/web/raw/main/a.png")
        return jira_view._SameHosts().redirect_request(request, None, 302, "Found", {}, target)

    def test_a_redirect_stays_on_https_and_on_the_image_hosts(self):
        target = "https://objects.githubusercontent.com/a.png"
        self.assertEqual(self.follow(target).full_url, target)
        for target in ("http://objects.githubusercontent.com/a.png", "http://github.com/acme/web/raw/main/a.png",
                       "ftp://github.com/a.png", "https://evil.example/a.png"):
            with self.assertRaises(urllib.error.URLError):
                self.follow(target)


class Trickle(http.server.BaseHTTPRequestHandler):
    pause = 0.1

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "30")
        self.end_headers()
        try:
            for _ in range(30):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(self.pause)
        except OSError:
            pass

    def log_message(self, *args):
        pass


class Fast(Trickle):
    pause = 0


class DownloadTest(unittest.TestCase):
    def serve(self, handler):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/a.png"

    def test_a_slow_answer_stops_at_the_time_limit_of_the_whole_download(self):
        url = self.serve(Trickle)
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            jira_view.download(url, limit=1000, timeout=0.5)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_an_answer_in_time_gives_its_bytes_and_one_over_the_limit_raises(self):
        url = self.serve(Fast)
        self.assertEqual(jira_view.download(url, limit=30, timeout=5), b"x" * 30)
        with self.assertRaises(ValueError):
            jira_view.download(url, limit=29, timeout=5)
