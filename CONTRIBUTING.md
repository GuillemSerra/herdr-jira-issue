# Contributing

This page tells you how to run the tests, make the README images again, and find a file.

## Tests and images

Run the tests:

```sh
node --test jira-key.test.mjs
cd viewer && uv run --no-project --with 'rich>=14,<15' --with 'textual>=8,<9' \
  python3 -m unittest discover -s tests -t .
```

CI runs the same tests on Python 3.11 and 3.13 for each push.

Make the images again. You need `uv`, `rsvg-convert` (`brew install librsvg`) and `ffmpeg`. The command needs no Jira, no GitHub and no network:

```sh
uv run --no-project --with 'rich>=14,<15' --with 'textual>=8,<9' --with fonttools \
  python3 scripts/demo/render.py
```

| File | What it does |
| --- | --- |
| `mod.json` | The palette entry, the dialog size and the link rule. |
| `main.js` | The **Open Jira issue** dialog. |
| `link.js` | The Cmd-click handler, and the split that starts the viewer. |
| `jira-key.js` | The key and URL rules, with no Herdr imports, so `node --test` can load them. |
| `viewer/` | The Textual viewer: `jira-view` starts it, `jira_view.py` reads the settings and the token, fetches the issue and saves the pages, `jira_rich.py` renders the issue, `pr_rich.py` renders a pull request, `kitty.py` sends the images, `jira_tui.py` is the app. |
| `settings.example.json` | The settings template. |
| `INSTALL.md` | The install brief for a coding agent. |
| `RECIPE.md` | The brief to build this mod again from an empty folder. |
| `scripts/demo/` | The script that draws every image, and its fictional data. |
| `docs/` | The brand kit, the media, the demo fonts and the [reference](docs/reference.md). |
| `LICENSE` | The MIT license. |
