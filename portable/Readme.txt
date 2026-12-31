PeekCub   /   A local Git project viewer for Windows

Extract this ZIP into a folder you plan to keep. Double-click PeekCub.pyzw
to open the app. Windows may show the name as just PeekCub.

Use an approved Python 3.11+ and Git on PATH. If Windows asks which app
to use, choose pythonw.exe from your existing Python installation.
No installer, pip packages, sign-in or AI service is needed.

For a desktop shortcut, right-click the extracted app and choose Send to >
Desktop (create shortcut). On Windows 11, look under Show more options.
Keep the original file in its folder.

The viewer uses your installed Edge or Chrome in app mode. If neither
is detected it opens your default browser. Close the window to stop the
local session after a short delay.

Find your work
  PeekCub checks the current folder, projects directly inside Documents\Codex
  and checkouts in .codex\worktrees under your user folder. It also discovers
  their linked Git worktrees.

  In Repositories, choose a project by name or path. Click the card for
  Worktrees or its Commits button for history. Hover over a card or focus
  it with the keyboard to prepare its worktree list. With one unsaved project
  and no saved tab, PeekCub opens Worktrees directly. You can open a
  branch while Git loads commit titles and counts in the background.
  New worktrees appear automatically, even during the initial checks.

  PeekCub remembers your last top-level tab. Turn on Menu > Start in Stories
  to open Stories at every launch. Turn it off to resume your last tab.
  Press / to search. Enter opens the first match.
  Press Down to focus the results, then use the arrow keys to move between
  them. Tab moves to the actions beside each result.

  Open Menu in the upper right for themes and keyboard shortcuts. A review
  also has commands such as Find in file and Copy relative path. PeekCub
  follows your system's reduced motion setting.
  The back arrow and Esc return to the list you came from. Esc closes an
  open dialog or clears a search first. Back and Forward remember each
  visit's search and scroll position within the open window.

  Click a repository's star to keep it in Favorites at the top. Click
  again to return it to its previous place. Drag the six-dot handle to
  reorder cards within either section or click it for move and sort
  options. Alt+Up and Alt+Down move the focused card one place. While
  searching, only matching cards move. PeekCub remembers this order
  across launches and uses it in New story and Git graph.

  Choose Repositories > Add repositories or press Ctrl+O if Python includes
  the Windows folder dialog. Choose a checkout to save and open it. Picking
  a linked worktree saves its main repository.

  Choose a parent folder to add several projects at once. PeekCub looks
  inside direct children and one further level of grouping folders.
  It skips links and stops at each repository. Filter by name or path,
  check the folders you want, then choose Add.

  A bookmark marks saved repositories. Open Saved to forget selected
  folders without deleting files or Stories. Automatically discovered
  projects still appear. Missing folders keep their cards and become
  available automatically when they return.

  Pass a repository or worktree path after PeekCub.pyzw to see it
  alongside your saved projects. Launch without paths to include
  automatically discovered projects. The repository search matches
  names and paths. In a worktree list, search matches the latest commit
  title, branch, short hash, project and path. Turn on Hide clean to hide
  checkouts with no edits. PeekCub remembers this setting. Click a branch
  for saved edits or its latest commit to review that revision. After all
  matching checks succeed, the footer shows totals for changed worktrees.

Browse commits
  Commits shows up to three changed worktrees above recent commits. Choose
  Show all for the rest. Select a branch to follow its history. Search by
  message, author, branch, tag, hash (four or more characters) or changed
  filename. Matching commits appear first. Load or search older commits at
  the bottom. File and line totals load as you scroll. Press R to refresh.
  Click a commit to open its first-parent diff. Use the result arrows or
  Shift+Up and Shift+Down to step through the loaded results. Add to story
  beside a commit selects that exact revision in the Story picker.

  Choose Menu > Git graph from a list. It opens the current repository
  or lets you pick one if needed. Click a commit for its first-parent
  diff or a working tree for live edits. Shift+Up and Shift+Down move between
  rows. Filter by branch, search history, or press R to refresh the graph.
  For a range, select a commit, choose Compare from, then select the end.
  Click the starting hash to clear it.
  Drag the divider under the graph or use its up and down arrows to move
  it one row at a time. Double-click the grip to reset. With the divider
  focused, Up and Down adjust the height and Enter resets it.

