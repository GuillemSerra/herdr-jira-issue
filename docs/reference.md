# Reference

The details behind the [README](../README.md): what the pane can and cannot do, how it loads fast, and where it keeps files.

## Limits

- Herdr makes only URLs and file paths clickable. A bare `SHOP-142` in plain text is not a link. It is clickable only when the program shows it as a link (an OSC 8 hyperlink) to your site.
- A Cmd-click on a URL of another site, or a Jira page without an issue key, goes to the next link handler or to the browser.
- The child work items come from the Jira search `parent = <KEY>`, in Jira rank order, at most 500. The search runs at the same time as the issue request. A sub-task shows only under Sub-tasks. When the search fails, the page still shows, with one line that names the error.
- The Jira counts come from the Development field. The pull request rows come from `gh search prs "<KEY>" --owner <github_owner>`: a PR shows when its title, branch or description names the key, as in Jira. Jira keeps the PR links in its `dev-status` API, and a scoped token cannot read it.
- Click a pull request row to open it in the browser, or **▶ Review** to open it in the pane. The pane sends the Jira requests and the `gh` calls of an issue at the same time, so the issue page waits for the slower of the two. That is usually `gh`, at about 3 seconds. A PR page takes 2 to 3 seconds, but it usually loads in the background before you click **▶ Review**. See [Faster pages](#faster-pages) below.
- In the description, the comments and the reviews of a PR page, a link of your site to an issue (`/browse/SHOP-142` or `?selectedIssue=SHOP-142`, as for a Cmd-click) opens the issue in the pane, and any other `http` or `https` link opens the browser. A link to an issue of another Jira site opens the browser and shows its host. A key such as `SHOP-142` is a link when `SHOP` is one of your Jira projects.
- The Reviewers part reads the CODEOWNERS file of the base branch and the members of each owner team through `gh api`. If `gh` cannot read the team members (the `read:org` scope), a team row does not show the approval of its members.
- The page cannot read the branch protection without admin access. It does not know how many approvals the base branch needs, or if the code owners must approve. It uses the review decision of GitHub: approved, changes requested or review required.
- The screenshots need a terminal that draws Kitty images with Unicode placeholders, as Herdr does. Each screenshot shows right after the line that holds it. A screenshot in an HTML comment or in code does not load. A PR with screenshots adds 1 to 3 `gh api` calls for the HTML of the description, the comments and the reviews. A PR with more than 100 comments or more than 100 reviews adds one call for each later page of 100 that holds a shown comment or review with a screenshot. The pane loads only the screenshots and videos of the description and of the comments and reviews that the page shows, so a comment or review that the page does not show loads nothing. GitHub gives a signed link that works for about 5 minutes, so the pane downloads each image one time. It reads the size in the file header first: an image of more than 40 million pixels, or a file that is not a PNG, GIF, JPEG or WebP image (an SVG, for example), shows only its link. It converts the image to PNG with `sips` (a GIF shows its first frame), shrinks it to 1600 px at most, and keeps it in `<temp folder>/herdr-jira-view/images/`. Delete that folder to free the space. An image that fails to load shows only its link.
- A PR can also link a file of a GitHub repo, as `![](https://github.com/<org>/<repo>/blob/<branch>/<path>.gif?raw=true)`. The pane shows a `.png`, `.jpg`, `.jpeg`, `.gif` or `.webp` file as an image, and a `.mp4`, `.mov` or `.webm` file as a video. A video link can stand alone in the text, as in `Video: <link>`. A bare image link is not shown, as on GitHub. For each file, the pane asks `gh api repos/<org>/<repo>/contents/<path>?ref=<branch>` for a signed download link, and downloads the file one time. A page shows at most 20 repo files. A link after the first 20 stays a link. The cache keeps the file by its link. A new version of the file on the same branch path does not show until you delete the images folder.
- A video in a PR (a `<video>` tag, or a line with only a GitHub asset link) downloads one time, up to 100 MB. `qlmanage` makes its first frame, and the file is `<uuid>.mp4` next to the PNG in the same folder. `qlmanage` cannot read a `.webm` video, so `ffmpeg` makes its first frame. Without `ffmpeg`, a `.webm` video shows only its link and does not download. When `qlmanage` or `ffmpeg` ends and gives no first frame, the pane writes `<uuid>.noposter` and shows only the link of that video until you delete the images folder. A timeout does not write it, so the next load or `r` tries again. The video shows its first frame with the buttons **▶ Play** and **Open in QuickTime**, right after the line that holds it. **▶ Play** or `v` needs `ffmpeg`. It cuts the video into frames at 8 per second (the first 300 seconds) in `<uuid>.frames/`, one time, and the pane sends them one by one. `v` plays the first video that the page shows, from the top, and pauses the video that plays. Without `ffmpeg`, **▶ Play** opens the video in QuickTime. A video that fails to load shows only its link. Delete the images folder to free the space.
- The PR page shows the first 2000 lines of the diff, with no syntax colors. Press `o` to see the rest on GitHub. If `gh pr diff` fails, for example for a diff that is too large for GitHub, the page still loads and the Diff part shows the error. You cannot comment or approve from the pane.
- The pane fetches the issue again every 2 hours and when you press `r`.

## Faster pages

- After an issue page loads, the pane loads the PR pages of its pull requests in the background, one at a time. **▶ Review** then shows the PR page at once.
- When you go to a page or back to a page, the pane shows the page that it has at once. If that page is older than 60 seconds, the pane loads it again.
- The pane saves each page that it loads in `<temp folder>/herdr-jira-view/pages/`, one JSON file for each issue key or PR URL. When a new pane opens that issue or PR, it shows the saved page at once and then loads the fresh page.
- The status line shows `saved HH:MM` for a saved page and `fetched HH:MM` for a fresh page, and `loading…` while a load runs. If the fresh load fails, the pane keeps the saved page and shows the error above it.
- A saved page holds what the page shows: the issue fields, the comments and the pull request rows, or the PR description, comments, reviews and diff. It holds no token and no signed image link. Only your macOS user can read the folder (mode 0700) and its files (mode 0600).
- To delete the saved pages, run `rm -r "$TMPDIR/herdr-jira-view/pages"`. The pane makes the folder again at the next load.

### Timings

The numbers are medians of 5 runs on one Mac. "Before" is the build before the saved pages and the background loads.

| | Before | Now |
|---|---|---|
| New pane to a page on screen | 4.1 to 4.3 s | 0.3 to 0.6 s (saved page) |
| New pane to the fresh page | 4.1 to 4.3 s | 2.9 to 3.2 s |
| **▶ Review** to the PR page | 2.4 to 2.5 s | 0.02 to 0.25 s |
