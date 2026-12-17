---
name: peekcub
description: Use before the first edit on a coding task or PR in a trusted local Git checkout. Start PeekCub's live map and diff, then reuse that review at handoff. Also use for reviewing existing Git changes.
---

## Before editing

Register once from the target worktree root, even if the dashboard is closed. Use installed Python 3.13+ and Git. Skip read-only tasks, sensitive checkouts and user opt-outs. For a design proposal use `peekcub-propose`.

```
python -I -S -B "<skill>/scripts/dashboard.py" add --live-map
```

`<skill>` is this skill's directory. The first registration pins HEAD. Tell the user which worktree row to open. Append `--include "path"` for each planned untracked file. Repeat only to add names or a [verified map](references/map.md).

- For work already underway, supply its starting revision after `add`.
- For commits alone, use `add BASE --branch "NAME" --live-map`.

## During review

Saved tracked files and commits refresh locally. The map infers calls within changed files and shows full functions and up to two neighbors per path. Other edits still appear in the diff. The saved diff can differ from the index. Custom ignores may skip new files.

The user runs `python -I -S -B "<skill>/scripts/dashboard.py"`. Keep the private terminal link out of chat. It grants access to every registered review. For isolation, use the same new local `PEEKCUB_HOME` for server and agents. Stop, Ctrl+C or five idle minutes ends the session. Close tabs too. × dismisses a row.

At handoff, check for missing files, name the same row and request approval of its Diff before opening a PR. Never stage, commit or fetch for a preview.

## One-off review

Compare two local commits in a checkout with its own `.git` directory.

```
python -I -S -B "<skill>/scripts/peekcub.py" BASE HEAD
```

Link `.git/peekcub.html` only on success. Run `peekcub.py --clear` after review or interruption, outside generation.
