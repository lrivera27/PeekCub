# Named call flows

Start with the inferred map. It connects calls in changed files, including unambiguous imports and typed receivers across files. An approved proposal can supply its flows through `start "Task" --proposal`. For custom names, unchanged context or ambiguous calls, pipe a UTF-8 outline to `add --map` once the code exists. Use the same worktree or repeat the branch option. For a one-off, use `peekcub.py BASE HEAD --map`.

```powershell
@'
# Save an order
orders.save
  validate
  store.write

# Cancel an order
orders.cancel
  store.remove
'@ | python -I -S -B "<skill>/scripts/dashboard.py" add --map
```

- Use one root per heading. Indent each call by two spaces in source order. Include at least one changed function per flow.
- Use `Owner.method` or `fileStem.function` across files. Qualify duplicates with `path:Owner.method` or `path:function`. A bare child resolves in its caller’s file. Name new files with `--include` as usual.
- For moves or renames, write `old.save -> orders.persist`. For repeated calls, `store.write[2]` selects the second matching site in that caller.
- Check the calls yourself. PeekCub matches source and order without running code. If a name or call is ambiguous, clarify the flagged line or use verified coordinates. Never guess.

The dashboard rechecks names after saves. If a flow stops matching, its warning stays alongside the remaining flows and diff until it resolves. Resend the full outline only to change it. The limit is 128 steps and 64 KiB.

## Explicit coordinates

For unsupported syntax or overloads, pipe JSON to the same `--map` command. Use repository-relative paths and 1-based inclusive whole-function ranges. For multiline declarations use `[first, signatureEnd, last]`. Omit `before` for new functions. Use `beforeFile` and `beforeName` for moves and renames.

```json
{"title":"Save validates before writing","steps":[
  {"file":"src/save.py","name":"save","before":[8,16],"after":[8,18]},
  {"file":"src/check.py","name":"validate","after":[3,9],"parent":0,"call":11}
]}
```

`parent` indexes an earlier step from zero. `call` is the new call-site line. Use an array for multiple flows. Coordinates apply only to that diff. On further edits, `--live-map` resumes inference.
