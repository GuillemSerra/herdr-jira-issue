<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/banner-dark.svg">
    <img alt="jira-issue: your Jira issue and its pull requests, beside your agent" src="docs/brand/banner-light.svg" width="800" height="180">
  </picture>
</p>

<p align="center">
  <picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/media/hero.png"><img alt="A terminal with an agent at the left. A Cmd-click on SHOP-142 opens the jira-issue pane at the right. The pane shows the issue, its sub-tasks, and the review page of its pull request." src="docs/media/hero.gif" width="838"></picture>
</p>

<p align="center">A mod for <a href="https://herdr.dev">Herdr</a>, the native app for coding agents. <strong>Stop switching to the browser.</strong> Cmd-click a Jira link, and the issue opens in a pane at the right of your agent. The pane shows its sub-tasks, its pull requests, their reviews, and the screenshots and videos in them.</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#features">Features</a> ·
  <a href="#open-an-issue">Open an issue</a> ·
  <a href="#keys">Keys</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/reference.md">Reference</a>
</p>

<p align="center">
  <a href="https://github.com/GuillemSerra/herdr-jira-issue/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/GuillemSerra/herdr-jira-issue/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="macOS" src="https://img.shields.io/badge/macOS-only-000000?logo=apple&logoColor=white">
  <a href="https://herdr.dev"><img alt="Herdr app mod" src="https://img.shields.io/badge/Herdr-app%20mod-1868DB"></a>
</p>

## Features

- **The issue as a page**: status, assignee, description, child work items, sub-tasks, links and the last comments.
- **Development info**: each pull request with its branch, size, checks and review state, from Jira and `gh`.
- **Review a PR in place**: reviewers, code owners, checks, comments, commits, files and the diff.
- **Screenshots and videos** of a PR show in the text, and a video plays in the pane.
- **Fast**: a new pane shows the saved page in about 0.5 s, and PR pages load in the background.
- **Your own token**: each person keeps a Jira API token in the macOS Keychain. The repo holds no site and no token.

## Install

