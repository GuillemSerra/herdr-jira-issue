import io
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jira_view


class LoadSettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "settings.json"

    def tearDown(self):
        self.dir.cleanup()

    def write(self, value):
        self.path.write_text(json.dumps(value))

    def error_code(self):
        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.load_settings(self.path)
        return caught.exception.code

    def test_missing_file_names_the_example(self):
        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.load_settings(self.path)
        self.assertEqual(caught.exception.code, "no_settings")
        self.assertIn("settings.example.json", caught.exception.message)

    def test_valid_file_uses_the_default_keychain_item(self):
        self.write({"site": "https://example.atlassian.net/", "email": "me@example.com"})
        self.assertEqual(jira_view.load_settings(self.path),
                         jira_view.Settings("https://example.atlassian.net", "me@example.com", "herdr-jira"))

    def test_keychain_item_can_be_set(self):
        self.write({"site": "https://example.atlassian.net", "email": "me@example.com", "keychain_service": "my-jira"})
        self.assertEqual(jira_view.load_settings(self.path).keychain_service, "my-jira")

    def test_github_owner_is_optional_and_checked(self):
        self.write({"site": "https://example.atlassian.net", "email": "me@example.com", "github_owner": "acme-io"})
        self.assertEqual(jira_view.load_settings(self.path).github_owner, "acme-io")
        self.write({"site": "https://example.atlassian.net", "email": "me@example.com", "github_owner": "acme io;"})
        self.assertEqual(self.error_code(), "bad_settings")

    def test_site_must_be_an_https_origin(self):
        self.write({"site": "example.atlassian.net", "email": "me@example.com"})
        self.assertEqual(self.error_code(), "bad_settings")

    def test_email_is_required(self):
        self.write({"site": "https://example.atlassian.net"})
        self.assertEqual(self.error_code(), "bad_settings")

    def test_invalid_json(self):
        self.path.write_text("{")
        self.assertEqual(self.error_code(), "bad_settings")


class AddTokenCommandTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "settings.json"

    def test_the_token_goes_to_security_on_stdin_and_in_no_argv(self):
        token = "ATATT3x" + "F" * 197
        with tempfile.TemporaryDirectory() as folder:
            bin_ = Path(folder)
            (bin_ / "pbpaste").write_text(f"#!/bin/sh\nprintf '%s' '{token}'\n")
            (bin_ / "security").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {folder}/argv\ncat > {folder}/stdin\n')
            for name in ("pbpaste", "security"):
                (bin_ / name).chmod(0o700)
            command = jira_view.Settings("https://example.atlassian.net", "me@example.com").add_token_command()
            subprocess.run(["/bin/sh", "-c", command], env={"PATH": f"{folder}:/usr/bin:/bin"}, check=True)
            self.assertNotIn(token, (bin_ / "argv").read_text())
            self.assertEqual((bin_ / "stdin").read_text(),
                             f"add-generic-password -U -s herdr-jira -a me@example.com -w {token}\n")

    def test_the_token_is_stored_under_the_account_and_service_of_the_settings_for_any_email_that_loads(self):
        token = "ATATT3x-FAKE_0000="
        emails = ["me@example.com", "o'brien@example.com", "100%done@example.com", 'a"b\\c@example.com',
                  "$(touch pwned)@example.com", "a b`x`@example.com", "zoë@example.com", "%s%n@example.com"]
        services = ["herdr-jira", "my jira's %d"]
        with tempfile.TemporaryDirectory() as folder:
            bin_ = Path(folder)
            (bin_ / "pbpaste").write_text(f"#!/bin/sh\nprintf '%s' '{token}'\n")
            (bin_ / "security").write_text(f"#!/bin/sh\ncat > {folder}/stdin\n")
            for name in ("pbpaste", "security"):
                (bin_ / name).chmod(0o700)
            for shell in ("/bin/sh", "/bin/zsh"):
                for email, service in ((email, service) for email in emails for service in services):
                    with self.subTest(shell=shell, email=email, service=service):
                        self.path.write_text(json.dumps({"site": "https://example.atlassian.net", "email": email,
                                                         "keychain_service": service}))
                        command = jira_view.load_settings(self.path).add_token_command()
                        subprocess.run([shell, "-c", command], env={"PATH": f"{folder}:/usr/bin:/bin"},
                                       cwd=folder, check=True)
                        words = shlex.split((bin_ / "stdin").read_text())
                        self.assertEqual(words, ["add-generic-password", "-U", "-s", service, "-a", email,
                                                 "-w", token])
                        self.assertFalse((bin_ / "pwned").exists())

    def test_an_email_or_a_service_with_a_control_character_is_refused(self):
        for field, value in (("email", "me@example.com\nadd-generic-password"), ("email", "me\t@example.com"),
                             ("keychain_service", "herdr\njira")):
            with self.subTest(field=field):
                self.path.write_text(json.dumps({"site": "https://example.atlassian.net", "email": "me@example.com",
                                                 field: value}))
                with self.assertRaises(jira_view.JiraViewError) as caught:
                    jira_view.load_settings(self.path)
                self.assertIn(f'"{field}"', caught.exception.message)
                self.assertIn("control character", caught.exception.message)

    def test_jira_view_prints_the_command_of_its_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            viewer = Path(folder) / "viewer"
            viewer.mkdir()
            source = Path(jira_view.__file__).resolve().parent
            for name in ("jira-view", "jira_view.py", "kitty.py"):
                (viewer / name).write_bytes((source / name).read_bytes())
            settings = {"site": "https://example.atlassian.net", "email": "o'brien@example.com"}
            (Path(folder) / "settings.json").write_text(json.dumps(settings))
            proc = subprocess.run([sys.executable, "-I", str(viewer / "jira-view"), "--token-command"],
                                  capture_output=True, text=True, env={"TMPDIR": folder})
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
            self.assertEqual(proc.stdout, jira_view.Settings(**settings).add_token_command() + "\n")


class CloudIdTest(unittest.TestCase):
    def test_reads_the_cloud_id_of_the_site(self):
        asked = []

        def urlopen(url, timeout):
            asked.append(url)
            return io.BytesIO(json.dumps({"cloudId": "abc-123"}).encode())

        self.assertEqual(jira_view.cloud_id("https://unit.atlassian.net", urlopen=urlopen), "abc-123")
        self.assertEqual(asked, ["https://unit.atlassian.net/_edge/tenant_info"])

    def test_a_page_without_a_cloud_id_is_a_settings_error(self):
        def urlopen(url, timeout):
            return io.BytesIO(b"{}")

        with self.assertRaises(jira_view.JiraViewError) as caught:
            jira_view.cloud_id("https://nothing.atlassian.net", urlopen=urlopen)
        self.assertEqual(caught.exception.code, "bad_site")
