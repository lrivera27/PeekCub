# PeekCub

PeekCub is a local, read-only viewer for Git projects. Open a live **Story** to follow a coding session. Switch between **Changes** and **All files** as edits are saved, even before the first commit. You can also review commits and compare revisions.

## Open on Windows

Extract **PeekCub-Windows.zip**, then double-click **PeekCub.pyzw**. Windows may display the file as **PeekCub**. With the windowed Python association, PeekCub opens directly in its own browser window without a terminal. Close the window to end that session.

If Windows asks which app to use, select the windowed Python interpreter (`pythonw.exe`) from your existing approved Python installation. You can make a desktop shortcut to the extracted file with **Send to → Desktop (create shortcut)**. Keep the original file in place.

## Run locally

Use Python 3.11 or newer, Git on your PATH, and a browser. The app uses Python's standard library. You can run it directly from this checkout.

```sh
python -I -S -B scripts/server.py
```

Saved repositories appear on every launch. Pass one or more checkout folders to show those projects alongside your saved repositories. Launch without paths to include automatically discovered projects. On Windows, PeekCub can open its own window in Edge or Chrome. Pass `--browser` to use a normal tab. Keep local session links private.

## Find your way around

**Stories** is the first tab. To open it every time you start PeekCub, turn on **Menu → Start in Stories**. Turn it off to resume the last tab you chose. Reloading a page or going back keeps your current place.

**Repositories** lists local projects by name and path. Select a card to open **Worktrees** or choose **Commits** on that card to go straight to its history. With a single unsaved project and no saved tab, PeekCub opens that project’s worktrees. The list of repositories loads without running Git in each project.

Click the star on a card to keep it in **Favorites** at the top. Click again to return it to its place in the regular list. Drag the six-dot handle to reorder cards within either section, or click it to move a card or sort the section A–Z. With a card focused, **Alt+↑** and **Alt+↓** move it one place. During a search, only matching cards change places.

PeekCub remembers both sections across launches and uses the same order in **New story** and **Git graph**. A star changes where a project appears. The bookmark shows which folders PeekCub will reopen.

On Windows, choose **Repositories → Add repositories** or press **Ctrl+O** with the folder picker available.

- Choose a Git checkout to save and open it. A linked worktree saves the main repository, so removing that worktree leaves the project available.
- Choose a parent folder to add several projects at once. PeekCub checks direct children and one more level of grouping folders. It skips links and stops at each repository. Filter by name or path, adjust the checkboxes and choose **Add**. Only the selected repositories are saved.
- A bookmark marks a saved project. Open **Saved** to forget selected folders. This keeps files and Stories intact. Automatically discovered repositories still appear. An unavailable folder keeps its card, star and position in **Repositories**. Its actions return automatically when the folder is available.

PeekCub stores the chosen paths, favorites and order in `repositories.sqlite3` beside its settings. The folder picker requires Python’s standard Tk support.

**Worktrees** shows the selected repository’s checkouts, newest first. Hover over a repository card or focus it with the keyboard and PeekCub prepares its list from local checkout metadata. You can open a branch as soon as it appears. Git resolves commit IDs, titles and change counts in the background. Click the latest commit below a branch to review that revision.

New worktrees appear automatically. On Windows, PeekCub listens for new checkouts even while the first counts are pending. Turn on **Hide clean** to hide checkouts once PeekCub confirms they have no changes. PeekCub remembers this choice.

The footer totals the changes in matching worktrees once all checks succeed. Switching between **Commits** and **Worktrees** keeps their searches separate for each repository within the open window.

**Commits** shows the selected repository’s history. Up to three worktrees with uncommitted changes appear above recent commits. **Show all** reveals the rest. Click a branch for the live diff or a commit for its changes against its first parent. A first commit starts from the empty tree. While reading a diff, use the result arrows or **Shift+↑** and **Shift+↓** to step through the loaded results.

