---
name: peekcub
description: Open a local, read-only Git worktree diff viewer.
---

Run from a trusted Git checkout with installed Python 3.13+ and Git.

```
python -I -S -B "<skill>/scripts/dashboard.py" serve --open
```

The dashboard lists the current repository and its linked worktrees, plus repositories known from earlier local registrations. Use `--repo PATH` for a different checkout or repeat it for multiple repositories. No task registration is needed. Keep the private terminal link out of chat. It grants access to the repositories in this local session.

Search for a branch, project or path and select the worktree to open its full diff against HEAD. Saved edits refresh automatically. Commits move the comparison point. [Viewer details](references/review.md)

Do not stage, commit or fetch for a preview. Stop the server from the worktree list or press Ctrl+C in the terminal.
