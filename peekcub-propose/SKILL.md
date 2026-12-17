---
name: peekcub-propose
description: Preview a code design before editing. Use when the user wants to see or approve proposed names, signatures or call flow in PeekCub.
---

Use the companion `peekcub` directory as `<peekcub>` (the repo root in source). From a trusted Git root, pipe a UTF-8 outline into the shared dashboard. Adapt this PowerShell example.

```powershell
@'
# Save an order
src/orders.py:10
  src/orders.py:26-28 -> def save(order: Order):
    + def validate(order: Order):
# Cancel an order
src/orders.py:50
  src/store.py:42
'@ | python -I -S -B "<peekcub>/scripts/dashboard.py" propose "Save and cancel orders"
```

Verify 1-based declaration ranges at HEAD or `--base REV`. Exclude bodies and sensitive data. Indent ordered calls by two spaces. For multiple flows, give each a `# Goal` and one root. They share a canvas. `->` replaces a signature, `+` adds a helper, and `file:+` names its file.

Share the title, never the private link. If needed, the user starts `python -I -S -B "<peekcub>/scripts/dashboard.py"`. Browser edits reach you only if pasted into chat. Reuse the checkout, branch, base and title to revise. The registry keeps the outline until ×.

Wait for approval. Start `peekcub` before editing with the same title. Once implemented, keep the approved headings and order, replace proposed signatures with actual method names and attach the named outline with `--map`. Point the user to the worktree row.

For a one-off in a checkout with its own `.git` directory, pipe the same outline to `python -I -S -B "<peekcub>/scripts/peekcub.py" HEAD --propose "Title"`. Link `.git/peekcub.html` on success and clear it with `peekcub.py --clear` after review.
