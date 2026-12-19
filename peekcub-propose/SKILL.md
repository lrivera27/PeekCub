---
name: peekcub-propose
description: Preview proposed signatures and call flows in PeekCub before editing.
---

From a trusted Git root, pipe a UTF-8 outline to the companion `peekcub` directory.

```powershell
@'
# Save an order
orders.save -> def save(order, currency):
  + def validate(order):
  store.write
'@ | python -I -S -B "<peekcub>/scripts/dashboard.py" propose "Save orders"
```

Use `fileStem.method` at HEAD or `--base REV`. For ambiguity use `path:Owner.method`. Indent calls by two spaces. Repeat headings for more flows. `path:+ signature` adds a function in another file. Omit bodies and secrets.

Share the title only. Pipe pasted `@revise` feedback to the same command. Wait for approval, then use `start "Save orders" --proposal` with the approved title and base. No second outline needed.
