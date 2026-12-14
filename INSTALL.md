# Install brief for an agent

You are a coding agent. Your person asked you to install the `jira-issue` Herdr mod on this Mac. Follow these steps in order. When the result is a pane at the right that shows a Jira issue, you are done.

`MOD_SRC` is the absolute path of the folder that holds this file. `MOD_DST` is `~/.config/herdr-app/mods/jira-issue`. Write the real paths into each command. Do not leave `MOD_SRC` as a shell variable: if it is empty, `rsync` copies `/`.

## Rules

- You must not read, print, copy, or store the Jira API token. Only the person handles it. You may check that the Keychain item exists, without `-w`.
- You must not edit other mods, the shipped layouts, or the files that Herdr generates in `~/.config/herdr-app`.
- Ask the person before you install a program, and before you change a layout.
- Ask all of your questions in one message in step 2. After that, stop only at step 5 (the token) and step 8 (the layout).

## 1. Check the machine

Run each check. Collect the results, and do not stop at the first gap.

| Check | Command | If it fails |
| --- | --- | --- |
| macOS | `uname -s` prints `Darwin` | Stop. The mod reads the token from the macOS Keychain. |
| Herdr app | `command -v herdr-app` | Stop. Tell the person to install the Herdr app. |
| Python 3 | `command -v python3` | Ask to install it (`brew install python`). |
| uv | `command -v uv` | Ask to install it (`brew install uv`). Without uv, the pane shows plain Markdown only. |
| gh, logged in | `gh auth status` | Optional. Without it, the pane shows no pull request rows and no PR page. |
| ffmpeg | `command -v ffmpeg` | Optional. Without it, a video in a PR opens in QuickTime and does not play in the pane, and a `.webm` video shows only its link. |

Then look at `MOD_DST`:

- It does not exist: this is a new install.
- It exists, and `MOD_DST/viewer/jira_view.py` exists: this is an update. Skip steps 4, 5 and 8, because `settings.json` stays. Step 2 then asks only for one issue key and for a missing program.
- It exists without `viewer/jira_view.py`: another mod has the name. Stop and tell the person. Do not overwrite it.

## 2. Ask the person, in one message

On an update, ask only for one issue key that they can open, for example `SHOP-142`. If step 1 found Python 3 or uv missing, also ask to install it. You use the key in steps 6 and 9.

On a new install, find a default for each value first, and show it in the question:

- `site`: the address of their Jira site, for example `https://your-company.atlassian.net`. Do not guess a company name, and do not search the shell history for it.
- `email`: the email of their Jira account. Default: `git config --global user.email`. If that is empty, ask with no default.
- `github_owner`: the GitHub organization of their pull requests. Default: the owner in `git -C MOD_SRC remote get-url origin`. Optional: without it, the pane shows only the Jira counts.
- One issue key that they can open, for example `SHOP-142`. You use it in step 6.
- If step 1 found Python 3 or uv missing: ask to install it.

Keep `keychain_service` at `herdr-jira` unless the person already uses that name for another item.

## 3. Copy the mod

```sh
test -f MOD_SRC/viewer/jira_view.py && rsync -a \
  --exclude README.md --exclude RECIPE.md --exclude INSTALL.md \
  --exclude '*.test.mjs' --exclude tests \
  --exclude __pycache__ --exclude .ruff_cache --exclude .git --exclude .gitignore \
  --exclude .github --exclude docs \
  MOD_SRC/ ~/.config/herdr-app/mods/jira-issue/
```

The `test -f` stops the copy when `MOD_SRC` is wrong.

`MOD_SRC` has no `settings.json`, so an update keeps the settings of the person.

## 4. Write the settings

Write `MOD_DST/settings.json` with the values from step 2:

```json
{
  "site": "https://your-company.atlassian.net",
  "email": "you@your-company.com",
  "keychain_service": "herdr-jira",
  "github_owner": "your-github-org"
}
```

Leave out `github_owner` if the person gave none. The file holds no token.

## 5. The token: the person does this step

Check whether the Keychain item exists. This command does not print the token. Put the `keychain_service` and the `email` of `settings.json` in it, each in single quotes. Write each `'` in a value as `'\''`:

```sh
security find-generic-password -s 'herdr-jira' -a '<email>' >/dev/null 2>&1 && echo found || echo missing
```

If it prints `found`, go to step 6. If it prints `missing`, get the command that stores the token. This command prints it for the `email` and the `keychain_service` of `settings.json`, and it does not read the token:

```sh
~/.config/herdr-app/mods/jira-issue/viewer/jira-view --token-command
```

Give the person these steps, then wait until they say done:

1. Open https://id.atlassian.com/manage-profile/security/api-tokens.
2. Select **Create API token with scopes**. Select the Jira app and the scope `read:jira-work`. The mod only reads.
3. Copy the token.
4. Ask the person to type the printed command in this session with the `!` prefix, so that the token does not go into the chat. You must not run it yourself. If your tool has no `!` prefix, the person runs it in a terminal of their own. It reads the token from the clipboard and gives it to `security` on stdin, so the token is in the argv of no process. For `me@example.com`, the command is:

   ```sh
   ! printf 'add-generic-password -U -s herdr-jira -a me@example.com -w %s\n' "$(pbpaste)" | security -i
   ```

Show the command exactly as `--token-command` printed it. Do not change it: it quotes the email for the shell, for `printf` and for `security`. Then run the check again. It must print `found`.

## 6. Check the token and the site

```sh
~/.config/herdr-app/mods/jira-issue/viewer/jira-view --once <KEY>
```

Use the key from step 2. The first run takes longer, because `uv` gets Rich and Textual. The command must print the issue and exit 0. If it prints an error, show the person that error, and do not show any other output. These are the usual causes:

- `401`: the token is wrong, or it belongs to another email. Go to step 5 again.
- `404`: the key does not exist, or the account cannot see it.
- A site error: `site` in `settings.json` is wrong.

## 7. Check the mod

```sh
herdr-app check ~/.config/herdr-app/mods/jira-issue
```

It must exit 0 and print `check passed: <path>`. A `WARN` line after it is not a failure. If it exits nonzero, show the person the exact error and stop.

## 8. Cmd-click: ask the person first

The palette action works now. A Cmd-click on a Jira link needs a personal layout, because Herdr runs link handlers only there. Run `herdr-app status` and read `layout`:

- A personal layout (any name other than `main`): Herdr adds `jira-issue` to its `link_handlers` list when the mod loads. Check the list in `~/.config/herdr-app/layouts/<layout>.json`. Do not edit the file.
- `main`: ask the person whether they want Cmd-click. If they say yes, run `herdr-app do layout.clone '{"name":"main","as":"my-main"}'`. Herdr switches to the clone and adds `jira-issue` to its list.

## 9. Show the result

Tell the person to open the command palette (Cmd-Shift-P), select **Open Jira issue**, and type the key from step 2. A pane at the right shows the issue. Then report:

- the checks of step 1, with the optional programs that are missing and what each one turns off,
- the settings that you wrote,
- the result of steps 6 and 7,
- whether Cmd-click is on.

To remove the mod later, delete `MOD_DST` and remove `jira-issue` from the `link_handlers` list of the layout.
