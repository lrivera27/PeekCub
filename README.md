# PeekCub

PeekCub is a local, read-only Git diff viewer. Choose a repository, select a worktree, then scroll through the full changed files in inline or split view. **All worktrees** shows projects together. Saved edits refresh automatically. **Stories** keeps a review in order across worktrees and commits.

## Run locally

Use Python 3.10 or newer, Git on your PATH, and a browser. The app uses Python's standard library. You can run it directly from this checkout.

```sh
python -I -S -B scripts/server.py
```

Pass one or more checkout folders to limit discovery to those projects and their linked worktrees. On Windows, PeekCub can open its own window in Edge or Chrome. Pass `--browser` to use a normal tab. Keep local session links private.

## Review changes

The sidebar keeps the folder hierarchy from Git. Click a folder to fold it, Alt+click to include its descendants, or use **Collapse all** above the tree. Click the path at the top of a diff to reveal that file. Search opens matching paths temporarily and leaves other folders as you arranged them.

The viewer shows saved changes against HEAD. Use **Staged** or **Unstaged** to examine a partial stage. Press **?** to see shortcuts.

## Follow a story

Choose **Add to story** on a worktree row, or **Stories → New story**. Give the story a name and choose its first slice. A slice opens in the same full-file diff viewer as a worktree.

| Choose | When to use it | What you see |
| --- | --- | --- |
| **Live worktree** | Work is still in progress | Saved files compared with the commit shown when you started tracking. Later commits on that branch stay in the diff. |
| **Pin commit** | One change is ready for review | The selected local commit compared with its first parent. A first commit starts from the empty tree. |
| **Choose a different base** | One slice covers several commits | A comparison starting from the local revision you choose. A live base must be an ancestor of the current checkout. |

For a stack, pin each finished step in order and keep the unfinished step live. Use the arrows or **Shift+Left / Shift+Right** to step through one story. The selector jumps to any slice in any story. **Slice reviewed** records progress across restarts. When a visible live diff changes, the mark clears. **Viewed** applies to one file during this session.

Use **…** to rename, reorder or remove a slice. Removing an entry leaves Git untouched. Live slices pause if the branch or checkout changes unexpectedly. A pinned comparison can survive removal of a linked worktree while the original repository and commit objects remain available. PeekCub never creates Git refs to retain objects.

### Optional commands and `peekclub` skill

These commands share the viewer's local story list. They work while the app is closed. Run from this checkout and point `--worktree` at the project you want to review.

```sh
python -I -S -B scripts/server.py story add "Member checkout" --worktree ../store --commit HEAD~1 --label "Apply discounts"
python -I -S -B scripts/server.py story add "Member checkout" --worktree ../store --commit HEAD --label "Shipping rates"
python -I -S -B scripts/server.py story add "Member checkout" --worktree ../store --label "Tests in progress"
python -I -S -B scripts/server.py story list --json
```

Use `--base BASE_SHA --commit TIP_SHA` for a fixed range. Omit `--worktree` to use the current checkout. Repeating an add for the same target keeps its original position and starting point. Use `story move SLICE_ID 1`, `story rename SLICE_ID "New name"` or `story remove SLICE_ID` with the IDs from `story list`.

For the portable app, substitute `PeekCub.pyz` for `scripts/server.py`. To use the optional [peekclub command list](peekclub/SKILL.md) in Codex, run `python -I -S -B PeekCub.pyz story skill` from the app's permanent folder. Save the printed text as `~/.codex/skills/peekclub/SKILL.md`. It includes the absolute app path. Generate it again if you move the app. The viewer works independently and makes no model calls.

Stories are local to your user account and span sessions and repositories, including checkouts added from the CLI. PeekCub saves names, paths, Git identifiers, order and review fingerprints in `%LOCALAPPDATA%\PeekCub\stories.sqlite3` on Windows or `$XDG_CONFIG_HOME/PeekCub/stories.sqlite3` on other systems (default `~/.config`). File contents and patches stay out of the database.

## Update notifications

Official builds check PeekCub’s `main` branch on GitHub shortly after launch and every 10 minutes while the app is running. A temporary bare Git directory keeps this separate from your checkouts. The **Update available** pill shows the latest commit and links to the comparison. Installation is manual.

For a fully offline session, add `--no-update-check` when launching. You can also turn off automatic checks in the update dialog. The viewer keeps working if GitHub is blocked.

## Build the portable Windows app

```sh
python -I -S -B scripts/build_app.py --windows dist
```

Extract `dist/PeekCub-Windows.zip` and run `python -I -S -B PeekCub.pyz` from the extracted folder. For a single Python archive, run `python -I -S -B scripts/build_app.py PeekCub.pyz`.

See the [portable guide](portable/Readme.txt) for discovery locations, shortcuts, preferences, and review limits.
