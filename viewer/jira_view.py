from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import html
import http.client
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid as uuidlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import kitty

SECURITY_WORD_RE = re.compile(r"[A-Za-z0-9@._+-]")
SETTINGS_LINE_RE = re.compile(r"[\x00-\x1f\x7f]")
SETTINGS_FILE = Path(__file__).resolve().parent.parent / "settings.json"
DEFAULT_KEYCHAIN_SERVICE = "herdr-jira"
FIELDS = "summary,status,assignee,priority,parent,subtasks,description,comment,issuelinks,issuetype,labels,updated"
KEYCHAIN_NOT_FOUND = 44
COMMENT_COUNT = 5
DEFAULT_INTERVAL = 7200
KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")
SITE_RE = re.compile(r"https://[A-Za-z0-9.-]+")
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
TEAM_RE = re.compile(r"@[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_-]+")
WEB_URL_RE = re.compile(r"https?://", re.IGNORECASE)
NETWORK_ERRORS = (OSError, http.client.HTTPException)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class Entry(NamedTuple):
    kind: str
    item: dict
    index: int


class Conversation(NamedTuple):
    shown: list[Entry]
    total: int


def drawn_conversation(pr: dict) -> Conversation:
    comments = [Entry("comment", item, at) for at, item in enumerate(pr.get("comments") or [])]
    reviews = [Entry("review", item, at) for at, item in enumerate(pr.get("reviews") or [])
               if item.get("state") != "PENDING" and str(item.get("body") or "").strip()]
    entries = sorted(comments + reviews,
                     key=lambda entry: str(entry.item.get("createdAt") or entry.item.get("submittedAt") or ""))
    return Conversation(entries[-COMMENT_COUNT:][::-1], len(entries))


