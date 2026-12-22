Older PeekCub updaters read this copy when installing a new version. Use the [peekcub skill](../peekcub/SKILL.md) for Codex.

    ---
    name: peekcub
    description: Organize or review Git changes in PeekCub Stories.
    ---

    Add slices in review order.

    ```powershell
    python -I -S -B "PeekCub.pyzw" story add "Story" --worktree . --label "Slice"
    ```

    Live slices retain their base (default HEAD). `--commit TIP` pins a first-parent diff. Both accept `--base PREDECESSOR`.

    After `story`, check `list --json` for order, endpoints and slice IDs. Use `move ID 1`, `rename ID "Label"` or `remove ID`.

    Check `git diff --name-status --no-renames BASE TIP` (live TIP=HEAD) and `git --no-optional-locks status --short -uall` per live worktree. Include both sides of partial staging. Keep ignored files private. Flag missing or blocked paths as incomplete.
