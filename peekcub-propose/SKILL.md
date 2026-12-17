---
name: peekcub-propose
description: Preview a code design before editing. Use when the user wants to see or approve proposed names, signatures or call flow in PeekCub.
---

Use the companion `peekcub` directory as `<peekcub>` (the repo root in source). From a trusted Git root, pipe a UTF-8 outline into the shared dashboard. For example in PowerShell, adapt these five lines.

```powershell
@'
src/orders.py:10
  src/orders.py:26-28 -> def save(order: Order):
    + def validate(order: Order):
    src/store.py:42
    src/log.py:+ def record(order: Order):
'@ | python -I -S -B "<peekcub>/scripts/dashboard.py" propose "Validate before saving"
```

Verify 1-based declaration ranges at HEAD or `--base REV`. Every selected line is shown. Exclude bodies and sensitive data. Indent ordered calls by two spaces under one root. `->` replaces a signature, `+` adds a helper, and `file:+` names its file.

Share the title, never the private link. If needed, the user starts `python -I -S -B "<peekcub>/scripts/dashboard.py"`. Browser edits reach you only if pasted into chat. Reuse the checkout, branch, base and title to revise. The registry keeps the outline until ×.

Wait for approval. When implementing, use `peekcub` before the first edit with the same title and point the user to the worktree row.

For a one-off in a checkout with its own `.git` directory, pipe the same outline to `python -I -S -B "<peekcub>/scripts/peekcub.py" HEAD --propose "Title"`. Link `.git/peekcub.html` on success and clear it with `peekcub.py --clear` after review.