class _SameSite(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        here, there = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (there.scheme, there.hostname, there.port) != (here.scheme, here.hostname, here.port):
            raise urllib.error.URLError(f"redirect refused: {there.scheme}://{there.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


jira_open = urllib.request.build_opener(_SameSite).open


@dataclass(frozen=True)
class Settings:
    site: str
    email: str
    keychain_service: str = DEFAULT_KEYCHAIN_SERVICE
    github_owner: str = ""

    def browse_url(self, key: str) -> str:
        return f"{self.site}/browse/{key}"

    def add_token_command(self) -> str:
        # The -w prompt cuts input at 128 characters, and an Atlassian token can be longer, so read the clipboard.
        # printf is a shell builtin, so the token reaches `security -i` on stdin and is in the argv of no process.
        # `security -i` splits a line at spaces and quotes, and a backslash keeps the next character as it is.
        def word(value: str) -> str:
            escaped = "".join(f"\\{char}" if char.isascii() and not SECURITY_WORD_RE.fullmatch(char) else char
                              for char in value)
            return escaped.replace("\\", "\\\\").replace("%", "%%")

        line = f"add-generic-password -U -s {word(self.keychain_service)} -a {word(self.email)} -w %s\\n"
        return f'printf {shlex.quote(line)} "$(pbpaste)" | security -i'


SETTINGS: Settings | None = None


def configure(settings: Settings) -> None:
    global SETTINGS
    SETTINGS = settings


def settings() -> Settings:
    if SETTINGS is None:
        raise RuntimeError("jira_view.configure() must run before the viewer uses the settings.")
    return SETTINGS


def browse_url(key: str) -> str:
    return settings().browse_url(key)


def is_web_url(url: str) -> bool:
    return bool(WEB_URL_RE.match(url))


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    example = path.with_name("settings.example.json")
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise JiraViewError("no_settings", f"No settings file at {path}. Copy {example.name} to {path.name} "
                                           "and put your Jira site and email in it.") from None
    except (OSError, ValueError) as exc:
        raise JiraViewError("bad_settings", f"The settings file {path} is not valid JSON: {exc}.") from None
    if not isinstance(raw, dict):
        raise JiraViewError("bad_settings", f"The settings file {path} must hold one JSON object.")
    site = str(raw.get("site") or "").strip().rstrip("/")
    email = str(raw.get("email") or "").strip()
    service = str(raw.get("keychain_service") or DEFAULT_KEYCHAIN_SERVICE).strip()
    owner = str(raw.get("github_owner") or "").strip()
    if not SITE_RE.fullmatch(site):
        raise JiraViewError("bad_settings", f'"site" in {path} must look like https://<name>.atlassian.net.')
    if "@" not in email:
        raise JiraViewError("bad_settings", f'"email" in {path} must be the email of your Jira account.')
    for field, value in (("email", email), ("keychain_service", service)):
        if SETTINGS_LINE_RE.search(value):
            raise JiraViewError("bad_settings", f'"{field}" in {path} must not hold a control character, such as a '
                                                "line break or a tab.")
    if owner and not OWNER_RE.fullmatch(owner):
        raise JiraViewError("bad_settings", f'"github_owner" in {path} must be a GitHub user or organization name.')
    return Settings(site=site, email=email, keychain_service=service, github_owner=owner)


def missing_token_line() -> str:
    return (f"No Jira token in the Keychain. Copy a read-only API token, then run "
            f"`{settings().add_token_command()}`. This pane tries again at each refresh.")


UV_REQUIREMENTS = ("rich>=14,<15", "textual>=8,<9")
RICH_RESTART_ENV = "HERDR_JIRA_VIEW_UV"


def rich_command(argv: list[str], environ: dict, which=shutil.which,
                 requirements=UV_REQUIREMENTS) -> list[str] | None:
    uv = which("uv")
    if not uv or environ.get(RICH_RESTART_ENV):
        return None
    options = [part for requirement in requirements for part in ("--with", requirement)]
    return [uv, "run", "--quiet", "--no-project", "--no-config", *options, "python3", *argv]


def drop_controls(value):
    if isinstance(value, str):
        return CONTROL_RE.sub("", value)
    if isinstance(value, list):
        return [drop_controls(item) for item in value]
    if isinstance(value, dict):
        return {key: drop_controls(item) for key, item in value.items()}
    return value


class Secret(str):
    def __repr__(self) -> str:
        return "'<hidden>'"

    def __getitem__(self, index) -> Secret:
        return Secret(super().__getitem__(index))


class JiraViewError(Exception):
    def __init__(self, code: str, message: str):
        message = drop_controls(message)
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_key(raw: str) -> str:
    key = raw.strip().upper()
    if not KEY_RE.fullmatch(key):
        raise JiraViewError("invalid_key", f"Jira key {raw!r} must look like ACME-330.")
    return key


def read_token(run=subprocess.run) -> str:
    s = settings()
    proc = run(["security", "find-generic-password", "-s", s.keychain_service, "-a", s.email, "-w"],
               capture_output=True, text=True)
    if proc.returncode == KEYCHAIN_NOT_FOUND:
        raise JiraViewError("no_token", missing_token_line())
    if proc.returncode != 0 or not proc.stdout.strip():
        raise JiraViewError("keychain_failed", f"The Keychain read of {s.keychain_service} failed "
                                               f"(exit {proc.returncode}). Unlock the login keychain.")
    return Secret(proc.stdout.strip())


_CLOUD_IDS: dict[str, str] = {}


def cloud_id(site: str, *, urlopen=jira_open) -> str:
    if site not in _CLOUD_IDS:
        try:
            with urlopen(f"{site}/_edge/tenant_info", timeout=20) as response:
                _CLOUD_IDS[site] = json.loads(response.read().decode())["cloudId"]
        except NETWORK_ERRORS as exc:
            raise JiraViewError("network", f"Jira is not reachable: {getattr(exc, 'reason', exc)}.") from None
        except (ValueError, KeyError, TypeError):
            raise JiraViewError("bad_site", f"{site} gave no cloud id. Check \"site\" in the settings file.") from None
    return _CLOUD_IDS[site]


DEV_SUMMARY_TYPE = ":devsummarycf"
_DEV_FIELDS: dict[str, str | None] = {}


def development_field(api_base: str, headers: dict, *, urlopen=jira_open) -> str | None:
    if api_base not in _DEV_FIELDS:
        try:
            with urlopen(urllib.request.Request(f"{api_base}/field", headers=headers), timeout=20) as response:
                found = [field.get("id") for field in json.loads(response.read().decode())
                         if str((field.get("schema") or {}).get("custom", "")).endswith(DEV_SUMMARY_TYPE)]
        except (*NETWORK_ERRORS, ValueError, AttributeError, TypeError):
            return None
        _DEV_FIELDS[api_base] = found[0] if found else None
    return _DEV_FIELDS[api_base]


PROJECT_PAGE_SIZE = 100
PROJECT_PAGE_LIMIT = 10
PROJECT_TIME_LIMIT = 5.0
PROJECT_RETRY_AFTER = DEFAULT_INTERVAL - 300
PROJECT_RE = re.compile(r"[A-Z][A-Z0-9_]+")
PROJECTS: set[str] = set()
_PROJECT_KEYS: dict[str, tuple[frozenset[str], float | None, int]] = {}


def project_keys(api_base: str, headers: dict, *, urlopen=jira_open,
                 clock=time.monotonic) -> frozenset[str]:
    known, retry_at, start = _PROJECT_KEYS.get(api_base, (frozenset(), float("-inf"), 0))
    if retry_at is not None and clock() >= retry_at:
        found, complete, start = search_projects(api_base, headers, urlopen, clock, start)
        known |= found
        _PROJECT_KEYS[api_base] = (known, None if complete else clock() + PROJECT_RETRY_AFTER, start)
    return known


def search_projects(api_base: str, headers: dict, urlopen, clock, start: int = 0) -> tuple[frozenset[str], bool, int]:
    found: set[str] = set()
    deadline = clock() + PROJECT_TIME_LIMIT
    try:
        for _ in range(PROJECT_PAGE_LIMIT):
            left = deadline - clock()
            if left <= 0:
                break
            url = f"{api_base}/project/search?maxResults={PROJECT_PAGE_SIZE}&startAt={start}"
            with urlopen(urllib.request.Request(url, headers=headers), timeout=left) as response:
                answer = json.loads(response.read().decode())
            found.update(str(project.get("key")) for project in answer["values"])
            if answer.get("isLast") is True:
                return _project_set(found), True, start
            if not answer["values"]:
                break
            start += len(answer["values"])
    except (*NETWORK_ERRORS, ValueError, KeyError, AttributeError, TypeError):
        pass
    return _project_set(found), False, start


def _project_set(found: set[str]) -> frozenset[str]:
    return frozenset(key for key in found if PROJECT_RE.fullmatch(key))


def seen_projects(page: dict) -> set[str]:
    fields = page.get("fields") if isinstance(page.get("fields"), dict) else {}
    subtasks = fields.get("subtasks") if isinstance(fields.get("subtasks"), list) else []
    links = fields.get("issuelinks") if isinstance(fields.get("issuelinks"), list) else []
    linked = [link.get(side) for link in links if isinstance(link, dict) for side in ("inwardIssue", "outwardIssue")]
    children = page.get("children") if isinstance(page.get("children"), list) else []
    items = [page, fields.get("parent"), *subtasks, *children, *linked]
    return {item["key"].rsplit("-", 1)[0] for item in items
            if isinstance(item, dict) and KEY_RE.fullmatch(str(item.get("key")))}


def parse_development(raw: object) -> dict[str, dict]:
    """The Development field value to {category: overall counts}. The value is a string that ends with
    `json={...}}`; the JSON holds cachedValue.summary.<category>.overall. Returns {} for anything else."""
    if not isinstance(raw, str) or "json=" not in raw:
        return {}
    try:
        summary = json.loads(raw[raw.index("json=") + len("json="):-1])["cachedValue"]["summary"]
    except (ValueError, KeyError, TypeError):
        return {}
    if not isinstance(summary, dict):
        return {}
    return {category: value["overall"] for category, value in summary.items()
            if isinstance(value, dict) and isinstance(value.get("overall"), dict)
            and value["overall"].get("count")}


CHILD_FIELDS = "summary,status,issuetype,assignee"
CHILD_PAGE_SIZE = 100
CHILD_PAGE_LIMIT = 5
CHILD_TIME_LIMIT = 20.0


def child_search(key: str, api_base: str, headers: dict, urlopen, clock=time.monotonic) -> tuple[list[dict], bool]:
    """The issues whose parent is `key`, in rank order, and whether the page limit cut the list. All the pages
    together get CHILD_TIME_LIMIT seconds, the same as the issue request, so the search never holds the page longer."""
    deadline = clock() + CHILD_TIME_LIMIT
    jql = urllib.parse.quote(f"parent = {key} ORDER BY rank", safe="")
    base = f"{api_base}/search/jql?jql={jql}&fields={CHILD_FIELDS}&maxResults={CHILD_PAGE_SIZE}"
    found: list[dict] = []
    token = ""
    for _ in range(CHILD_PAGE_LIMIT):
        left = deadline - clock()
        if left <= 0:
            raise TimeoutError("the child search took too long")
        url = f"{base}&nextPageToken={urllib.parse.quote(token, safe='')}" if token else base
        with urlopen(urllib.request.Request(url, headers=headers), timeout=left) as response:
            answer = json.loads(response.read().decode())
        if not isinstance(answer["issues"], list):
            raise TypeError("issues is not a list")
        found += [item for item in answer["issues"] if isinstance(item, dict)]
        token = answer.get("nextPageToken")
        if answer.get("isLast") is True or not token:
            return found, False
    return found, True


def children_of(key: str, api_base: str, headers: dict, urlopen) -> dict:
    try:
        found, more = child_search(key, api_base, headers, urlopen)
    except urllib.error.HTTPError as exc:
        error = f"Jira returned {exc.code} for the child search."
    except NETWORK_ERRORS as exc:
        error = f"Jira is not reachable: {getattr(exc, 'reason', exc)}."
    except (ValueError, KeyError, TypeError, AttributeError):
        error = "Jira gave a child search answer that is not valid."
    else:
        return {"children": found, "children_more": more}
    return {"children": [], "children_error": error}


def fetch(key: str, *, token: str, urlopen=jira_open) -> dict:
    if not KEY_RE.fullmatch(key):
        raise JiraViewError("invalid_key", f"Jira key {key!r} must look like ACME-330.")
    s = settings()
    # A scoped token works only through the API gateway, not through the site URL.
    api_base = f"https://api.atlassian.com/ex/jira/{cloud_id(s.site, urlopen=urlopen)}/rest/api/3"
    basic = Secret(base64.b64encode(f"{s.email}:{token}".encode()).decode())
    headers = {"Authorization": Secret(f"Basic {basic}"), "Accept": "application/json"}
    dev_field = development_field(api_base, headers, urlopen=urlopen)
    fields = f"{FIELDS},{dev_field}" if dev_field else FIELDS
    url = f"{api_base}/issue/{urllib.parse.quote(key)}?fields={fields}"
    request = urllib.request.Request(url, headers=headers)
    searching = ThreadPoolExecutor(max_workers=1)
    child_result = searching.submit(children_of, key, api_base, headers, urlopen)
    searching.shutdown(wait=False)
    try:
        with urlopen(request, timeout=20) as response:
            issue = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise JiraViewError("token_expired", f"Jira returned 401. The token is expired or wrong. "
                                                 f"Renew the {s.keychain_service} Keychain item.") from None
        if exc.code in (403, 404):
            raise JiraViewError("not_found", f"Jira returned {exc.code} for {key}. The issue does not exist, "
                                             "or the token cannot read it.") from None
        raise JiraViewError("jira_failed", f"Jira returned {exc.code} for {key}.") from None
    except NETWORK_ERRORS as exc:
        raise JiraViewError("network", f"Jira is not reachable: {getattr(exc, 'reason', exc)}.") from None
    except ValueError:
        raise JiraViewError("bad_response", "Jira returned a response that is not JSON.") from None
    if not isinstance(issue, dict) or not isinstance(issue.get("fields"), dict):
        raise JiraViewError("bad_response", f"Jira returned no issue for {key}.")
    issue["development"] = parse_development(issue["fields"].get(dev_field))
    issue.update(child_result.result())
    subtask_keys = {sub.get("key") for sub in issue["fields"].get("subtasks") or [] if isinstance(sub, dict)}
    issue["children"] = [child for child in issue["children"] if child.get("key") not in subtask_keys]
    issue = drop_controls(issue)
    PROJECTS.update(project_keys(api_base, headers, urlopen=urlopen), seen_projects(issue))
    return issue


PAGE_CACHE_VERSION = 3
CACHE = Path(tempfile.gettempdir()) / "herdr-jira-view"
PAGE_STORE = CACHE / "pages" / f"v{PAGE_CACHE_VERSION}"
WORK_MAX_AGE = 3600


def private_cache(root: Path = CACHE) -> None:
    os.umask(0o077)
    with contextlib.suppress(OSError):
        root.chmod(0o700)
    now = time.time()
    with contextlib.suppress(OSError), os.scandir(root / "images") as entries:
        for entry in entries:
            if (entry.is_dir(follow_symlinks=False) and not entry.name.endswith(".frames")
                    and now - entry.stat(follow_symlinks=False).st_mtime > WORK_MAX_AGE):
                shutil.rmtree(entry.path, ignore_errors=True)


def _page_file(store: Path, ref: str) -> Path:
    return store / f"{hashlib.sha256(ref.encode()).hexdigest()}.json"


def read_page(store: Path, ref: str) -> tuple[float, dict] | None:
    try:
        saved = json.loads(_page_file(store, ref).read_text())
        if saved["ref"] == ref and isinstance(saved["page"], dict):
            return float(saved["fetched"]), saved["page"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def forget_page(store: Path, ref: str) -> None:
    with contextlib.suppress(OSError):
        _page_file(store, ref).unlink(missing_ok=True)


def write_page(store: Path, ref: str, fetched: float, page: dict) -> None:
    try:
        text = json.dumps({"ref": ref, "fetched": fetched, "page": page})
        store.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, part = tempfile.mkstemp(dir=store, suffix=".part")
        try:
            with os.fdopen(handle, "w") as out:
                out.write(text)
            os.replace(part, _page_file(store, ref))
        finally:
            Path(part).unlink(missing_ok=True)
    except (OSError, TypeError, ValueError):
        pass


# Pull requests from GitHub, through the gh CLI and its own login. Jira has the PR links only in its
# dev-status API, and a scoped token cannot read it.

PR_LIMIT = 5
PR_SEARCH_FIELDS = "number,title,body,url,state,isDraft,repository,updatedAt,author"
PR_VIEW_FIELDS = "state,headRefName,baseRefName,reviewDecision,additions,deletions,changedFiles,statusCheckRollup"


PR_PAGE_FIELDS = ("number,title,url,state,isDraft,author,body,headRefName,baseRefName,additions,deletions,"
                  "changedFiles,files,commits,reviewDecision,reviews,reviewRequests,comments,statusCheckRollup,"
                  "labels,createdAt,updatedAt,mergedAt,mergeable")
PR_URL_RE = re.compile(r"https://github\.com/([\w-]+)/((?!\.\.?/)[\w.-]+)/pull/([0-9]+)")
# GitHub reads the first of these files that exists on the base branch.
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")


def _gh(args: list[str], run, timeout: int = 30) -> str:
    proc = run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        last = (proc.stderr or "").strip().splitlines()[-1:]
        raise JiraViewError("gh_failed", f"gh failed: {last[0]}" if last else f"gh exited {proc.returncode}.")
    return drop_controls(proc.stdout)


def _gh_json(args: list[str], run) -> object:
    return drop_controls(json.loads(_gh(args, run)))


GH_ERRORS = (JiraViewError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired)


def is_pr(ref: str) -> bool:
    return bool(PR_URL_RE.fullmatch(ref))


def pr_label(url: str) -> str:
    match = PR_URL_RE.fullmatch(url)
    return f"{match.group(2)}#{match.group(3)}" if match else url


def pr_diff(url: str, run) -> dict:
    try:
        return {"diff": _gh(["pr", "diff", url], run, 60)}
    except JiraViewError as exc:
        error = exc.message
    except subprocess.TimeoutExpired:
        error = "gh took too long for the diff."
    except OSError as exc:
        error = drop_controls(f"gh failed: {exc}")
    return {"diff": "", "diff_error": error}


def pull_request_page(url: str, *, run=subprocess.run, which=shutil.which) -> dict:
    if not which("gh"):
        raise JiraViewError("no_gh", "The gh CLI is not installed. Install it and run `gh auth login` "
                                     "to review pull requests in this pane.")
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            page = pool.submit(_gh_json, ["pr", "view", url, "--json", PR_PAGE_FIELDS], run)
            diff = pool.submit(pr_diff, url, run)
            pr = page.result()
    except subprocess.TimeoutExpired:
        raise JiraViewError("gh_failed", f"gh took too long for {pr_label(url)}. Press r to try again.") from None
    except (OSError, ValueError) as exc:
        raise JiraViewError("gh_failed", f"gh failed for {pr_label(url)}: {exc}") from None
    if not isinstance(pr, dict):
        raise JiraViewError("gh_failed", f"gh gave no pull request for {pr_label(url)}.")
    pr.update(diff.result())
    pr["checks"] = check_counts(pr.get("statusCheckRollup"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        owners = pool.submit(review_owners, url, pr, run)
        images = pool.submit(pr_images, url, pr, run, which=which)
    pr["code_owners"], pr["team_members"] = owners.result()
    pr["images"] = images.result()
    return pr


# The screenshots of a PR. GitHub keeps them behind a login, and its `body_html` holds a signed link that
# downloads for about 5 minutes without a token.
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MEDIA_HINT_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-|github|[&\\]", re.IGNORECASE)
COMMENT_RE = re.compile(r"<!--(?:(?P<closed>-?>|.*?--!?>)|(?P<open>.*))", re.DOTALL)
REPO_FILE_RE = re.compile(r"https://(?:github\.com/([^/]+)/([^/]+)/(?:blob|raw)"
                          r"|raw\.githubusercontent\.com/([^/]+)/([^/]+))/([^?#]+)", re.IGNORECASE)
REPO_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
REPO_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
IMG_SRC_RE = re.compile(r"""\bsrc\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
IMAGE_HOSTS = frozenset({"private-user-images.githubusercontent.com", "user-images.githubusercontent.com",
                         "github.com", "objects.githubusercontent.com", "raw.githubusercontent.com"})
IMAGE_MAX_BYTES = 20_000_000
LIST_PAGE_SIZE = 100
DOWNLOAD_WORKERS = 6
REPO_MEDIA_LIMIT = 20
VIDEO_MAX_BYTES = 100_000_000
VIDEO_TIMEOUT = 60
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm")
FFMPEG_POSTER_SUFFIXES = frozenset({".webm"})
VIDEO_FPS = 8
VIDEO_MAX_SECONDS = 300
IMAGE_MAX_PIXELS = 1600
IMAGE_MAX_AREA = 40_000_000
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_SIZE_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HTML_ACCEPT = "Accept: application/vnd.github.full+json"


class ImageRef(NamedTuple):
    uuid: str
    alt: str
    src: str
    kind: str = "image"


def repo_file(src: str) -> tuple[str, str, str] | None:
    found = REPO_FILE_RE.match(src)
    if not found:
        return None
    org, repo = (found.group(1), found.group(2)) if found.group(1) else (found.group(3), found.group(4))
    rest = urllib.parse.unquote(found.group(5))
    if not (REPO_NAME_RE.fullmatch(org) and REPO_NAME_RE.fullmatch(repo)) \
            or any(part in ("", ".", "..") for part in (org, repo, *rest.split("/"))):
        return None
    return org, repo, rest


def repo_key(org: str, repo: str, rest: str) -> str:
    return str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, f"https://github.com/{org}/{repo}/blob/{rest}"))


def repo_kind(rest: str) -> str | None:
    suffix = Path(rest).suffix.lower()
    return "video" if suffix in VIDEO_SUFFIXES else "image" if suffix in REPO_IMAGE_SUFFIXES else None


def image_refs(body: str) -> list[ImageRef]:
    if not MEDIA_HINT_RE.search(body):
        return []
    import pr_rich
    return pr_rich.image_refs(body)


class _SameHosts(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.hostname not in IMAGE_HOSTS:
            raise urllib.error.URLError(f"redirect refused: {target.scheme}://{target.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, limit: int = IMAGE_MAX_BYTES, timeout: float = 15) -> bytes:
    deadline = time.monotonic() + timeout
    data = bytearray()
    with urllib.request.build_opener(_SameHosts).open(url, timeout=timeout) as response:
        while chunk := response.read1(65536):
            data += chunk
            if len(data) > limit:
                raise ValueError("file too large")
            if time.monotonic() > deadline:
                raise TimeoutError(f"the download took more than {timeout} s")
    return bytes(data)


def png_size(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    if header[:8] != PNG_SIGNATURE:
        raise ValueError(f"{path.name} is not a PNG")
    return struct.unpack(">II", header[16:24])


def image_size(data: bytes) -> tuple[int, int]:
    if data.startswith(PNG_SIGNATURE):
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8 ":
            width, height = struct.unpack("<HH", data[26:30])
            return width & 0x3FFF, height & 0x3FFF
        if chunk == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
        if chunk == b"VP8X":
            return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    if data.startswith(b"\xff\xd8"):
        at = 2
        while at + 9 <= len(data) and data[at] == 0xFF:
            marker = data[at + 1]
            if marker in JPEG_SIZE_MARKERS:
                height, width = struct.unpack(">HH", data[at + 5:at + 9])
                return width, height
            at += 1 if marker == 0xFF else 2 + struct.unpack(">H", data[at + 2:at + 4])[0]
    raise ValueError("not a PNG, GIF, JPEG or WebP image")


def signed_images(urls: list[str], run) -> dict[str, str]:
    def read(endpoint: str) -> dict[str, str]:
        try:
            found = _gh_json(["api", "-H", HTML_ACCEPT, endpoint], run)
        except GH_ERRORS:
            return {}
        out = {}
        for item in found if isinstance(found, list) else [found]:
            for tag in re.findall(r"<(?:img|video)\b[^>]*>", str(item.get("body_html") or ""), re.IGNORECASE):
                src = IMG_SRC_RE.search(tag)
                uuid = UUID_RE.search(src.group(1)) if src else None
                if uuid:
                    out.setdefault(uuid.group(), html.unescape(src.group(1)))
        return out

    if not urls:
        return {}
    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        merged: dict[str, str] = {}
        for found in pool.map(read, urls):
            merged.update(found)
        return merged


def repo_links(files: dict[str, tuple[str, str, str]], run) -> dict[str, str]:
    """The signed download link of each repo file. The branch can hold `/`, so a file tries the splits of its path,
    the shortest branch first. The first file of each repo goes alone, and the next files try its branch first."""
    branches: dict[tuple[str, str], set[str]] = {}

    def link(uuid: str) -> tuple[str, str | None]:
        org, repo, rest = files[uuid]
        parts = rest.split("/")
        known = branches.get((org, repo), set())
        splits = ["/".join(parts[:cut]) for cut in range(1, min(len(parts), 5))]
        for ref in sorted(splits, key=lambda ref: ref not in known):
            path, branch = urllib.parse.quote(rest[len(ref) + 1:], safe="/"), urllib.parse.quote(ref, safe="")
            try:
                found = _gh_json(["api", f"repos/{org}/{repo}/contents/{path}?ref={branch}"], run)
            except GH_ERRORS:
                continue
            if isinstance(found, dict) and found.get("type") == "file" and found.get("download_url"):
                branches.setdefault((org, repo), set()).add(ref)
                return uuid, str(found["download_url"])
        return uuid, None

    if not files:
        return {}
    firsts: dict[tuple[str, str], str] = {}
    for uuid, (org, repo, _) in files.items():
        firsts.setdefault((org, repo), uuid)
    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        found = dict(pool.map(link, firsts.values()))
        found |= dict(pool.map(link, [uuid for uuid in files if uuid not in found]))
    return {uuid: src for uuid, src in found.items() if src}


def cached_video(cache: Path, uuid: str) -> Path | None:
    return next((cache / f"{uuid}{suffix}" for suffix in VIDEO_SUFFIXES if (cache / f"{uuid}{suffix}").is_file()), None)


def pr_images(url: str, pr: dict, run, fetch=download, cache: Path | None = None, *,
              which=shutil.which) -> dict[str, dict]:
    cache = cache or CACHE / "images"
    org, repo, number = PR_URL_RE.fullmatch(url).groups()
    endpoints = {"description": f"repos/{org}/{repo}/pulls/{number}",
                 "comment": f"repos/{org}/{repo}/issues/{number}/comments?per_page={LIST_PAGE_SIZE}",
                 "review": f"repos/{org}/{repo}/pulls/{number}/reviews?per_page={LIST_PAGE_SIZE}"}
    texts = [(("description", 1), str(pr.get("body") or "")),
             *(((entry.kind, entry.index // LIST_PAGE_SIZE + 1), str(entry.item.get("body") or ""))
               for entry in drawn_conversation(pr).shown)]
    def cached(uuid: str, kind: str) -> bool:
        if kind == "video" and (cache / f"{uuid}.noposter").is_file():
            return True
        return (cache / f"{uuid}.png").is_file() and (kind != "video" or cached_video(cache, uuid) is not None)

    wanted: dict[str, str] = {}
    repo_files: dict[str, tuple[str, str, str]] = {}
    kinds_of: dict[tuple[str, int], dict[str, str]] = {}
    for where, text in texts:
        for ref in image_refs(text):
            file = repo_file(ref.src)
            if file and ref.uuid not in repo_files:
                if len(repo_files) == REPO_MEDIA_LIMIT:
                    continue
                repo_files[ref.uuid] = file
            kinds_of.setdefault(where, {})[ref.uuid] = ref.kind
    missing: list[str] = []
    for (name, page), kinds in kinds_of.items():
        wanted |= kinds
        if any(not cached(uuid, kind) for uuid, kind in kinds.items() if uuid not in repo_files):
            missing.append(endpoints[name] + (f"&page={page}" if page > 1 else ""))
    if not wanted:
        return {}
    signed = signed_images(missing, run) | repo_links(
        {uuid: file for uuid, file in repo_files.items() if not cached(uuid, wanted[uuid])}, run)

    def signed_link(uuid: str) -> str | None:
        src = signed.get(uuid)
        if not src or not src.startswith("https://") or urllib.parse.urlsplit(src).hostname not in IMAGE_HOSTS:
            return None
        return src

    @contextlib.contextmanager
    def work_folder(uuid: str):
        cache.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(dir=cache, prefix=f"{uuid}."))
        try:
            yield work
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def load_image(uuid: str, target: Path) -> None:
        src = signed_link(uuid)
        if not src:
            raise ValueError("no signed link")
        data = fetch(src)
        width, height = image_size(data)
        if width * height > IMAGE_MAX_AREA:
            raise ValueError(f"the image has {width}x{height} pixels")
        with work_folder(uuid) as work:
            raw, part = work / f"{uuid}.src", work / f"{uuid}.png"
            raw.write_bytes(data)
            _sips(run, [str(raw)], part)
            width, height = png_size(part)
            if max(width, height) > IMAGE_MAX_PIXELS:
                _sips(run, ["-Z", str(IMAGE_MAX_PIXELS), str(part)], part)
            os.replace(part, target)

    def load_video(uuid: str, target: Path) -> Path:
        video = cached_video(cache, uuid)
        if video and target.is_file():
            return video
        no_poster = cache / f"{uuid}.noposter"
        if no_poster.is_file():
            raise ValueError("an earlier load made no poster")
        src = signed_link(uuid)
        if not src:
            raise ValueError("no signed link")
        suffix = Path(urllib.parse.urlsplit(src).path).suffix.lower()
        video = cache / f"{uuid}{suffix if suffix in VIDEO_SUFFIXES else '.mp4'}"
        if video.suffix in FFMPEG_POSTER_SUFFIXES and not which("ffmpeg"):
            raise ValueError(f"only ffmpeg makes the poster of a {video.suffix} video")
        with work_folder(uuid) as work:
            part = work / video.name
            part.write_bytes(fetch(src, VIDEO_MAX_BYTES, VIDEO_TIMEOUT))
            poster = work / f"{part.name}.png"
            proc = run(poster_command(part, poster), capture_output=True, text=True, timeout=30)
            if proc.returncode < 0:
                raise JiraViewError("poster_failed", f"{proc.args[0]} was stopped before it made the poster of {uuid}.")
            try:
                if proc.returncode != 0 or not poster.is_file():
                    raise JiraViewError("poster_failed", f"{proc.args[0]} made no poster for {uuid}.")
                png_size(poster)
            except (JiraViewError, OSError, ValueError, struct.error):
                no_poster.touch()
                raise
            os.replace(part, video)
            os.replace(poster, target)
        return video

    def load(uuid: str) -> tuple[str, dict | None]:
        target = cache / f"{uuid}.png"
        try:
            video = None
            if wanted[uuid] == "video":
                video = load_video(uuid, target)
            elif not target.is_file():
                load_image(uuid, target)
            width, height = png_size(target)
            cols, rows = kitty.cells(width, height)
            entry = {"path": str(target), "width": width, "height": height, "id": kitty.image_id(uuid),
                     "cols": cols, "rows": rows}
            return uuid, {**entry, "video": str(video)} if video else entry
        except (*GH_ERRORS, *NETWORK_ERRORS, struct.error):
            return uuid, None

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        return {uuid: image for uuid, image in pool.map(load, sorted(wanted)) if image}


def poster_command(video: Path, poster: Path) -> list[str]:
    if video.suffix in FFMPEG_POSTER_SUFFIXES:
        return ["ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-frames:v", "1", "-vf",
                f"scale='min({IMAGE_MAX_PIXELS},iw)':'min({IMAGE_MAX_PIXELS},ih)':force_original_aspect_ratio=decrease",
                str(poster)]
    return ["qlmanage", "-t", "-s", str(IMAGE_MAX_PIXELS), "-o", str(poster.parent), str(video)]


def video_frames(image: dict, run=subprocess.run, which=shutil.which, cache: Path | None = None) -> list[Path]:
    video = Path(image["video"])
    folder = (cache or video.parent) / f"{video.stem}.frames"
    found = sorted(folder.glob("*.png")) if folder.is_dir() else []
    if found:
        return found
    if not which("ffmpeg"):
        raise JiraViewError("no_ffmpeg", "ffmpeg is not installed, so the video cannot play in the pane.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    part = Path(tempfile.mkdtemp(dir=folder.parent, prefix=f"{folder.name}."))
    try:
        proc = run(["ffmpeg", "-v", "error", "-nostdin", "-t", str(VIDEO_MAX_SECONDS), "-i", str(video),
                    "-vf", f"fps={VIDEO_FPS},scale={image['cols'] * kitty.CELL_WIDTH}:-2", str(part / "%04d.png")],
                   capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not any(part.glob("*.png")):
            error = (proc.stderr or "").strip()[:200]
            raise JiraViewError("ffmpeg_failed", f"ffmpeg could not cut {video.name}: {error}")
        try:
            os.replace(part, folder)
        except OSError:
            if not any(folder.glob("*.png")):
                shutil.rmtree(folder, ignore_errors=True)
                os.replace(part, folder)
    except subprocess.TimeoutExpired:
        raise JiraViewError("ffmpeg_failed", f"ffmpeg took too long for {video.name}.") from None
    finally:
        shutil.rmtree(part, ignore_errors=True)
    return sorted(folder.glob("*.png"))


def _sips(run, args: list[str], out: Path) -> None:
    proc = run(["sips", "-s", "format", "png", *args, "--out", str(out)], capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise JiraViewError("sips_failed", f"sips exited {proc.returncode}.")


def owner_pattern(pattern: str) -> re.Pattern:
    """A CODEOWNERS path pattern as a regex over repo paths. GitHub uses the gitignore rules without `!` and
    ranges: a slash at the start or in the middle anchors the pattern at the root, a trailing slash matches a
    folder, and a pattern without a wildcard in its last part also owns the files under it. A `**` that is not a
    whole part is a `*`.

    A wildcard with another wildcard of the same kind after it takes the first place where the text up to that
    wildcard matches, and does not try again, so no pattern takes exponential time. `(?=(?P<a>x))(?P=a)` is such a
    step, because Python does not go back into a lookahead."""
    names = itertools.count()

    def first(regex: str) -> str:
        name = f"a{next(names)}"
        return f"(?=(?P<{name}>{regex}))(?P={name})"

    def literal(text: str) -> str:
        return re.escape(text).replace(r"\?", "[^/]")

    def part_regex(part: str) -> str:
        chunks = re.split(r"\*+", part)
        middle = "".join(first(f"[^/]*?{literal(chunk)}") for chunk in chunks[1:-1])
        return literal(chunks[0]) + middle + ("[^/]*" + literal(chunks[-1]) if len(chunks) > 1 else "")

    parts = pattern.strip("/").split("/")
    if "/" not in pattern.rstrip("/"):
        parts.insert(0, "**")
    if pattern.endswith("/"):
        tail = "/.*"
    elif "*" in parts[-1]:
        tail = ""
    else:
        tail = "(?:/.*)?"
    runs: list[list[str]] = [[]]
    for part in parts:
        if part == "**":
            runs.append([])
        else:
            runs[-1].append(part)
    kept = [(index, run) for index, run in enumerate(runs) if run]
    if not kept:
        return re.compile(".*" + tail)
    regex = ""
    for place, (index, run) in enumerate(kept):
        body = "/".join(part_regex(part) for part in run)
        if place < len(kept) - 1:
            regex += first(f"(?:[^/]*/)*?{body}/") if index else f"{body}/"
        else:
            regex += f"(?:[^/]*/)*{body}" if index else body
    if not runs[-1]:
        regex += "/.*"
    return re.compile(regex + tail)


def code_owners(text: str, paths: list[str]) -> dict[str, list[str]]:
    """Each owner in a CODEOWNERS file and the paths it owns, most paths first. The last rule that matches a
    path wins, as on GitHub, and a rule without owners leaves its paths without one."""
    rules = []
    for line in text.splitlines():
        words = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].split()
        if words:
            rules.append((owner_pattern(words[0]), words[1:]))
    owned: dict[str, list[str]] = {}
    for path in paths:
        for owner in next((owners for regex, owners in reversed(rules) if regex.fullmatch(path)), []):
            owned.setdefault(owner, []).append(path)
    return dict(sorted(owned.items(), key=lambda item: -len(item[1])))


def review_owners(url: str, pr: dict, run) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    org, repo = PR_URL_RE.fullmatch(url).group(1, 2)
    ref = urllib.parse.quote(str(pr.get("baseRefName") or ""), safe="")

    def read(path: str) -> str | None:
        try:
            found = _gh_json(["api", f"repos/{org}/{repo}/contents/{path}?ref={ref}"], run)
            return drop_controls(base64.b64decode(found["content"]).decode())
        except GH_ERRORS:
            return None

    def members(team: str) -> tuple[str, list[str] | None]:
        team_org, slug = team.lstrip("@").split("/", 1)
        try:
            found = _gh_json(["api", f"orgs/{team_org}/teams/{slug}/members?per_page=100"], run)
            return team, [str(item["login"]) for item in found]
        except GH_ERRORS:
            return team, None

    with ThreadPoolExecutor(max_workers=len(CODEOWNERS_PATHS)) as pool:
        text = next((text for text in pool.map(read, CODEOWNERS_PATHS) if text is not None), None)
    if text is None:
        return {}, {}
    owners = code_owners(text, [str(item.get("path") or "") for item in pr.get("files") or []])
    teams = [owner for owner in owners if TEAM_RE.fullmatch(owner)]
    if not teams:
        return owners, {}
    with ThreadPoolExecutor(max_workers=len(teams)) as pool:
        return owners, {team: logins for team, logins in pool.map(members, teams) if logins is not None}


def check_result(check: dict) -> str:
    """One CI check (a CheckRun or a StatusContext) as failed, pending or passed. Skipped and neutral pass."""
    result = str(check.get("conclusion") or check.get("state") or "").upper()
    if check.get("status") not in (None, "COMPLETED") or result in ("", "PENDING", "EXPECTED", "QUEUED"):
        return "pending"
    if result in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"):
        return "failed"
    return "passed"


def check_counts(rollup: list) -> dict[str, int]:
    counts = {"failed": 0, "pending": 0, "passed": 0}
    for check in rollup or []:
        counts[check_result(check)] += 1
    return counts


def pull_requests(key: str, *, run=subprocess.run, which=shutil.which) -> list[dict]:
    owner = settings().github_owner
    if not owner or not which("gh"):
        return []
    try:
        found = _gh_json(["search", "prs", f'"{key}"', "--owner", owner, "--sort", "updated",
                          "--limit", str(PR_LIMIT), "--json", PR_SEARCH_FIELDS], run)
        key_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![0-9])", re.IGNORECASE)

        def detail(pr: dict) -> dict:
            more = _gh_json(["pr", "view", pr["url"], "--json", PR_VIEW_FIELDS], run)
            more["checks"] = check_counts(more.pop("statusCheckRollup", None))
            return {**pr, **more}

        with ThreadPoolExecutor(max_workers=PR_LIMIT) as pool:
            prs = list(pool.map(detail, [pr for pr in found if isinstance(pr, dict) and pr.get("url")]))
        return [pr for pr in prs if key_re.search(f"{pr.get('title')} {pr.get('headRefName')} {pr.get('body')}")]
    except GH_ERRORS as exc:
        reason = exc.message if isinstance(exc, JiraViewError) else f"gh failed: {type(exc).__name__}."
        raise JiraViewError("gh_failed", f"The pull requests did not load. {reason}") from None


INLINE = frozenset({"text", "hardBreak", "mention", "emoji", "status", "date", "inlineCard", "placeholder",
                    "inlineExtension", "mediaInline"})
BAD_VALUES = (ArithmeticError, AttributeError, LookupError, TypeError, ValueError)
NESTED = frozenset({"bulletList", "orderedList", "taskList", "decisionList", "blockquote", "panel", "expand",
                    "nestedExpand", "table"})
FLAT_MARKS = {"bulletList": "• ", "orderedList": "• ", "taskList": "• ", "decisionList": "• ", "blockquote": "┃ "}
MAX_DEPTH = 6
MAX_LEVELS = 24


def _block_kids(node: object) -> list[dict] | None:
    kids = node.get("content") if isinstance(node, dict) else None
    if not isinstance(kids, list) or all(isinstance(kid, dict) and kid.get("type") in INLINE for kid in kids):
        return None
    return [kid for kid in kids if isinstance(kid, dict)]


def clip(node: object, depth: int = 0, levels: int = 0) -> object:
    """Rich measures a nested grid again at each level, so the draw time doubles with each NESTED level, and each
    level of any node adds frames to the stack. A node below MAX_DEPTH NESTED nodes or below MAX_LEVELS nodes of
    any type draws as one flat paragraph, under any root."""
    kids = _block_kids(node)
    if kids is None:
        return node
    nested = node.get("type") in NESTED
    if depth + nested > MAX_DEPTH or levels == MAX_LEVELS:
        return flat(node)
    return {**node, "content": [clip(kid, depth + nested, levels + 1) for kid in kids]}


def flat(node: dict) -> dict:
    lines: list[list[dict]] = []
    stack = [(kid, 0, FLAT_MARKS.get(node.get("type"), "")) for kid in reversed(_block_kids(node) or [])]
    while stack:
        item, indent, mark = stack.pop()
        if item.get("type") in INLINE:
            lines.append([{"type": "text", "text": "  " * indent + mark}, item])
            continue
        kids = _block_kids(item)
        if kids is None:
            inline = [kid for kid in item.get("content") or [] if isinstance(kid, dict)]
            if inline:
                lines.append([{"type": "text", "text": "  " * indent + mark}, *inline])
            continue
        if item.get("type") in NESTED:
            indent, mark = indent + 1, FLAT_MARKS.get(item.get("type"), "")
        stack += [(kid, indent, mark) for kid in reversed(kids)]
    breaks = [[{"type": "hardBreak"}, *line] for line in lines[1:]]
    return {"type": "paragraph", "content": [part for line in lines[:1] + breaks for part in line]}


def adf_text(node: object) -> str:
    if not isinstance(node, dict):
        return ""
    attrs, kids = node.get("attrs"), node.get("content")
    own = node.get("text", attrs.get("text") if isinstance(attrs, dict) else "")
    return (own if isinstance(own, str) else "") + "".join(map(adf_text, kids if isinstance(kids, list) else []))


def adf_node(fallback):
    """Draws one ADF node. A bad value in the node shows the node as its plain text, so the page still draws."""
    def wrap(draw):
        @functools.wraps(draw)
        def guarded(node):
            try:
                return draw(node)
            except BAD_VALUES:
                return fallback(adf_text(node))
        return guarded
    return wrap


def adf_date(attrs: dict) -> str:
    raw = attrs.get("timestamp")
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    except (ArithmeticError, OSError, TypeError, ValueError):
        return "" if raw is None else str(raw)


PANEL_TITLES = {"info": "Info", "note": "Note", "warning": "Warning", "success": "Success", "error": "Error"}


def adf_to_markdown(doc: dict | None) -> str:
    if not doc:
        return ""
    return _block(clip(doc)).strip() + "\n"


def _children(node: dict) -> list:
    return node.get("content") or []


def _blocks(nodes: list, sep: str = "\n\n") -> str:
    return sep.join(text for text in (_block(node) for node in nodes) if text.strip())


def _inline(nodes: list) -> str:
    return "".join(_inline_node(node) for node in nodes)


def _content(node: dict) -> str:
    children = _children(node)
    if all(child.get("type") in INLINE for child in children):
        return _inline(children)
    return _blocks(children)


def _prefix(text: str, first: str, rest: str) -> str:
    lines = text.split("\n")
    return "\n".join([first + lines[0], *((rest + line) if line else rest.rstrip() for line in lines[1:])])


@adf_node(str)
def _block(node: dict) -> str:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind in INLINE:
        return _inline_node(node)
    if kind == "doc":
        return _blocks(_children(node))
    if kind == "paragraph":
        return _inline(_children(node))
    if kind == "heading":
        level = min(max(int(attrs.get("level", 1)), 1), 6)
        return "#" * level + " " + _inline(_children(node))
    if kind in ("bulletList", "orderedList", "taskList", "decisionList"):
        return _list(node)
    if kind == "codeBlock":
        code = "".join(child.get("text", "") for child in _children(node))
        return f"```{attrs.get('language') or ''}\n{code}\n```"
    if kind == "blockquote":
        return _prefix(_blocks(_children(node)), "> ", "> ")
    if kind == "panel":
        title = PANEL_TITLES.get(attrs.get("panelType"), "Panel")
        return _prefix(f"**{title}:**\n{_blocks(_children(node))}", "> ", "> ")
    if kind in ("expand", "nestedExpand"):
        title = attrs.get("title") or "Details"
        return f"### {title}\n\n{_blocks(_children(node))}"
    if kind == "rule":
        return "---"
    if kind == "table":
        return _table(node)
    if kind in ("mediaSingle", "media"):
        return "[attachment]"
    if kind == "mediaGroup":
        return "\n".join("[attachment]" for _ in _children(node))
    if kind in ("blockCard", "embedCard"):
        url = attrs.get("url", "")
        return f"<{url}>" if url else ""
    return _content(node)


def _list(node: dict) -> str:
    kind = node.get("type")
    start = int((node.get("attrs") or {}).get("order", 1) or 1)
    items = []
    for index, item in enumerate(_children(node)):
        if kind == "orderedList":
            marker = f"{start + index}. "
        elif kind == "taskList" and item.get("type") == "taskItem":
            done = (item.get("attrs") or {}).get("state") == "DONE"
            marker = "- [x] " if done else "- [ ] "
        else:
            marker = "- "
        body = _content(item) if item.get("type") in ("taskItem", "decisionItem") else _blocks(_children(item), "\n")
        items.append(_prefix(body or "", marker, " " * len(marker)))
    return "\n".join(items)


def _table(node: dict) -> str:
    rows = []
    for row in _children(node):
        cells = [_blocks(_children(cell), " ").replace("\n", " ").replace("|", "\\|").strip()
                 for cell in _children(row)]
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return "\n".join(lines)


@adf_node(str)
def _inline_node(node: dict) -> str:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "text":
        return _marked(node.get("text", ""), node.get("marks") or [])
    if kind == "hardBreak":
        return "\n"
    if kind == "mention":
        text = attrs.get("text") or "someone"
        return text if text.startswith("@") else f"@{text}"
    if kind == "emoji":
        return attrs.get("text") or attrs.get("shortName", "")
    if kind == "status":
        return f"[{attrs.get('text', '').upper()}]"
    if kind == "date":
        return adf_date(attrs)
    if kind == "inlineCard":
        url = attrs.get("url", "")
        return f"<{url}>" if url else ""
    if kind in INLINE:
        return attrs.get("text", "")
    return _content(node)


def _marked(text: str, marks: list) -> str:
    kinds = {mark.get("type"): mark.get("attrs") or {} for mark in marks}
    if not text:
        return text
    if "code" in kinds:
        text = f"`{text}`"
    if "strong" in kinds:
        text = f"**{text}**"
    if "em" in kinds:
        text = f"*{text}*"
    if "strike" in kinds:
        text = f"~~{text}~~"
    if "link" in kinds and kinds["link"].get("href"):
        text = f"[{text}]({kinds['link']['href']})"
    return text


def _name(value: dict | None, field: str = "name", default: str = "none") -> str:
    return (value or {}).get(field) or default


def render(issue: dict) -> str:
    key = issue.get("key", "?")
    fields = issue.get("fields") or {}
    lines = [f"# {key}: {fields.get('summary', '')}", "",
             f"**Status:** {_name(fields.get('status'))} · **Priority:** {_name(fields.get('priority'))} · "
             f"**Assignee:** {_name(fields.get('assignee'), 'displayName', 'unassigned')}"]
    parent = fields.get("parent")
    if parent:
        lines += ["", f"**Parent:** {parent.get('key', '?')} {(parent.get('fields') or {}).get('summary', '')}".rstrip()]
    lines += ["", browse_url(key)]
    children = issue.get("children") or []
    if children:
        lines += ["", f"## Child work items ({len(children)}{'+' if issue.get('children_more') else ''})", ""]
        for child in children:
            child_fields = child.get("fields") or {}
            lines.append(f"- {child.get('key', '?')} [{_name(child_fields.get('status'))}] "
                         f"{child_fields.get('summary', '')}")
    elif issue.get("children_error"):
        lines += ["", "## Child work items", "", issue["children_error"]]
    subtasks = fields.get("subtasks") or []
    if subtasks:
        lines += ["", "## Sub-tasks", ""]
        for sub in subtasks:
            sub_fields = sub.get("fields") or {}
            lines.append(f"- {sub.get('key', '?')} [{_name(sub_fields.get('status'))}] {sub_fields.get('summary', '')}")
    lines += ["", "## Description", "", adf_to_markdown(fields.get("description")).strip() or "No description."]
    comment = fields.get("comment") or {}
    comments = comment.get("comments") or []
    total = comment.get("total", len(comments))
    if comments:
        shown = comments[-COMMENT_COUNT:]
        lines += ["", f"## Comments (last {len(shown)} of {total})"]
        for item in shown:
            when = (item.get("created") or "")[:16].replace("T", " ")
            lines += ["", f"### {_name(item.get('author'), 'displayName', 'unknown')} · {when}", "",
                      adf_to_markdown(item.get("body")).strip()]
    return "\n".join(lines).rstrip() + "\n"


def view(key: str, *, token_reader=read_token, fetcher=fetch) -> str:
    return render(fetcher(key, token=token_reader()))


def show(markdown: str, *, out=sys.stdout, which=shutil.which, run=subprocess.run, width: int | None = None) -> None:
    glow = which("glow")
    if glow:
        width = width or shutil.get_terminal_size().columns
        proc = run([glow, "-s", "dark", "-w", str(width), "-"], input=markdown, capture_output=True, text=True)
        if proc.returncode == 0:
            out.write(proc.stdout)
            return
    out.write(markdown)


CLEAR = "\033[2J\033[H"


def watch(key: str, *, interval: int = DEFAULT_INTERVAL, once: bool = False, out=sys.stdout, view=view,
          show=show, sleep=time.sleep, clock=None) -> int:
    clock = clock or (lambda: datetime.now().strftime("%H:%M:%S"))
    last = None
    while True:
        error = None
        try:
            last = view(key)
        except JiraViewError as exc:
            error = exc.message
        if not once:
            out.write(CLEAR)
        if last:
            show(last, out=out)
        if error:
            out.write(error + "\n")
        if once:
            out.flush()
            return 1 if error else 0
        out.write(f"{key} at {clock()}. Next refresh in {interval} s. Press Ctrl-C to stop.\n")
        out.flush()
        sleep(interval)
