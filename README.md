# PeekCub

PeekCub is a local, read-only Git diff viewer. Choose a repository, select a worktree, then scroll through the full changed files in inline or split view. **All worktrees** shows projects together. Saved edits refresh automatically.

## Run locally

Use Python 3.10 or newer, Git on your PATH, and a browser. The app uses Python's standard library. You can run it directly from this checkout.

```sh
python -I -S -B scripts/server.py
```

Pass one or more checkout folders to limit discovery to those projects and their linked worktrees. On Windows, PeekCub can open its own window in Edge or Chrome. Pass `--browser` to use a normal tab. Keep local session links private.

## Build the portable Windows app

```sh
python -I -S -B scripts/build_app.py --windows dist
```

Extract `dist/PeekCub-Windows.zip` and double-click **PeekCub Worktrees.cmd**. For a single Python archive, run `python -I -S -B scripts/build_app.py PeekCub.pyz`.

See the [portable guide](portable/Readme.txt) for discovery locations, shortcuts, preferences, and review limits.
