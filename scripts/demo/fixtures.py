"""Fictional Jira and GitHub data for the demo images. Nothing here is a real site, person, or issue.

The shapes match what `jira_view.fetch` and `pr_rich.load` return, so the real `JiraApp` can draw them.
"""

from __future__ import annotations

from datetime import UTC, datetime

SITE = "https://example.atlassian.net"
EMAIL = "demo@example.com"
GITHUB_OWNER = "acme-shop"
PROJECTS = frozenset({"SHOP", "PAY"})

NOW = datetime(2026, 12, 4, 9, 41, tzinfo=UTC)
FETCHED = NOW.timestamp()
REPO_URL = f"https://github.com/{GITHUB_OWNER}/storefront/pull/"
HOME = "SHOP-142"
HOME_PR = REPO_URL + "2817"


def status(name: str, category: str) -> dict:
    return {"name": name, "statusCategory": {"key": category}}


def text(value: str, *marks: dict) -> dict:
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = list(marks)
    return node


def para(*nodes: dict) -> dict:
    return {"type": "paragraph", "content": list(nodes)}


def heading(value: str, level: int = 3) -> dict:
    return {"type": "heading", "attrs": {"level": level}, "content": [text(value)]}


def items(kind: str, *lines: str) -> dict:
    return {"type": kind, "content": [{"type": "listItem", "content": [para(text(line))]} for line in lines]}


def panel(kind: str, title: str, *body: dict) -> dict:
    return {"type": "panel", "attrs": {"panelType": kind}, "content": [heading(title, 4), *body]}


def sub(key: str, summary: str, name: str, category: str) -> dict:
    return {"key": key, "fields": {"summary": summary, "status": status(name, category),
                                   "issuetype": {"name": "Sub-task"}}}


def pull_request(number: int, title: str, *, draft: bool = False, checks: dict, review: str,
                 stats: tuple[int, int, int]) -> dict:
    additions, deletions, files = stats
    pr = {"url": REPO_URL + str(number), "number": number, "repository": {"name": "storefront"}, "state": "OPEN",
          "title": title, "additions": additions,
          "deletions": deletions, "changedFiles": files, "checks": checks, "reviewDecision": review}
    if draft:
        pr["isDraft"] = True
    return pr


DIFF = """diff --git a/src/cart/giftCard.ts b/src/cart/giftCard.ts
index 1a2b3c4..5d6e7f8 100644
--- a/src/cart/giftCard.ts
+++ b/src/cart/giftCard.ts
@@ -18,9 +18,11 @@ export function applyGiftCard(cart: Cart, card: GiftCard) {
   const rate = rates.get(cart.currency);
-  const balance = card.balance * rate;
-  cart.giftCard = { code: card.code, balance };
+  const minor = toMinorUnits(card.balance, card.currency);
+  const balance = convertMinor(minor, card.currency, cart.currency, rate);
+  cart.giftCard = { code: card.code, balanceMinor: balance };
   return recalc(cart);
 }
diff --git a/src/cart/money.ts b/src/cart/money.ts
index 7a8b9c0..2d3e4f5 100644
--- a/src/cart/money.ts
+++ b/src/cart/money.ts
@@ -4,6 +4,11 @@ const MINOR_DIGITS: Record<string, number> = { EUR: 2, GBP: 2, JPY: 0 };
 export function toMinorUnits(amount: number, currency: string): number {
   return Math.round(amount * 10 ** MINOR_DIGITS[currency]);
 }
+
+export function convertMinor(minor: number, from: string, to: string, rate: number) {
+  const major = minor / 10 ** MINOR_DIGITS[from];
+  return toMinorUnits(major * rate, to);
+}
diff --git a/src/cart/giftCard.test.ts b/src/cart/giftCard.test.ts
index 3c4d5e6..8f9a0b1 100644
--- a/src/cart/giftCard.test.ts
+++ b/src/cart/giftCard.test.ts
@@ -9,7 +9,8 @@ describe("applyGiftCard", () => {
   it("keeps the gift card after a currency switch", () => {
-    const cart = applyGiftCard(eurCart(), card(2500));
-    expect(switchTo(cart, "GBP").giftCard?.balance).toBe(21.5);
+    const cart = applyGiftCard(eurCart(), card(2500));
+    const switched = switchTo(cart, "GBP");
+    expect(switched.giftCard?.balanceMinor).toBe(2150);
   });
 });
"""


