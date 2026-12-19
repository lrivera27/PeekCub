PeekCub   /   A local Git diff viewer for Windows

Extract this ZIP into a folder. Keep PeekCub.pyz and PeekCub Worktrees.cmd
together. Use an approved Python 3.10+ and Git on PATH. No installer, pip
packages, sign-in or AI service is needed.

Double-click PeekCub Worktrees.cmd. The viewer uses an existing Edge or
Chrome window in app mode. If neither is detected it opens your default
browser. Close the window to stop the local session after a short delay.

Find your work
  PeekCub checks the current folder, projects directly inside Documents\Codex
  and checkouts in .codex\worktrees under your user folder. It also discovers
  their linked Git worktrees.

  Choose a card in Repositories to see only that project's worktrees. Each
  card shows its location, latest commit and how many worktrees have edits.
  Repositories opens first when there are multiple projects. A single project
  opens directly to its worktrees. Choose All worktrees to see every project
  together. PeekCub remembers which of the two tabs you choose.
  Back or Esc returns from a diff to its list and then to Repositories.

  Drop a local Git repository or worktree folder on the launcher to limit
  discovery to that project. Open folder adds a project for this session if
  Python includes the Windows folder dialog. The repository search matches
  names and paths. In a worktree list, search matches the latest commit
  title, branch, short hash, project and path. Hide clean starts enabled
  for worktrees. Clean repositories remain available in Repositories.

Review a change
  Select a worktree. The full file is scrollable, including unchanged lines.
  All changes compares HEAD to saved files. If saved files match HEAD but
  staged edits exist, PeekCub shows those edits and labels them. Staged
  compares HEAD to the index. Unstaged compares the index to saved files.
  Eligible new files appear in All changes and Unstaged.
  The file tree groups changes by folder. Click a folder to collapse it,
  Alt+click to toggle all its descendants, or use Collapse all above the tree.
  In the tree, Up and Down move focus. Left and Right close and open folders.
  Click the path above the diff to reveal the current file in the tree.

  In the diff, use the arrow keys to switch files (left/right) or changes (up/down).
  Press Ctrl+F to find text or Ctrl+G to go to a line. S toggles split view,
  W wraps lines, V marks a file viewed, R refreshes, and ? shows shortcuts.

Run directly from a terminal
  python -I -S -B PeekCub.pyz
  python -I -S -B PeekCub.pyz --browser
  python -I -S -B PeekCub.pyz "C:\src\my-project"
  python -I -S -B PeekCub.pyz --no-browser
  python -I -S -B PeekCub.pyz --no-update-check

  --browser opens a normal browser tab. --no-browser prints a private local
  address and keeps running until you press Ctrl+C or use Stop in PeekCub.
  Keep that address private. Use only launch methods permitted on your PC.

Update notifications
  Official builds check github.com/lrivera27/PeekCub on launch and every
  10 minutes while PeekCub is running. The check uses git fetch for main in
  a separate temporary directory. The Update available pill opens a summary
  and a link to the changes. To update, replace the app with a newer build.
  No code is installed automatically.
  Use --no-update-check to start offline. The updates button in the toolbar
  also lets you turn off automatic checks or check once on demand.

What stays local
  The viewer listens on 127.0.0.1. It never stages, commits, fetches in,
  or writes to the worktrees you review. Saved changes refresh locally even
  if GitHub is unreachable. If Windows file notifications are unavailable,
  PeekCub checks Git periodically.
  The selected tab, sort, Hide clean, theme, layout, wrapping and automatic
  update preference are saved in %LOCALAPPDATA%\PeekCub\preferences.json.
  File positions, viewed marks and added folders last for the session.

Limits
  Use a complete local checkout with a commit. Network drives, redirected
  paths, unresolved conflicts and certain Git filters or includes can prevent
  review. Binary and non-UTF-8 contents are omitted. Ignore rules, file size,
  links and the number of new files can limit previews. Reviews are bounded
  to 32 MiB and 200,000 input lines per scan, with an 8 MB base-file limit.