Choose a branch to follow its history, including branches without an open checkout. Search matches messages, authors, branch and tag labels, hashes of at least four characters and changed file paths. Matching commits appear first during search. Use **Load older commits** or **Search older commits** to continue. File and line totals load as rows come into view. Press **R** to refresh history and counts.

Press **/** to search, **Enter** to open the first match, or **↓** to move into the results. Use the arrow keys to move between results. Press **Tab** on a repository card to reach **Commits**, or on a worktree to reach **Add to story**.

Open **Menu** in the upper right to switch themes or see keyboard shortcuts. In a diff, the menu also offers file commands such as **Go to line** and **Copy relative path**. Use **Esc** to dismiss it. PeekCub respects the system's reduced motion setting.

To disconnect every window using this session, return to a list and choose **Menu → Stop session**, then confirm.

## Go back to your work

Use the back arrow or **Esc** to return to the list you came from. If you open a different repository from **Worktrees**, going back restores the previous repository’s search and scroll position. Esc clears an active search or closes a dialog first. Browser Back and Forward follow the same visits.

Within the open window, PeekCub remembers the file and position for each comparison. Switching commits, clearing graph search or returning to a branch brings you back to the selection you left when it is still available.

## Review changes

Open a live Story slice or worktree. **Changes** shows the diff. **All files** opens the saved project with plain line numbers and syntax highlighting. Switch back to **Changes** to resume your comparison. Each view remembers its file, filter and reading position in the open window.

In **All files**, press **/** to filter paths, **Ctrl+F** to find text or **Ctrl+G** to jump to a line. Large files open in pages. Find and line numbers apply to the current page. Binary files have a hex preview. The tree includes unchanged tracked files and new files Git does not ignore. Deleted paths, linked files and nested repositories stay out. If PeekCub cannot verify ignore rules, it shows a warning and limits the list to tracked files.

You can also choose **All files** beside a worktree, including a clean checkout. A repository with one worktree has the same shortcut beside **Commits** and **Worktrees**. Historical comparisons and pinned slices stay on their selected revisions.

When a comparison includes deletions, **Hide deleted** removes them from the visible list. Combine it with **Hide tests** to narrow the review. Clear the filters to see those changes again. Filtering leaves the underlying comparison and Story totals intact.

The sidebar keeps the folder hierarchy from Git. Click a folder to fold it, Alt+click to include its descendants, or use **Collapse all** above the tree. Click the path at the top of a diff to reveal that file. Search opens matching paths temporarily and leaves other folders as you arranged them.

Right-click a file in **Changes** or **All files**, or the filename above the viewer, and choose **Copy full path** or **Copy relative path**. You can also focus a file and press **Shift+F10**. The full path uses the checkout for that review. A deleted or historical file may no longer exist there.

In **Split**, drag either bottom scrollbar to move **Before** and **After** to the same column. Drag the bar on the right to scroll both panes vertically. Click a colored marker to jump to that change.

In the file tree, **Home** and **End** reach the first and last visible rows. **Page Up** and **Page Down** move by a screenful. Even for a large review, filtering and keyboard navigation cover the full list while the browser renders only the rows near the viewport and the keyboard focus.

**Changes** skips untracked files under `bin/` and `obj/` at any depth, even without a `.gitignore`. They stay out of live file and line counts. **All files** still lists them if Git allows them. Tracked and staged changes remain visible.

**All changes** combines saved files and the index. Saved changes compare against HEAD. If a file matches HEAD on disk but differs in the index, its row says **Staged** and its comparison ends at **Index**. If both versions changed, use **Staged** and **Unstaged** to inspect each step. The file counter shows the visible and total counts when a filter hides files.

On Windows, PeekCub listens for changes in the selected repository, visible live Story slices, the open diff and **All files**. Saves, new commits and linked worktrees can appear between periodic checks. When the same files are still in the diff, PeekCub can update just the edited files. Changes to the index, branch or file list trigger a full check. Press **R** to request a full check at any time. If notifications are unavailable, the viewer polls Git.