def diff_files(diff: str) -> list[dict]:
    """The file list of a PR page, counted from its diff."""
    files: list[dict] = []
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            files.append({"path": line.split(" b/")[1], "additions": 0, "deletions": 0})
        elif files and line[:1] in "+-" and line[:3] not in ("+++", "---"):
            files[-1]["additions" if line[0] == "+" else "deletions"] += 1
    return files


FILES = diff_files(DIFF)
ADDED, REMOVED = (sum(f[k] for f in FILES) for k in ("additions", "deletions"))
PRS = [
    pull_request(2817, "fix(SHOP-142): use minor units", checks={"passed": 12},
                 review="APPROVED", stats=(ADDED, REMOVED, len(FILES))),
    pull_request(2824, "test(SHOP-144): add a test", draft=True, checks={"pending": 3},
                 review="", stats=(41, 0, 2)),
]

DESCRIPTION = {"type": "doc", "content": [
    para(text("A shopper applies a gift card, then switches the store from EUR to GBP. The cart shows the new "
              "total, but the gift card line is gone and the shopper pays the full price. Seen 41 times last "
              "week. See PAY-31 for the rates.")),
    panel("info", "Steps to reproduce",
          items("orderedList", "Add two items to the cart.", "Apply the gift card ACME-GIFT-25.",
                "Switch the currency to GBP.", "Open the checkout.")),
    panel("success", "Acceptance criteria",
          items("bulletList", "The gift card stays on the cart after a currency switch.",
                "The balance shows in the new currency, rounded to the minor unit.",
                "A test covers EUR to GBP and GBP to EUR.")),
    panel("warning", "Tech details",
          para(text("The balance is a float in the session. SHOP-143 moves it to minor units, and SHOP-144 adds "
                    "the test."))),
]}

ISSUE = {
    "key": HOME, "pull_requests": PRS,
    "development": {"pullrequest": {"count": 2, "state": "OPEN", "lastUpdated": "2026-12-04T09:30:00.000+0000"},
                    "build": {"count": 15, "successfulBuildCount": 12, "failedBuildCount": 0}},
    "fields": {
        "summary": "Gift card balance is lost when the shopper changes the currency",
        "status": status("In Progress", "indeterminate"), "issuetype": {"name": "Bug"},
        "priority": {"name": "High"}, "assignee": {"displayName": "Maya Okafor"},
        "labels": ["checkout", "gift-cards"], "updated": "2026-12-04T09:12:00.000+0000",
        "parent": {"key": "SHOP-90", "fields": {"summary": "Gift cards at checkout",
                                                "issuetype": {"name": "Epic"}}},
        "subtasks": [sub("SHOP-143", "Use minor units", "Done", "done"),
                     sub("SHOP-144", "Add a currency test", "In Progress", "indeterminate"),
                     sub("SHOP-145", "Show the new balance", "To Do", "new")],
        "issuelinks": [{"type": {"inward": "is blocked by", "outward": "blocks"},
                        "inwardIssue": {"key": "PAY-31", "fields": {"summary": "Rates cache returns stale rates",
                                                                    "status": status("Done", "done")}}}],
        "description": DESCRIPTION,
        "comment": {"total": 1, "comments": [{
            "author": {"displayName": "Leo Brandt"}, "created": "2026-12-04T08:20:00.000+0000",
            "body": {"type": "doc", "content": [para(text("The balance is a float in the session. SHOP-143 "
                                                          "moves it to minor units."))]}}]},
    },
}

