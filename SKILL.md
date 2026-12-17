---
name: peekcub
description: Use whenever you change files in a trusted local Git checkout. Add the finished branch or worktree to PeekCub before handoff or a PR. Also use for live tracking and one-off diff or signature map reviews.
---

Use installed Python 3.13+ and Git in a trusted local checkout. Never stage, commit or fetch for a preview.

## Register finished work

Before editing, record `git rev-parse HEAD` as `BASE`. For existing work, verify the starting commit.

When finished, register the change once from the checkout root, even with the dashboard closed. Skip empty diffs, user opt-outs and diffs containing sensitive data, including in deleted lines. Wait for user approval before opening a PR.

For a **fully committed branch**, get `NAME` from `git branch --show-current`.

```
python -I -S -B "<skill>/scripts/dashboard.py" add BASE --branch "NAME"
```

For **uncommitted edits or detached HEAD**, register the worktree. Append `--include "path"` for each untracked file in the change.

```
python -I -S -B "<skill>/scripts/dashboard.py" add BASE
```

If asked to track work in progress, run the worktree command before editing and reuse that review at handoff. The first registration pins the base. Omit `BASE` when updating the same review.

## Dashboard

The user runs `python -I -S -B "<skill>/scripts/dashboard.py"` and opens the private terminal link. It grants access to every registered review. Keep it out of chat. For isolation, share a new local `PEEKCUB_HOME` path between server and agents. Stop, Ctrl+C or five minutes without a client ends the session. Close review tabs too.

Branches follow local commits. Worktrees also show all saved tracked edits, which can differ from the index. Custom ignore rules can skip new files. Windows worktrees normalize CRLF unless local Git settings override it. Registrations retain paths, revisions and optional map coordinates and labels until ×.

## One-off review

Compare two local commits in a checkout with its own `.git` directory.

```
python -I -S -B "<skill>/scripts/peekcub.py" BASE HEAD
```

Link `.git/peekcub.html` only on success. Run `peekcub.py --clear` after review or interruption, outside generation.

## Optional map

Once the change exists, append `--map` to the chosen command and pipe JSON on stdin. Use exact names, repository-relative paths and 1-based inclusive whole-function ranges. For multiline declarations use `[first, signatureEnd, last]`. Omit `before` for new functions. For a move or rename, add `beforeFile` or `beforeName`.

```json
{"title":"Save validates before writing","steps":[
  {"file":"src/save.py","name":"save","before":[8,16],"after":[8,18]},
  {"file":"src/check.py","name":"validate","after":[3,9],"parent":0,"call":11}
]}
```

Lead with the changed signature and one or two useful neighbors. List verified calls in source order. `parent` indexes an earlier step from zero. `call` is the line in that caller after the change. Use an array for separate paths. If unsure, omit `--map`. Edits invalidate old coordinates and keep the diff live.
