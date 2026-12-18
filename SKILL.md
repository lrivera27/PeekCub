---
name: peekcub
description: Before the first edit on a coding task or PR, name the task and start PeekCub’s live map and diff in a trusted local Git checkout. Reuse the review at handoff. Also use for existing Git changes.
---

## Before editing

Register once from the target worktree root, even if the dashboard is closed. Use installed Python 3.13+ and Git. Skip read-only tasks, sensitive checkouts and user opt-outs. For a design proposal use `peekcub-propose`.

```
python -I -S -B "<skill>/scripts/dashboard.py" add --live-map --title "TASK"
```

Replace `TASK` with a short title describing the change, such as “Prevent duplicate invoices”. Reuse an approved proposal's title when available. Keep branch names, IDs and sensitive details out. Refer to the review by title.

`<skill>` is this skill's directory. The first registration pins HEAD. Append `--include "path"` for each planned untracked file. Omit `--title` on later updates to keep the name.

- For work already underway, supply its starting revision after `add`.
- For commits alone, use `add BASE --branch "NAME" --live-map --title "TASK"`.

## During review

Saved files and commits refresh locally. Calls within changed files are inferred automatically. For requested flows, approved designs or calls across files, pipe a [named outline](references/map.md) to the same registration with `--map` once the calls exist. Reuse the flow names. PeekCub follows line shifts. Reserve JSON for unresolved cases.

Map opens centered on the whole change, and Diff opens with Changed files visible. Diff shows whole changed text files, including unchanged lines. Large files render a scrolling window of rows; section and edit shortcuts still jump between changes. **Hide tests** toggles common test directories and file names in both Map and Diff; it changes only the view, not the checkout, snapshot contents, or test execution. Other edits appear in the diff. The saved diff can differ from the index. Custom ignores may skip new files.

The user runs `python -I -S -B "<skill>/scripts/dashboard.py"`. It listens on `127.0.0.1:17643` by default; the private link still changes each session. If the port is occupied, use the running instance or stop it before restarting. For a second instance, append `serve --port 17644`; use `serve --port 0` to choose a free port automatically. Keep the private terminal link out of chat. It grants access to every registered review. For isolation, use the same new local `PEEKCUB_HOME` for server and agents. The dashboard stays running until you select Stop or press Ctrl+C. Close tabs too. × dismisses a row.

At handoff, check for missing files, name the same row and request approval of its Diff before opening a PR. Never stage, commit or fetch for a preview.

## One-off review

Compare two local commits in a checkout with its own `.git` directory.

```
python -I -S -B "<skill>/scripts/peekcub.py" BASE HEAD
```

Link `.git/peekcub.html` only on success. Run `peekcub.py --clear` after review or interruption, outside generation.
