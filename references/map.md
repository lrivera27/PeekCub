# Verified call paths

Use this when requested or to show precise calls that local inference missed, including across files. Append `--map` to the same registration or one-off command once the changes exist. Pipe JSON on stdin. Use exact names, repository-relative paths and 1-based inclusive whole-function ranges. For multiline declarations use `[first, signatureEnd, last]`. Omit `before` for new functions. For a move or rename, add `beforeFile` or `beforeName`.

```json
{"title":"Save validates before writing","steps":[
  {"file":"src/save.py","name":"save","before":[8,16],"after":[8,18]},
  {"file":"src/check.py","name":"validate","after":[3,9],"parent":0,"call":11}
]}
```

List verified calls in order. `parent` indexes an earlier step from zero. `call` gives its new call-site line. For multiple flows, pass an array of these objects. Name each by its goal and restart parent indexes at zero. All flows appear together. Omit `--map` when unsure or if validation fails. Later edits revert to local inference for live maps.
