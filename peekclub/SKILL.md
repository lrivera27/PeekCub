---
name: peekclub
description: Add and order local Git worktrees or commits in PeekCub Stories when the user asks to track slices for review. Run from the relevant checkout. A live slice keeps its starting commit. A pinned slice compares a commit with its first parent or the supplied base.
---

```powershell
python -I -S -B "PeekCub.pyzw" story list --json
python -I -S -B "PeekCub.pyzw" story add "Story name" --worktree . --label "Slice name"
python -I -S -B "PeekCub.pyzw" story add "Story name" --worktree "C:/path/to/checkout" --base BASE_SHA --label "Slice name"
python -I -S -B "PeekCub.pyzw" story add "Story name" --commit HEAD --label "Slice name"
python -I -S -B "PeekCub.pyzw" story add "Story name" --base BASE_SHA --commit TIP_SHA --label "Slice name"
python -I -S -B "PeekCub.pyzw" story move SLICE_ID 1
python -I -S -B "PeekCub.pyzw" story rename SLICE_ID "New slice name"
python -I -S -B "PeekCub.pyzw" story remove SLICE_ID
```