Follow a live project
  Open a live Story slice or worktree. Changes shows the diff. All files
  shows the saved project, including unchanged files and new files Git
  does not ignore. Both views refresh on save, even before the first
  commit. Switch back to Changes to resume your review.

  Press / to filter paths. Large files open in pages. Find and line
  numbers apply to the current page. Linked files, nested repositories
  and deleted paths stay out of All files. In Changes, use Hide deleted
  and Hide tests to narrow the list without changing the review totals.

Review a change
  Select a worktree. The full file is scrollable, including unchanged lines.
  In Split, drag either bottom scrollbar to move both panes horizontally.
  Drag the bar on the right to scroll vertically. Click a colored marker
  to jump to that change.
  All changes lists changes to saved files and the index. A file that
  matches HEAD on disk but differs in the index is labeled Staged. When
  both versions differ, choose Staged to compare HEAD to the index or
  Unstaged to compare the index to saved files. All changes and Unstaged
  skip untracked files under bin/ and obj/ at any depth, even without a
  .gitignore. All files still lists them if Git allows them. Tracked and
  staged changes remain visible.
  Changes and All files highlight SQL, JSON and TOML, including UTF-8
  and recognized UTF-16 files. Use Inline or Split to compare changes.
  PeekCub never runs SQL or connects to a database.
  Large files and patches open in pages. Enter a page number and press
  Enter to jump. Large tracked UTF-16 files offer a text preview and
  Show hex. These byte-based pages do not contribute line totals.
  Binary files and unsupported encodings show bytes before and after.
  Next difference jumps to the next page containing a changed byte.
  The file tree groups changes by folder. Click a folder to collapse it,
  Alt+click to toggle all its descendants, or use Collapse all above the tree.
  In the tree, Up and Down move focus. Left and Right close and open folders.
  Use Home and End for the first and last row, or Page Up and Page Down
  to move a screen at a time.
  Click the path above the diff to reveal the current file in the tree.
  Right-click a file or the path above the viewer to choose Copy full path
  or Copy relative path. Shift+F10 opens the same menu for a focused file.
  Deleted and historical files may no longer exist at the copied path.

  In the diff, use the arrow keys to switch files (left/right) or changes (up/down).
  Press Ctrl+F to find text or Ctrl+G to go to a line. S toggles split view,
  W wraps lines, R refreshes, and ? shows shortcuts.

Follow a story
  To follow an agent, ask it to use PeekCub for the task. Open the Story
  and live slice it names. A clean slice says Watching. Keep it open to
  see saved edits without staging, committing or refreshing the page.
  The Stories tab counts live slices, including paused ones. On small
  screens a dot indicates that live slices are available.

  Choose Add to story on a worktree row, or Stories > New story. Choose a
  repository and a worktree for each slice. One Story can span projects.
  Pin a commit for a finished step. Use Live worktree for a step in
  progress. It keeps the starting commit so new commits and saved edits
  stay visible. A branch switch pauses the live slice.
  A pinned commit compares against its first parent. Choose a different base
  to cover several commits. All revisions must be available locally.

  Review next opens the first unreviewed slice that matches your search.
  It works on folded stories and skips known empty, paused or blocked slices.
  Open any slice to read the full diff. Shift+Left and Shift+Right move
  through a story. The selector jumps between stories. Click a commit hash
  in the list or diff to change the start of a live slice or either end of
  a pinned slice. Pick a recent commit or use Other local revision to enter
  a hash, branch, tag or HEAD~1. Save updates the slice in place.
  You can open a slice while counts load. Press R in Stories to recount
  the visible slices. Counts shared with the worktree list stay in memory.
  Use the pencil to edit, reorder or remove a slice. Git stays intact.
  Choose Delete on a Story heading or press Del on its title. Confirm to
  remove the Story and all its slices, including any hidden by search.
  Your files and commits stay in place.
  Use Base to index and Unstaged for a live slice. Return to All changes
  to mark the slice reviewed. The mark clears when the comparison changes.

  Optional commands from the extracted folder
    python -I -S -B PeekCub.pyzw story watch "Checkout" --worktree C:\src\store
    python -I -S -B PeekCub.pyzw story list
    python -I -S -B PeekCub.pyzw story --help

  Run story watch before editing. It registers the worktree and exits.
  Existing changes in that checkout are included. Before the first commit
  the comparison starts at Empty tree. The same Story name, worktree and
  branch keep their starting point. Give parallel sessions distinct
  worktrees and --label values under the same Story.
  Use story add "Checkout" --worktree C:\src\store --commit HEAD for a pin.
  Use story edit SLICE_ID --base REV to change a starting point in place.
  For a pinned slice, add --commit TIP or use --first-parent --commit TIP.
  Use story show SLICE_ID --json for current counts and paths. Add --file
  "relative/path" for changed lines. Check both --scope staged and
  --scope unstaged for partial staging. Open paged files in the viewer.
  Use story rename-story STORY_ID "Title" to rename a whole Story.

  To generate a local skill, run the matching command from the permanent
  app folder. Choose --shell bash for Git Bash or --shell powershell for
  PowerShell. These PowerShell examples preserve existing customizations.
    python -I -S -B PeekCub.pyzw story skill --shell bash --output "$HOME/.claude/skills/peekcub/SKILL.md"
    python -I -S -B PeekCub.pyzw story skill --shell powershell --output "$HOME/.codex/skills/peekcub/SKILL.md"
  Omit --output to print the skill. Regenerate it if you move PeekCub.