**Changes** and **All files** highlight SQL, JSON and TOML. SQL highlighting distinguishes keywords, types, quoted identifiers and comments. JSON keys and values keep their original spelling and order, including in JSONC and JSON Lines. TOML highlighting distinguishes table headers, dotted keys, dates and multiline strings. Use **Inline** or **Split** to compare the original text. PeekCub never runs SQL or connects to a database.

Comments are green in both themes. In C#, this includes `//`, `///` documentation and every line of a `/* … */` block. **Split** follows each side independently, so commenting out code on one side leaves the other side’s highlighting intact.

PeekCub reads UTF-8 and recognizes UTF-16 SQL, JSON and TOML files with a byte order mark or a clear byte pattern. Large files and patches open in pages. Enter a page number and press Enter to jump. Tracked UTF-16 files over the inline limit have a text preview with **Show hex** for the original bytes. **Paged** marks files compared by byte offset and excluded from line totals. Binary files and unsupported encodings show bytes before and after. Use **Next difference** to jump past unchanged pages. Press **?** to see shortcuts.

PeekCub keeps the path list separate from the inline text budget. A blocked file stays in the list with the reason. If PeekCub cannot verify the inventory or Git ignore rules, the review pauses. An incomplete slice cannot be marked reviewed. Git-ignored new files remain private. A submodule entry shows commit changes, removal, or uncommitted work. Review files inside the submodule separately.

## Browse the Git graph

From a list, select **Menu → Git graph**. Inside a repository, this opens its history directly. From Stories or Repositories, choose a repository if several are open. The graph includes branches without an open worktree.

Select a commit to see its changes against its first parent, or the empty tree for a root commit. A hollow point opens the working tree at that commit, including staged and unstaged edits. Use ↑ and ↓ while the graph has focus or Shift+↑ and Shift+↓ from the diff. Use the chevron to collapse or reopen the graph.

Drag the divider between the graph and diff up or down. The arrows beside the grip move it by one row per click. With the divider focused, press ↑ or ↓ to adjust it, Home or End for the limits, or Enter to reset. Double-clicking the grip also restores the default height. The chosen height lasts for the open window.

Choose a branch to follow its ancestry. Search matches commit messages, authors, hashes and ref labels. Search results omit connecting lines because intermediate commits may be hidden. Use **Load older commits** or **Search older commits** to continue. Refresh with **R** to pick up new commits.

To compare two snapshots, select the starting commit, click **Compare from**, then select the destination. Clear the starting hash with **×** to return to single commits. No checkout, Git write or Story is needed.

## Follow a story

**Review next** opens the first unreviewed slice in story order, even when the story is folded. It follows your search and skips slices already known to be empty, paused or blocked. You can still open those slices directly.

Choose **Add to story** beside a commit to pin that exact revision, including a commit from another branch. For a live slice, choose **Add to story** beside a worktree. You can also start from **Stories → New story**. Give the story a name, select a repository and choose a worktree for its first slice. You can add slices from other repositories to the same Story. A slice opens in the same full-file diff viewer as a worktree.

| Choose | When to use it | What you see |
| --- | --- | --- |
| **Live worktree** | Work is still in progress | Saved files compared with the commit shown when you started tracking. Later commits on that branch stay in the diff. |
| **Pin commit** | One change is ready for review | The selected local commit compared with its first parent. A first commit starts from the empty tree. |
| **Choose a different base** | One slice covers several commits | A comparison starting from the local revision you choose. A live base must be an ancestor of the current checkout. |

For a stack, pin each finished step in order and keep the unfinished step live. Use the arrows or **Shift+Left / Shift+Right** to step through one story. The selector jumps to any slice in any story. Use **Base to index** and **Unstaged** to inspect the two steps in a live slice. Return to **All changes** to mark the slice reviewed. **Slice reviewed** records progress across restarts and clears when the live comparison changes, including a restage or a change to binary content.