You need macOS, the [Herdr](https://herdr.dev) app, Python 3.11 or newer with [`uv`](https://docs.astral.sh/uv/), and a Jira API token. [`gh`](https://cli.github.com/) and `ffmpeg` are optional.

```sh
git clone https://github.com/GuillemSerra/herdr-jira-issue.git
cd herdr-jira-issue
```

Then give the install brief to your coding agent:

```text
Read INSTALL.md and install the mod.
```

The agent checks your Mac. It asks you for your Jira site, your Jira email and your GitHub organization in one message. Then it copies the mod into Herdr, writes your settings, and checks the result.

> [!IMPORTANT]
> You do one step yourself. You make a Jira API token and put it in the macOS Keychain, because the agent must not see it. [INSTALL.md](INSTALL.md) gives the agent the exact command to show you.

<details>
<summary><b>What you need</b></summary>

| | Needed for | Without it |
|---|---|---|
| macOS | the Keychain token | no install |
| [The Herdr app](https://herdr.dev) | the pane | no install |
| `python3` 3.11 or newer, and [`uv`](https://docs.astral.sh/uv/) | the page. `uv` installs [Textual](https://github.com/Textualize/textual) 8 and [Rich](https://github.com/Textualize/rich) 14. | the pane prints plain Markdown |
| A Jira API token of your account | the issue | no install |
| [`gh`](https://cli.github.com/), logged in | pull request rows and the review page | Jira counts only |
| `ffmpeg` | a video that plays in the pane | the video opens in QuickTime |

</details>

<details>
<summary><b>Install by hand</b></summary>

[INSTALL.md](INSTALL.md) is written for an agent, and you can follow it yourself. It has 9 short steps: check the Mac, copy the folder, write `settings.json`, add the token, check the token, check the mod, and turn on Cmd-click.

</details>

To update, pull this repo and ask your agent again. It keeps your `settings.json`. To remove, delete `~/.config/herdr-app/mods/jira-issue`, and remove `jira-issue` from the `link_handlers` list of your layout.

## Move through the issue tree

Press <kbd>g</kbd> for the parent, the child work items, the sub-tasks, the linked issues and the pull requests. Press <kbd>⌫</kbd> to go back.

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/media/navigate.png"><img alt="The pane opens the Go to list of SHOP-142, opens the sub-task SHOP-144, then goes back to the parent issue" src="docs/media/navigate.gif" width="760"></picture></p>

## Review the pull request

Click **▶ Review**, or press <kbd>p</kbd>. The pane shows who approved, who must still review, which code owners are missing, the checks, the files and the diff.

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/media/review.png"><img alt="From the Development row of SHOP-142 to the review page of its pull request, then down to the checks and the diff" src="docs/media/review.gif" width="760"></picture></p>

## See the screenshots

Each screenshot of the description, the comments and the reviews shows right after the line that holds it, and it scrolls with the text. A screenshot in an HTML comment or in code does not load.

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/media/images.png"><img alt="Two screenshots of a cart, before and after the fix, in the description of a pull request" src="docs/media/images.gif" width="760"></picture></p>

## Play a video

A video shows its first frame. Press <kbd>v</kbd> to play the first video of the page in the pane from the top, or click **▶ Play** on the video that you want. Click **Open in QuickTime** to hear it.

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/media/play.png"><img alt="A screen recording in a pull request plays in the pane: the shopper switches the currency, and the gift card stays" src="docs/media/play.gif" width="760"></picture></p>

## Open an issue

- **Cmd-click** a Jira issue link of your site in a terminal, for example `https://<your-site>/browse/SHOP-142`. A key that a program shows as a link works too. Claude Code shows Markdown links this way.
- **The command palette** (<kbd>⌘</kbd> <kbd>⇧</kbd> <kbd>P</kbd>): select **Open Jira issue** and type the key. When the branch of the space names a key, for example `feat/shop-142-login`, the dialog fills it in.

> [!NOTE]
> Herdr makes only URLs and file paths clickable. A bare `SHOP-142` in plain text is not a link. Cmd-click also needs a personal layout. INSTALL.md sets it up when you say yes.

## Keys

| Key | On an issue | On a pull request |
|---|---|---|
| <kbd>p</kbd> | Open the review page of its PR. With several PRs, pick one. | Go to its Jira issue |
| <kbd>g</kbd> | Go to the parent, a child work item, a sub-task, a linked issue or a PR | Go to a related issue or PR |
| <kbd>⌫</kbd> | Go back | Go back |
| <kbd>v</kbd> | Not used | Play or pause the video |
| <kbd>o</kbd> | Open the issue in the browser | Open the PR in the browser |
| <kbd>r</kbd> | Fetch the page again | Fetch the page again |
| <kbd>Space</kbd> | Page down | Page down |
| <kbd>Ctrl</kbd>+<kbd>Q</kbd> | Quit at once, also while a load runs | Quit at once, also while a load runs |

Click an issue key to open it. Click a file in the file list to scroll to its diff. To copy text from the pane, hold <kbd>Shift</kbd> and drag over the text.

## Settings

`~/.config/herdr-app/mods/jira-issue/settings.json`:

| Key | Example | What it does |
|---|---|---|
| `site` | `https://your-company.atlassian.net` | Your Jira site. |
| `email` | `you@your-company.com` | The email of your Jira account. |
| `keychain_service` | `herdr-jira` | The Keychain item with your token. Optional, the default is `herdr-jira`. |
| `github_owner` | `your-github-org` | The GitHub owner of your pull requests. Optional: without it, the pane shows only the Jira counts. |

## How it works

```mermaid
flowchart LR
  A["Cmd-click a Jira link<br>or the palette action"] --> B["link.js / main.js<br>split a pane at the right"]
  B --> C["viewer/jira-view<br>Textual app"]
  C -->|REST, token from the Keychain| D[(Jira)]
  C -->|gh search prs, gh pr view| E[(GitHub)]
  C -->|Kitty image placeholders| F["Screenshots and<br>video frames"]
  C <-->|saved pages, mode 0600| G[("$TMPDIR/herdr-jira-view")]
```

The pane sends the Jira and the GitHub calls at the same time and saves each page. A new pane shows the saved page in 0.3 to 0.6 s (median of 5 runs on one Mac). The [reference](docs/reference.md) has the limits, the caches and the timings.

## Privacy and safety

> [!WARNING]
> This mod runs programs and reaches the network. Read the files before you install it.

The mod only reads. [SECURITY.md](SECURITY.md) lists the programs that it runs, the sites that it reaches and the files that it keeps, and it tells you how to report a problem.

## Development

To run the tests or make the images again, read [CONTRIBUTING.md](CONTRIBUTING.md).

<sub>The GIFs come from `scripts/demo/render.py`, with fictional data.</sub>

## License

MIT. See [LICENSE](LICENSE). The demo fonts in `docs/demo/fonts/` keep their own licenses.
