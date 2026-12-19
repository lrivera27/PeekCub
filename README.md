# PeekCub

PeekCub is a local, read-only Git diff viewer. Choose a repository, select a worktree, then scroll through the full changed files in inline or split view. **All worktrees** shows projects together. Saved edits refresh automatically.

## Run locally

Use Python 3.10 or newer, Git on your PATH, and a browser. The app uses Python's standard library. You can run it directly from this checkout.

```sh
python -I -S -B scripts/server.py
```

Pass one or more checkout folders to limit discovery to those projects and their linked worktrees. On Windows, PeekCub can open its own window in Edge or Chrome. Pass `--browser` to use a normal tab. Keep local session links private.

## Review changes

The sidebar keeps the folder hierarchy from Git. Click a folder to fold it, Alt+click to include its descendants, or use **Collapse all** above the tree. Click the path at the top of a diff to reveal that file. Search opens matching paths temporarily and leaves other folders as you arranged them.

The viewer shows saved changes against HEAD. Use **Staged** or **Unstaged** to examine a partial stage. Press **?** to see shortcuts.

## Update notifications

Official builds check PeekCub’s `main` branch on GitHub shortly after launch and every 10 minutes while the app is running. A temporary bare Git directory keeps this separate from your checkouts. The **Update available** pill shows the latest commit and links to the comparison. Installation is manual.

For a fully offline session, add `--no-update-check` when launching. You can also turn off automatic checks in the update dialog. The viewer keeps working if GitHub is blocked.

## Build the portable Windows app

```sh
python -I -S -B scripts/build_app.py --windows dist
```

Extract `dist/PeekCub-Windows.zip` and double-click **PeekCub Worktrees.cmd**. For a single Python archive, run `python -I -S -B scripts/build_app.py PeekCub.pyz`.

See the [portable guide](portable/Readme.txt) for discovery locations, shortcuts, preferences, and review limits.
