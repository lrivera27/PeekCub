Older PeekCub updaters read this copy when installing a new version. Use the [peekcub skill](../peekcub/SKILL.md) for Codex.

    ---
    name: peekcub
    description: Track all changes in PeekCub Stories when the user asks to organize or review local Git worktrees, commits or ranges as ordered slices.
    ---

    Run from the relevant checkout. Cover every requested change. Use a live slice for staged, unstaged and new files. If work has already begun, set `--base` to the revision before the first change. A live slice keeps its original base when added again. Use `--commit` to pin a finished step against its first parent, or supply both revisions to cover a range.

    Check the story order and bases with `story list --json`. Include each affected worktree. Check the full commit range with `git diff --name-status --no-renames BASE TIP`. For live work, also check `git --no-optional-locks status --short --untracked-files=all`. Account for both sides of a partial stage. Keep ignored files private. If a path is missing or blocked, report it and leave the review incomplete.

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
