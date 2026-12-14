import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import jira_view
from tests.test_pr_images import A, B, URL, Fetch, FakeGh, asset, img_html, video_html


class PageStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Path(self.dir.name) / "pages"

    def test_a_page_reads_back_with_its_fetch_time_and_only_its_owner_can_read_it(self):
        jira_view.write_page(self.store, "ACME-1", 1000.5, {"key": "ACME-1"})
        self.assertEqual(jira_view.read_page(self.store, "ACME-1"), (1000.5, {"key": "ACME-1"}))
        self.assertIsNone(jira_view.read_page(self.store, "ACME-2"))
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in self.store.iterdir()], [0o600])

    def test_a_file_that_does_not_parse_or_holds_another_ref_counts_as_missing(self):
        jira_view.write_page(self.store, "ACME-1", 1000, {"key": "ACME-1"})
        [path] = self.store.iterdir()
        for text in ("{not json", "[]", json.dumps({"ref": "ACME-2", "fetched": 1000, "page": {}}),
                     json.dumps({"ref": "ACME-1", "page": {}})):
            path.write_text(text)
            self.assertIsNone(jira_view.read_page(self.store, "ACME-1"), text)

    def test_a_failed_write_raises_nothing(self):
        self.store.write_text("a file where the folder must be")
        jira_view.write_page(self.store, "ACME-1", 1000, {"key": "ACME-1"})
        self.assertIsNone(jira_view.read_page(self.store, "ACME-1"))

    def read_in_a_new_viewer(self, ref):
        read = f"import jira_view; print(jira_view.read_page(jira_view.PAGE_STORE, {ref!r}))"
        viewer = Path(jira_view.__file__).resolve().parent
        return subprocess.run([sys.executable, "-c", read], cwd=viewer, capture_output=True, text=True, check=True,
                              env={**os.environ, "TMPDIR": self.dir.name}).stdout

    def test_a_page_saved_before_the_control_character_fix_is_not_read(self):
        old = Path(self.dir.name) / "herdr-jira-view" / "pages" / "v1"
        jira_view.write_page(old, "ACME-1", 1000, {"key": "ACME-1", "fields": {"summary": "\x1b]0;title\x07"}})
        self.assertEqual(self.read_in_a_new_viewer("ACME-1"), "None\n")

    def test_a_pr_page_saved_before_the_codeowners_escape_fix_is_not_read(self):
        pages = Path(self.dir.name) / "herdr-jira-view" / "pages"
        page = {"url": URL, "code_owners": {"@acme/\x1b]0;title\x07": ["src/a.ts"]}}
        jira_view.write_page(pages / "v2", URL, 1000, page)
        self.assertEqual(self.read_in_a_new_viewer(URL), "None\n")
        jira_view.write_page(pages / f"v{jira_view.PAGE_CACHE_VERSION}", URL, 1000, {"url": URL})
        self.assertEqual(self.read_in_a_new_viewer(URL), f"(1000.0, {{'url': '{URL}'}})\n")

    def test_a_saved_pr_page_holds_no_signed_link(self):
        pr = {"url": URL, "body": f"![shot]({asset(A)})"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A)}})
        page = {**pr, "images": jira_view.pr_images(URL, pr, gh, Fetch(), Path(self.dir.name) / "images")}
        self.assertIn(A, page["images"], "the image loaded through its signed link")
        jira_view.write_page(self.store, URL, 1000, page)
        [path] = self.store.iterdir()
        self.assertNotIn("jwt=", path.read_text())


if __name__ == "__main__":
    unittest.main()


class PrivateCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / "herdr-jira-view"
        self.root.mkdir()
        self.root.chmod(0o755)

    def modes(self):
        return {str(path.relative_to(self.root)): stat.S_IMODE(path.stat().st_mode)
                for path in [self.root, *self.root.rglob("*")]}

    def test_with_umask_022_each_cache_folder_is_0700_and_each_file_0600(self):
        self.addCleanup(os.umask, os.umask(0o022))
        jira_view.private_cache(self.root)
        jira_view.write_page(self.root / "pages" / "v1", "ACME-1", 1000, {"key": "ACME-1"})
        pr = {"body": f"![a]({asset(A)})\n{asset(B)}"}
        gh = FakeGh({"/pulls/7": {"body_html": img_html(A) + video_html(B)}})
        images = jira_view.pr_images(URL, pr, gh, Fetch(), self.root / "images")
        self.assertEqual(set(images), {A, B})
        modes = self.modes()
        self.assertGreater(len(modes), 5)
        self.assertEqual({name: oct(mode) for name, mode in modes.items()
                          if mode != (0o700 if (self.root / name).is_dir() else 0o600)}, {})

    def test_the_viewer_removes_the_work_folders_that_a_quit_left_an_hour_ago_and_keeps_the_rest(self):
        images = self.root / "images"
        uuid = "55555555-5555-4555-8555-555555555555"
        names = {"left poster": f"{uuid}.goysacvl/{uuid}.mov", "left cut": f"{uuid}.frames.zzkrgctr/0001.png",
                 "live cut": f"{A}.frames.abcd1234/0001.png", "frames": f"{uuid}.frames/0001.png",
                 "video": f"{uuid}.mov", "poster": f"{uuid}.png", "marker": f"{B}.noposter"}
        for name in names.values():
            (images / name).parent.mkdir(parents=True, exist_ok=True)
            (images / name).write_bytes(b"x")
        hour_ago = time.time() - 3700
        for name in names.values():
            for path in (images / name, (images / name).parent):
                if A not in str(path):
                    os.utime(path, (hour_ago, hour_ago))
        viewer = Path(jira_view.__file__).resolve().parent
        subprocess.run([sys.executable, str(viewer / "jira-view"), "--help"], capture_output=True, check=True,
                       env={**os.environ, "TMPDIR": self.dir.name})
        left = {label for label, name in names.items() if (images / name).exists()}
        self.assertEqual(left, {"live cut", "frames", "video", "poster", "marker"})

    def test_the_viewer_makes_an_old_open_cache_private_when_it_starts(self):
        viewer = Path(jira_view.__file__).resolve().parent
        subprocess.run([sys.executable, str(viewer / "jira-view"), "--help"], capture_output=True, check=True,
                       env={**os.environ, "TMPDIR": self.dir.name})
        self.assertEqual(self.modes()["."], 0o700)