Click a commit hash in **Stories** or in an open slice to change the comparison. Choose a recent commit or **Other local revision…** to enter a hash, branch, tag or revision such as `HEAD~1`. For a live slice, change the starting commit. For a pinned slice, change either end or choose **First parent of ending commit** to review one commit. **Save** updates the same slice and clears its reviewed mark if the comparison changed.

You can open a slice while the other counts load. On Windows, PeekCub can reuse a worktree count when the live slice starts at the same HEAD and the checkout has stayed unchanged. While loading worktrees it can also prepare pinned counts for one listed repository in the newest story. These totals stay in memory. Press **R** in Stories to recount the visible slices.

Use the pencil beside a slice to rename, reorder or remove it. On the Story heading, choose **Edit** to rename the Story or **Delete** to remove it. You can also focus the Story title and press **Del**. Check the Story name and slice count, then confirm. This removes the Story and all its slices from PeekCub, including any hidden by search. Your files and commits stay in place.

Live slices pause if the branch or checkout changes unexpectedly. A pinned comparison can survive removal of a linked worktree while the original repository and commit objects remain available. PeekCub never creates Git refs to retain objects.

### Optional commands and `peekcub` skill

To watch a coding session, ask the agent to **use PeekCub** and give the task a name. Before its first edit, it registers the checkout and tells you which slice to open in **Stories**. Open it while it says **Watching**. The first save and later changes appear automatically under the same rules as [Changes](#review-changes). No staging or commit is needed.

The Stories tab counts live slices across projects, even with **Hide clean** on. A dot replaces the count on small screens. A registration stays in Stories until you remove it, even after the agent stops. The count includes paused slices.

To register a checkout yourself, run this from PeekCub's folder. The command checks the worktree and exits. An open viewer picks it up automatically. You can also open the viewer later.

```sh
python -I -S -B scripts/server.py story watch "Member checkout" --worktree ../store --label "Shipping rates" --json
```

Check the returned `worktree`, `branch` and slice `id`. A live slice has `tip: null`. It starts at the current HEAD and includes edits already on disk or staged in that checkout. Before the first commit, it starts at **Empty tree**. Repeat the same Story name, checkout and branch to resume from the original starting point, even after a commit.

Give parallel sessions separate worktrees and labels under one Story. Sessions using the same checkout see the same working files.

Use `story add` to assemble a review from finished commits and live work. These commands share the viewer's local Story list.

```sh
python -I -S -B scripts/server.py story add "Discounts" --worktree ../store --commit HEAD~1 --label "Apply discounts"
python -I -S -B scripts/server.py story add "Discounts" --worktree ../store --commit HEAD --label "Discount limits"
python -I -S -B scripts/server.py story add "Discounts" --worktree ../store --label "Tests in progress"
python -I -S -B scripts/server.py story list --json
```

Use `--base BASE_SHA --commit TIP_SHA` for a fixed range. Omit `--worktree` to use the current checkout. Repeating an add for the same target keeps its original position and starting point. Use `story move SLICE_ID 1`, `story rename SLICE_ID "New name"` or `story remove SLICE_ID` with the IDs from `story list`.

Use `story edit` to change a comparison in place. It keeps the slice ID, updates only the requested fields and clears the reviewed mark when the comparison changes. Use full commit hashes when editing a pin from another checkout. Pinned revisions resolve in the primary checkout. A live slice follows its original worktree.

| Task | Arguments after `story` |
| --- | --- |
| List local revisions for the slice | `commits SLICE_ID --json` |
| Change a live or pinned starting point | `edit SLICE_ID --base REV` |
| Compare two commits | `edit SLICE_ID --base START --commit END` |
| Show one pinned commit against its parent | `edit SLICE_ID --first-parent --commit END` |
| Rename and reorder a slice together | `edit SLICE_ID --label "Payment tests" --position 2` |
| Rename the whole Story | `rename-story STORY_ID "Checkout"` |
| Remove the whole Story and its tracking entries | `delete-story STORY_ID --confirm` |

`story show SLICE_ID --json` checks the current comparison and lists changed paths and totals. Add `--file "relative/path"` to include changed lines for one path. Use `--scope staged` and `--scope unstaged` to inspect a partially staged file. Open paged or binary files in the viewer. A blocked file leaves the review incomplete.

To record a completed review, use `story review SLICE_ID --version VERSION` with the version from the whole comparison you reviewed. PeekCub rechecks the contents and rejects a stale mark. Use `story review SLICE_ID --clear` to reopen it. The data and edit commands accept `--json`. A failed operation returns a nonzero exit code.

### Use PeekCub from Claude Code or Codex

For the Windows app, substitute `PeekCub.pyzw` for `scripts/server.py`. Run the appropriate command from the app’s permanent folder. Choose `--shell bash` for Git Bash or `--shell powershell` for PowerShell.

```powershell
python -I -S -B PeekCub.pyzw story skill --shell bash --output "$HOME/.claude/skills/peekcub/SKILL.md"
python -I -S -B PeekCub.pyzw story skill --shell powershell --output "$HOME/.codex/skills/peekcub/SKILL.md"
```

This exports the optional [PeekCub skill](peekcub/SKILL.md) with the absolute app path. If the file already has different content, the command leaves it intact. Omit `--output` to print the instructions for comparison. Regenerate them after moving the app. [Claude Code personal skills](https://code.claude.com/docs/en/skills) are local to the machine. The viewer runs independently and makes no model calls.

Stories are local to your user account and span sessions and repositories, including checkouts added from the CLI. PeekCub saves names, paths, Git identifiers, order and review fingerprints in `%LOCALAPPDATA%\PeekCub\stories.sqlite3` on Windows or `$XDG_CONFIG_HOME/PeekCub/stories.sqlite3` on other systems (default `~/.config`). File contents and patches stay out of the database.

## Update PeekCub

Open **Updates** in the toolbar or **Menu → PeekCub updates**, then choose **Check now**. The toolbar shows **Update available** when there’s a newer version. **Update and restart** installs the displayed revision and reopens the viewer. If a newer commit appears in the meantime, choose **Check now** to review it first.

Official builds check PeekCub’s `main` branch on GitHub in the background when the viewer starts and every 10 minutes. Checks request commit history in a separate temporary Git directory. You can turn off automatic checks in the dialog and still check manually. A check never installs code.

- A portable update downloads a snapshot of the offered revision and rechecks its history before building the replacement archive. Keep the app in a writable location.
- When you run from source, only PeekCub’s own clean, primary `main` checkout can advance. Local edits, another branch or a Git operation in progress stop the update. Linked development worktrees stay untouched.
- The app keeps settings and Stories. Sessions started with a fixed port or `--no-browser` offer **Update** and need a manual restart.

If a portable app shows **Unknown version**, **Check now** compares it locally with recent official builds. An exact match lets PeekCub check for a newer revision. A modified or unidentified copy stays untouched. If an older app has no Updates option at all, close it and replace `PeekCub.pyzw` once with the current Windows build. Your Stories and settings live separately.

For a fully offline session, add `--no-update-check` when launching. The Updates dialog explains how to re-enable checks. The viewer keeps working if GitHub is blocked.

## Build the portable Windows app

```sh
python -I -S -B scripts/build_app.py --windows dist
```

Build from the official Git checkout to include its revision and enable automatic checks. If Git metadata is missing, the builder reports that the app needs a manual version check.

The ZIP contains only `PeekCub.pyzw`. To build a standalone console archive instead, run `python -I -S -B scripts/build_app.py PeekCub.pyz`.

See the [portable guide](portable/Readme.txt) for discovery locations, shortcuts, preferences, and how PeekCub handles large changes.
