---
name: peekcub
description: Track local Git changes on the PeekCub dashboard or preview a diff and signature map before a PR.
---

Use installed Python 3.13+ and Git in a trusted local checkout. Never stage, commit or fetch for a preview.

## Live reviews

The user runs `python -I -S -B <skill>/scripts/dashboard.py` and opens the private terminal link. It grants access to every registered review. Keep it out of chat. For a separate registry, use the same new local `PEEKCUB_HOME` path for the server and agents. Stop, Ctrl+C or five minutes without a client ends the session. Close review tabs too.

For live tracking, run this once at the worktree root before editing. Registration works even while the dashboard is closed.

```
python -I -S -B <skill>/scripts/dashboard.py add
```

The first registration pins HEAD. Supply a base revision after `add` for work already started. Saved tracked edits and commits refresh automatically. The saved diff can differ from the index. For local commits only, use `add BASE --branch NAME`.

Name planned new files individually with `--include path`. Custom ignore rules can disable new-file previews. Windows worktree reviews normalize CRLF unless local Git settings override it. Registrations retain local paths, revisions and optional map labels and coordinates until ×. Dismiss before changing the base.

## One-off review

Compare two local commits in a checkout with its own `.git` directory.

```
python -I -S -B <skill>/scripts/peekcub.py BASE HEAD
```

## Optional map

With `--map`, pipe a short JSON path on stdin. Use exact names, repository-relative paths and 1-based inclusive whole-function ranges. For multiline declarations use `[first, signatureEnd, last]`. Omit `before` for new functions. For a move or rename, add `beforeFile` or `beforeName`.

```json
{"title":"Save validates before writing","steps":[
  {"file":"src/save.py","name":"save","before":[8,16],"after":[8,18]},
  {"file":"src/check.py","name":"validate","after":[3,9],"parent":0,"call":11}
]}
```

Lead with the changed signature and one or two useful neighbors. List verified calls in source order. `parent` indexes an earlier step from zero. `call` is the line in that caller after the change. Use an array for separate paths. If the flow is uncertain, omit `--map` for the diff alone.

For live reviews, attach a map with `add --map` once the change exists. Edits invalidate old coordinates and keep the diff live. For one-off reviews, link `.git/peekcub.html` only on success. Use `peekcub.py --clear` after review or interruption, outside generation. Treat deleted lines as sensitive too. Wait for review before opening a PR.