SUBTASK = {
    "key": "SHOP-144", "pull_requests": PRS[1:],
    "development": {"pullrequest": {"count": 1, "state": "OPEN", "lastUpdated": "2026-12-04T09:30:00.000+0000"}},
    "fields": {
        "summary": "Add a currency test",
        "status": status("In Progress", "indeterminate"), "issuetype": {"name": "Sub-task"},
        "priority": {"name": "Medium"}, "assignee": {"displayName": "Leo Brandt"},
        "labels": ["checkout", "tests"], "updated": "2026-12-04T09:30:00.000+0000",
        "parent": {"key": HOME, "fields": {"summary": ISSUE["fields"]["summary"], "issuetype": {"name": "Bug"}}},
        "description": {"type": "doc", "content": [
            para(text("Cover the bug of SHOP-142 with a test, so a currency switch never drops the gift card "
                      "again.")),
            panel("success", "Acceptance criteria",
                  items("bulletList", "A test switches EUR to GBP with a gift card on the cart.",
                        "A test switches GBP to EUR and checks the balance in cents.")),
        ]},
    },
}

ISSUES = {HOME: ISSUE, "SHOP-144": SUBTASK}
for _key, _summary in [("SHOP-90", "Gift cards at checkout"), ("SHOP-143", "Use minor units"),
                       ("SHOP-145", "Show the new balance"), ("PAY-31", "Rates cache returns stale rates")]:
    ISSUES[_key] = {"key": _key, "fields": {"summary": _summary, "status": status("To Do", "new"),
                                            "issuetype": {"name": "Task"}}}

PR_PAGE = {
    **PRS[0], "headRefName": "fix/SHOP-142", "baseRefName": "main", "author": {"login": "maya-okafor"},
    "updatedAt": "2026-12-04T08:58:00Z",
    "body": "## Why\n\nThe balance was a float, and a currency switch dropped it.\n\n"
            "## What changed\n\n- Keep the balance in minor units.\n- Convert it on each switch.",
    "files": FILES,
    "commits": [{"oid": "4f2a9c1e0b", "messageHeadline": "fix(SHOP-142): use minor units",
                 "authors": [{"login": "maya-okafor"}], "committedDate": "2026-12-04T08:40:00Z"}],
    "reviews": [{"author": {"login": "leo-brandt"}, "state": "APPROVED", "submittedAt": "2026-12-04T09:05:00Z",
                 "body": "Nice. The test covers the GBP case."}],
    "reviewRequests": [],
    "code_owners": {f"@{GITHUB_OWNER}/checkout": ["src/cart/giftCard.ts"]},
    "team_members": {f"@{GITHUB_OWNER}/checkout": ["leo-brandt", "priya-nair"]},
    "comments": [],
    "statusCheckRollup": [{"name": name, "status": "COMPLETED", "conclusion": "SUCCESS"}
                          for name in ("lint", "typecheck", "build", "unit-1", "unit-2", "unit-3", "unit-4",
                                       "integration", "e2e-chrome", "e2e-safari", "audit", "deploy-preview")],
    "labels": [], "diff": DIFF,
}


ASSET = "https://github.com/user-attachments/assets/"
MEDIA = {"before": "7f1c2a40-5b1e-4c3d-9a10-2e6b8d0c1f01", "after": "7f1c2a40-5b1e-4c3d-9a10-2e6b8d0c1f02",
         "video": "7f1c2a40-5b1e-4c3d-9a10-2e6b8d0c1f03"}
MEDIA_BODY = {
    "images": f"""## Why

A currency switch dropped the gift card.

## Before

<img alt="The cart in GBP, with no gift card" src="{ASSET}{MEDIA["before"]}">

## After

<img alt="The cart in GBP, with the gift card" src="{ASSET}{MEDIA["after"]}">""",
    "video": f"""## Why

A currency switch dropped the gift card.

## Recording

{ASSET}{MEDIA["video"]}""",
}


def pr_page(url: str, media: str = "", images: dict | None = None) -> dict:
    """The review page of a pull request URL: the full page of #2817, and the header of any other. `media` names a
    body with screenshots or a video, and `images` holds their Kitty entries."""
    if url != HOME_PR:
        return {**PR_PAGE, **PRS[1], "headRefName": "test/SHOP-144", "author": {"login": "leo-brandt"}}
    return {**PR_PAGE, "body": MEDIA_BODY[media], "images": images or {}} if media else PR_PAGE
