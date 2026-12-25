---
name: peekcub
description: Track live Git edits or review PeekCub Stories.
---

Before editing, run in each worktree with the same task title.

```powershell
python -I -S -B "PeekCub.pyzw" story watch "Task title" --worktree . --json
```

Share **Stories → title → label** immediately. No commit needed.

Replace `watch …` with `show SLICE_ID --json` to verify saves, `list --json` for review only, or `--help`.