Optional terminal commands
  python -I -S -B PeekCub.pyzw
  python -I -S -B PeekCub.pyzw --browser
  python -I -S -B PeekCub.pyzw "C:\src\my-project"
  python -I -S -B PeekCub.pyzw --no-browser
  python -I -S -B PeekCub.pyzw --no-update-check

  --browser opens a normal browser tab. --no-browser prints a private local
  address and keeps running until you press Ctrl+C or choose Menu >
  Stop session from a list and confirm.
  Keep that address private. Use only launch methods permitted on your PC.

Update PeekCub
  Open Updates in the toolbar or Menu > PeekCub updates. Choose Check now
  to check manually. Official builds also check github.com/lrivera27/PeekCub
  in the background at launch and every 10 minutes using a separate
  temporary Git directory.
  When Update available appears, open it and choose Update and restart to
  install the displayed version. PeekCub downloads a snapshot and rechecks
  its history before replacing the app. Use a writable folder for PeekCub.pyzw.
  Stories and preferences stay in place. A check never installs an update.
  With --no-browser or a fixed port, click Update, then restart manually.
  If the app says Unknown version, Check now looks for an exact match
  among recent official builds. If an older copy has no Updates option,
  close it and replace PeekCub.pyzw once with the current Windows build.
  Use --no-update-check to disable all network checks for the session.

What stays local
  The viewer listens on 127.0.0.1. It never stages, commits, fetches in,
  or writes to the worktrees you review. Saved changes refresh locally even
  if GitHub is unreachable. Windows notifications also refresh worktrees,
  commits and visible live Story slices between periodic checks. If file
  notifications are unavailable, PeekCub checks Git periodically.
  The selected tab, sort, Hide clean, theme, layout, wrapping and automatic
  update preference are saved in %LOCALAPPDATA%\PeekCub\preferences.json.
  Stories span sessions and repositories. Names, checkout paths, commit
  IDs, order and review fingerprints stay in %LOCALAPPDATA%\PeekCub\stories.sqlite3.
  Chosen repository paths stay in %LOCALAPPDATA%\PeekCub\repositories.sqlite3.
  No file contents or patches are saved. File positions last for the session.

Review coverage
  Use a complete local checkout with a commit. Network drives, redirected
  paths, unresolved conflicts and certain Git filters or includes can prevent
  review. PeekCub shows blocked paths and explains why it cannot open them.
  If it cannot verify the change list or Git ignore rules, review pauses.
  Incomplete slices cannot be marked reviewed. Open a nested repository
  separately to inspect changes inside it.

  The inline view holds up to 32 MiB and 200,000 input lines. Larger
  changes and individual base or new files over 8 MB use pages. The file
  list includes every changed path regardless of the inline budget.
