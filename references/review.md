# Worktree diffs

Start PeekCub in a trusted local checkout. The default local port is 17643. Use `serve --open --port 0` to run a separate session on a free port. Keep the private link local.

Press / on the worktree list to search by project, branch or folder. Enter opens the first matching checkout. A clean worktree waits for the next save. Return with Worktrees.

The viewer compares saved files with the checked-out commit. When only the index differs it shows the staged changes and labels them. A commit resets the comparison to the new HEAD. Files with uncommitted changes show the entire text, including unchanged lines. The changed-file list and Inline or Split modes are available from the diff toolbar.

Press / in Diff to find a changed file. Ctrl+F searches that file across both versions. The arrow keys move between files and sections. Shift plus up or down moves between edits. V marks a file viewed. Hide tests affects the display only.

Git ignores, unsafe links and unverifiable ignore rules can exclude new files. New files are limited to 128 paths and 4 MB of content per live diff, subject to the overall input and line limits. Binary files have no text preview. A warning appears if new files were skipped.
