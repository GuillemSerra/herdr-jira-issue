import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { keyFromBranch, keyFromUrl, normalizeKey } from "./jira-key.js";

const SITE = "https://example.atlassian.net/";

test("normalizeKey accepts a key in any case and rejects other text", () => {
  assert.equal(normalizeKey(" acme-483 "), "ACME-483");
  assert.equal(normalizeKey("ACME"), null);
  assert.equal(normalizeKey("483"), null);
});

test("keyFromUrl reads /browse/KEY on the configured site", () => {
  assert.equal(keyFromUrl("https://example.atlassian.net/browse/ACME-483", SITE), "ACME-483");
  assert.equal(keyFromUrl("https://EXAMPLE.atlassian.net/browse/acme-483?focusedCommentId=1", SITE), "ACME-483");
});

test("keyFromUrl reads selectedIssue on a board URL", () => {
  const board = "https://example.atlassian.net/jira/software/projects/ACME/boards/1?selectedIssue=ACME-9";
  assert.equal(keyFromUrl(board, SITE), "ACME-9");
});

test("keyFromUrl passes on another site and on pages without a key", () => {
  assert.equal(keyFromUrl("https://other.atlassian.net/browse/ACME-483", SITE), null);
  assert.equal(keyFromUrl("https://example.atlassian.net.evil.com/browse/ACME-483", SITE), null);
  assert.equal(keyFromUrl("https://example.atlassian.net/jira/your-work", SITE), null);
  assert.equal(keyFromUrl("https://example.atlassian.net/browse/ACME-483", ""), null);
});

test("keyFromUrl gives null for a bad percent escape", () => {
  assert.equal(keyFromUrl("https://example.atlassian.net/browse/ACME-1%", SITE), null);
  assert.equal(keyFromUrl("https://example.atlassian.net/browse/%E0%A4%A", SITE), null);
  assert.equal(keyFromUrl("https://example.atlassian.net/jira/b?selectedIssue=%", SITE), null);
});

test("a key of a project with an underscore is a key", () => {
  assert.equal(normalizeKey("my_app-12"), "MY_APP-12");
  assert.equal(keyFromUrl("https://example.atlassian.net/browse/MY_APP-12", SITE), "MY_APP-12");
  assert.equal(keyFromBranch("feat/my_app-12-login"), "MY_APP-12");
  assert.equal(normalizeKey("_APP-1"), null);
});

test("the Cmd-click rule of mod.json takes a key of a project with an underscore", () => {
  const { pattern } = JSON.parse(readFileSync(new URL("./mod.json", import.meta.url), "utf8")).link_handlers[0];
  const rule = new RegExp(pattern.replace(/^\(\?i\)/, ""), "i");
  assert.ok(rule.test("https://example.atlassian.net/browse/MY_APP-12"));
  assert.ok(rule.test("https://example.atlassian.net/jira/b?selectedIssue=MY_APP-12"));
});

test("keyFromBranch finds a key inside a branch name", () => {
  assert.equal(keyFromBranch("feat/acme-483-login"), "ACME-483");
  assert.equal(keyFromBranch("feat/herdr-jira-mod"), null);
  assert.equal(keyFromBranch(null), null);
});

test("keyFromBranch finds a key that an underscore and words follow", () => {
  assert.equal(keyFromBranch("feature/ACME-483_add_login"), "ACME-483");
  assert.equal(keyFromBranch("ACME-483_login"), "ACME-483");
  assert.equal(keyFromBranch("feat/acme-483x"), null);
});
