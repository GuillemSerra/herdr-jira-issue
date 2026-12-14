# Security

This mod reads a Jira API token and calls your Jira site and GitHub. This page says what it does, and how to report a problem.

## What the mod does

- **It runs** `python3`, `uv`, `security` (your token), `gh`, `sips` and `qlmanage` (images), `ffmpeg` (optional, video frames and the first frame of a `.webm` video) and `open` (QuickTime).
- **It reaches** your Jira site, `api.atlassian.com`, and GitHub through `gh`.
- **It sends the token only to your site.** The Jira calls refuse a redirect to another scheme, host or port.
- **It only reads.** You cannot comment, approve or change an issue from the pane.
- **It keeps your token** in the macOS Keychain, in the item that `keychain_service` names (default `herdr-jira`). The repo holds no site and no token. The coding agent that installs the mod must not see the token.
- **It keeps** the pages that it shows in `$TMPDIR/herdr-jira-view`, readable only by your macOS user. The pages hold no token and no signed link. [The reference](docs/reference.md#faster-pages) says how to delete them.

## Report a vulnerability

Do not open a public issue for a vulnerability.

1. Open the **Security** tab of this repository.
2. Select **Report a vulnerability**.
3. Say what you did, what happened, and what you expected.

Do not put a token, a Jira site or a signed link in the report.
