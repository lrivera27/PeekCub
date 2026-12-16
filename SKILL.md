---
name: peekcub
description: Show the shape of a local Git change before a PR, with an offline signature map and navigable diff in one HTML file.
---

Run from the trusted checkout root with its own local `.git` directory. Use installed Python 3.13+ and Git. Compare committed revisions only. Never stage, commit or fetch to prepare a preview.

```
python -I -S -B <skill>/scripts/peekcub.py BASE HEAD --map
```

Pipe a short JSON path on stdin. Use exact names, repository-relative paths and 1-based inclusive line ranges from Git. Include the whole function. For a multiline declaration use `[first, signatureEnd, last]`. Omit `before` for a new method in a changed file. For a move or rename, add `beforeFile` or `beforeName`.

```json
{"title":"Save validates before writing","steps":[
  {"file":"src/save.py","name":"save","before":[8,16],"after":[8,18]},
  {"file":"src/check.py","name":"validate","after":[3,9],"parent":0,"call":11}
]}
```

Lead with the changed signature and one or two useful neighbors. List verified calls in source order. `parent` indexes an earlier step from zero. `call` is the line in that caller after the change. Use an array for separate paths. If the flow is uncertain, omit `--map` for the diff alone.

On success, link `.git/peekcub.html` locally and wait for review before opening a PR. Treat the preview like source, including removed lines. Regenerating replaces it. A failed run may leave an older preview. When finished reviewing or after an interruption, use `--clear` to discard the preview and marked staging copies. Never clear during generation.
