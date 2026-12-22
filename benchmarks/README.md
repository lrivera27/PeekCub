# PeekCub performance benchmarks

## Opening a repository and searching commits

Use `history.py` with Playwright and an installed Chromium browser. Both builds must include the Commits view. Omit `--before` for a single build.

~~~powershell
$browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
python -B benchmarks/history.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --commits 2000 --runs 7
~~~

Each pair uses the same temporary repository, a fresh app process and a new browser page at 1440 × 1000. The order alternates between pairs. Every commit changes one to four files. One file changes in every fourth commit. The test waits for the repository card to finish checking its worktree before starting the timer.

| Measurement | Time until the first browser frame showing |
| --- | --- |
| `titles_ms` | The expected recent commit titles after selecting the repository |
| `open_ms` | The same rows with correct file counts, additions and deletions |
| `search_ms` | Correct titles and totals after entering the filename, including the typing delay |
| `clear_ms` | Correct unfiltered titles and totals after clearing the search |

Each check requires at least five fully visible rows and verifies every fully visible row. The report includes individual samples, minimum, median and maximum times, plus history and count requests for the round trip. Discovery, process startup and opening a diff are outside these timings.

## Opening Stories

Use `story_load.py` from the updated checkout with Playwright, Git and an installed Chromium browser. Both inputs accept a checkout folder or a portable Python archive. The benchmark creates one temporary repository, separate worktrees for live slices and a private Stories database. It alternates the two builds with the same inputs, a fresh server process, a fresh browser page, updates disabled and reduced motion.

~~~powershell
$browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
python -B benchmarks/story_load.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --live 8 --pins 0 --runs 7 --diffs --revisit
python -B benchmarks/story_load.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --landing repository --fresh-checkouts --live 8 --pins 0 --runs 7 --diffs --revisit
python -B benchmarks/story_load.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --live 4 --pins 4 --runs 7 --diffs --revisit
python -B benchmarks/story_load.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --live 8 --pins 0 --runs 5 --landing early --diffs
python -B benchmarks/story_load.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --live 8 --pins 0 --runs 5 --files 2000 --changed 100 --revisit
python -B benchmarks/story_load.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --live 1 --pins 0 --runs 5 --files 10000 --changed 10000 --diffs --revisit
~~~

The default runs two entry paths. In `all`, wait for All worktrees counts, then measure from clicking Stories. In `stories`, measure from page navigation directly into Stories. Use `--landing all` or `--landing stories` to run one path. Use `--landing repository` to open a single project with no saved tab and click Stories after every worktree has been counted, including rows folded under **Show all**. The `--landing early` option clicks as soon as navigation appears and rejects a run if the worktree list is already counted. All timings exclude server and browser process launches. The summary gives minimum, median and maximum milliseconds, followed by individual samples.

* `list_ms` measures time until each slice has a visible open button. `first_ms` and `all_ms` end on the first animation frame with one or all expected slice counts visible. Each row must have the right slice ID, file count, added lines and removed lines. The run fails on incorrect data, page errors or failed HTTP responses.
* `worktrees_ms` measures the preceding worktree list. `preview_requests` counts Stories requests begun before the click. `requests` counts those begun during loading. The updated app can prepare one repository's pins from the first 12 entries in the newest story while loading the list. It uses only a listed repository with working Windows notifications.
* `--diffs` checks the selected slice, total path count and actual edited text on first open and the next slice. `--revisit` times returning to an already displayed list through All worktrees or the single repository.

Use `--fresh-checkouts` to create independent copies of the same workload for each trial and build. This tests first access to new directories on Windows, where a directory read can trigger a write notification. Checkout creation stays outside the timer. Before starting the watch, PeekCub opens directory metadata for Git branch heads and up to 32 folders across the first two levels of the checkout. Once the watch starts, a new notification still invalidates the count.

The viewer can check four live slices and one batch of pinned commits at a time. Within a single checkout, at least 1,024 files newer than the index can trigger grouped line counts alongside Git's complete path inventory. Timestamps only guide scheduling. Opening a counted diff can also group its patches. The current raw Git records, including modes and blob IDs, must match an independent unfiltered read in order, and each hunk must agree with the counts.

Only one large checkout can use these extra processes at a time. Four groups handle ordinary large reviews. At 8,192 paths on machines with at least 16 logical processors, eight groups can share the same total byte and line limits. Long arguments, failed reads, oversized groups and mismatched inventories fall back to the full Git query.

### Stories reference run

On Windows, alternating pairs compared the commit-picker build with the updated portable app in Chrome at 1440 × 1000. The Edge row used the same viewport. The default repository contained 100 tracked files and up to ten changed paths per slice. The 2,000-file case used up to 100 changed paths in each worktree. The 10,000-file case changed every file. Values show the median and full range in milliseconds from clicking Stories or navigating directly to the page until every visible count was present.

| Entry path and workload | Pairs | Previous | Updated | Speedup |
| --- | ---: | ---: | ---: | ---: |
| All worktrees → Stories, 8 live | 7 | 2,903.9 (2,792.3–3,006.6) | 31.5 (25.3–35.8) | 92.2× |
| All worktrees → Stories, 4 live and 4 pinned | 7 | 1,939.0 (1,866.5–1,979.7) | 26.4 (20.8–33.0) | 73.4× |
| All worktrees → Stories, 1 live and 7 pinned | 7 | 1,125.9 (1,065.1–1,149.9) | 25.4 (20.4–27.2) | 44.3× |
| All worktrees → Stories, 8 pinned | 7 | 847.0 (829.2–889.4) | 26.5 (21.5–32.4) | 32.0× |
| All worktrees → Stories, 1 live | 5 | 386.5 (368.1–443.1) | 20.6 (17.4–23.3) | 18.8× |
| All worktrees → Stories, 8 live in Edge | 5 | 2,915.3 (2,822.6–3,000.3) | 21.4 (20.7–31.6) | 136.2× |
| All worktrees → Stories, 8 live with 2,000 files each | 5 | 4,317.0 (4,202.6–4,490.9) | 26.2 (25.6–31.9) | 164.8× |
| All worktrees → Stories, 1 live with 10,000 edits | 5 | 4,061.9 (3,630.8–4,451.6) | 24.3 (17.5–29.3) | 167.2× |
| While worktrees load, 8 live | 5 | 3,254.6 (3,151.3–3,275.9) | 650.7 (627.6–652.4) | 5.0× |
| While worktrees load, 4 live and 4 pinned | 5 | 2,132.4 (2,087.3–2,223.3) | 572.5 (364.6–596.3) | 3.7× |
| Direct startup, 8 live | 7 | 3,158.9 (3,074.0–3,277.2) | 748.2 (723.2–763.5) | 4.2× |
| Direct startup, 4 live and 4 pinned | 7 | 2,174.3 (2,117.4–2,260.9) | 474.1 (459.5–480.7) | 4.6× |
| Direct startup, 8 pinned | 7 | 1,050.8 (1,025.5–1,102.8) | 214.6 (202.9–234.8) | 4.9× |
| Direct startup, 1 live with 10,000 edits | 5 | 4,637.2 (4,547.2–4,700.4) | 2,202.4 (2,002.9–2,331.1) | 2.1× |

In a separate profile the previous eight-live path launched Git 56 times after the worktrees had already been counted. The updated list can return the same verified counts with its metadata. The preceding worktree medians were 1,571.4 and 1,532.4 ms. For four live and four pinned slices they were 885.0 and 898.8 ms.

With eight live slices, the clickable list itself appeared in 25.6 and 31.4 ms after the worktrees were ready. On direct startup it appeared in 253.4 and 79.4 ms. A new checkout, a different starting commit, pending changes, expired notifications or a reviewed live slice can require additional checks. Direct startup still needs Git to inspect files. The browser frame interval matters when comparing times near 20 ms.

## Story edits, live saves and frame timing

Run `interactions.py` on Windows with Git, Playwright and a local Chromium browser. Both inputs accept a checkout or a portable archive with editable Story commit points. Each pair uses a clean copy of the same disposable Story database. The order alternates, and motion stays enabled.

~~~powershell
$browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
python -B benchmarks/interactions.py --browser $browser --before ../before/PeekCub.pyzw --source ../after/PeekCub.pyzw --runs 7 > interactions.json
~~~

The default creates 2,001 real commits and 100 Stories of 20 consecutive comparisons. The first trial in each browser process can include extra rendering setup. Compare medians across pairs and inspect the ranges and individual samples in the JSON. Server startup and fixture creation are outside the timers.

| Measurement | What is timed |
| --- | --- |
| `stories_ms`, `back_ms` | Selecting Stories or returning from the diff through the first animation frame with the correct first eight visible file and line counts |
| `picker_ms`, `base_picker_ms` | Opening the ending or starting commit control until the dialog includes repository history |
| `rename_ms`, `repin_ms` | Saving a title or moving the starting commit back one revision until the updated text and correct counts are visible |
| `open_ms`, `next_ms` | Opening the repinned slice or stepping to the next one through the first frame with the expected file content |
| `*_max_frame_ms` | Longest gap between browser callbacks during the action and its entrance animation |
| `rename_bytes`, `repin_bytes` | Response body sizes for the two edits |

The remaining checks use fresh viewer pages with no session to isolate browser work from Git, network and polling. They use the same viewer code as the interactive checks.

* `render_ms` measures initial Story rendering. `render_edit_ms` and `clear_ms` are the median of five title updates from full public snapshots and five clears of an empty-result search. Timers include synchronous layout. Offscreen content can render later.
* `scroll_p95_frame_ms` and `resize_p95_frame_ms` measure the 95th percentile interval over 64 frames of scrolling and 64 divider width changes in a wrapped split diff with 60,000 tab-indented lines. Both readers must stay aligned. `match_p95_frame_ms` measures 24 next-match steps. `match_ms` measures the median browser work per step including layout.
* `other_file_ms` and `selected_file_ms` measure the mean time to apply 30 individual file updates in a review with 20,000 changed files. The viewer must preserve focus, update the totals, clear the right viewed mark and show the new text in both files.

Use `--slices`, `--per-story`, `--lines` and `--files` to vary the workloads. Try `--per-story 2000` to put every comparison in one Story. Browser work, network response size and frame intervals are separate measurements. Frame intervals depend on the display or headless browser scheduler and do not measure physical display output.

### Interaction reference run

The Windows tests compared the portable app at `2631b28` (before) and `56ecbff` (after). Both builds include the first round of worktree count improvements. Chrome 159 ran seven alternating pairs and Edge 159 ran five, using Python 3.14.5 and Git 2.41.0 for Windows. Each timing is a median in milliseconds. Lower values mean less waiting.

| Action with 2,000 slices across 100 Stories | Chrome before | Chrome after | Edge before | Edge after |
| --- | ---: | ---: | ---: | ---: |
| Open Stories through the first eight verified counts | 358.1 | 61.5 | 344.0 | 58.2 |
| Load the ending commit picker | 268.2 | 64.8 | 274.3 | 64.5 |
| Save a slice title | 552.6 | 10.1 | 588.1 | 13.0 |
| Load the starting commit picker | 227.5 | 56.2 | 243.3 | 63.4 |
| Save a new starting commit and show corrected counts | 898.4 | 88.2 | 899.0 | 86.8 |
| Open that comparison | 194.0 | 108.2 | 198.5 | 99.1 |
| Step to the next slice | 122.6 | 78.5 | 126.3 | 82.6 |
| Return to Stories | 227.2 | 8.3 | 236.0 | 9.7 |

In three further Chrome pairs with all 2,000 slices in one Story, the time to the first eight counts fell from 343.0 to 66.3 ms. Saving a title fell from 502.7 to 24.3 ms. The viewer keeps unrelated rows and keyboard focus in place. When the browser’s list is current, the server can reply with only the changed slice. In the 100-Story run the response shrank from 539,406 to 331 bytes. Concurrent edits from another window or the CLI can require a complete index.

| Frame interval in milliseconds | Chrome before | Chrome after | Edge before | Edge after |
| --- | ---: | ---: | ---: | ---: |
| Largest gap during Story opening | 315.8 | 29.3 | 314.3 | 27.5 |
| Largest gap during the ending commit picker | 259.5 | 15.0 | 266.6 | 15.9 |
| Wrapped split diff scroll, p95 | 19.8 | 8.4 | 19.9 | 8.7 |
| Wrapped split diff resize, p95 | 53.3 | 15.5 | 52.2 | 15.4 |

The largest speedups came from avoiding repeated browser work. In Chrome, applying a title change from a full snapshot fell from 328.0 to 1.0 ms. Clearing a search with no matches fell from 235.7 to 0.5 ms. These measurements omit Git, network waits and deferred paint. Sub-millisecond ratios are sensitive to timer precision. Frame intervals improved by smaller factors.

### Live counts across both rounds

The `story_load.py` runs used five Chrome pairs per comparison with `--diffs --revisit`. The original build is `7164744`, when the commit picker first shipped. The previous `main` build is `2631b28`. Each column comes from a separate set of alternating pairs against `56ecbff`. Values are median milliseconds and exclude server startup.

| Time through all visible counts | Original → updated | Previous main → updated |
| --- | ---: | ---: |
| After worktree counts, 8 live | 2,912.2 → 23.5 | 31.7 → 26.6 |
| Direct startup, 8 live | 3,165.8 → 527.8 | 757.9 → 515.1 |
| After worktree counts, 4 live and 4 pinned | 1,878.6 → 24.1 | 24.6 → 24.1 |
| Direct startup, 4 live and 4 pinned | 2,112.4 → 369.1 | 471.2 → 357.6 |

The 124× improvement for eight live slices measures from the click on Stories after worktrees have been counted. The preceding worktree load fell from 1,267.9 to 727.5 ms in that comparison. Direct startup through all eight counts improved by 6×.

Compared with the previous `main` build, two short waits increased in the test with eight live slices. On direct startup the slice buttons appeared in 81.3 ms, up from 72.3 ms. Returning to the same list through All worktrees took 7.7 ms, up from 6.7 ms. Opening the first diff after starting directly in Stories fell from 348.0 to 149.6 ms.

With four fresh worktrees, 200 tracked files and up to ten edits per checkout, the time from All worktrees to the last correct count fell from 200.0 to 22.1 ms compared with `2631b28`. Use `--landing all --live 4 --pins 0 --files 200 --changed 10 --fresh-checkouts` for this case.

A separate three-pair run changed all 10,000 tracked files in one worktree. The preceding worktree load fell from 2,545.8 to 1,563.3 ms, and opening the live comparison fell from 4,451.1 to 1,916.0 ms. Use `--landing all --live 1 --files 10000 --changed 10000` to repeat this workload.

On a cold scan, PeekCub can start the Git tree and index listings together. After path checks, it can also overlap the untracked inventory, staged metadata and small line counts. PeekCub limits the total metadata read across the group. The Windows run used Git's own reported executable directory after verifying a matching installed binary. Other installations can use the configured launcher and may have different startup costs.

## Live saves and discovery

Run `live.py` from the updated checkout and change `--source` to compare two versions of PeekCub. The script creates temporary repositories, commits one distinct line per file and edits the requested number of files. It starts a private loopback server for those repositories only. Fixture setup, Git commits and cleanup are outside the timings.

~~~powershell
$browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
foreach ($source in '../PeekCub-before', '.') {
    python -I -S -B benchmarks/live.py --source $source --files 100 --changed 1 --repositories 12
    python -B benchmarks/live.py --source $source --files 100 --changed 1 --browser $browser
    python -B benchmarks/live.py --source $source --files 10000 --changed 1 --browser $browser
    python -B benchmarks/live.py --source $source --files 10000 --browser $browser
    python -B benchmarks/live.py --source $source --files 20000 --browser $browser
}
~~~

Omit `--browser` for an HTTP-only run with the standard library and Git. Browser measurements require Playwright and a local Chromium browser. Use the same Python, Git, browser, machine and workload for both checkouts. Increase `--runs` for more samples.

| Field | What the time includes |
| --- | --- |
| discover_ms | First repository and worktree list |
| filtered_list_ms | Repeat list requests after only the first repository has requested counts |
| summary_ms | First count of files and lines in one worktree |
| open_ms | First complete diff after the count, including Git, loopback transfer and JSON decoding |
| save_ms | One request after editing an already modified file, through JSON decoding |
| visible_ms | A separate series from the file write to the first browser frame where the new line is readable |

Discovery, summary and opening are single observations. Save timings are medians after one warm-up write. The script checks the updated text and reuse of the original base after every save. It finishes the HTTP trials with a forced full scan and checks that the whole review fingerprint and totals agree. Browser trials vary the time between saves to include the viewer's refresh delay.

Windows [directory notifications](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-readdirectorychangesw) let PeekCub group writes to known paths. A matching review version, checkout, branch, commit and index are required. Ambiguous notifications, inventory changes and manual refreshes use a full scan. If the browser already has a complete live comparison, one background worker checks it periodically. Its fingerprint must match a version seen during the check. A mismatch or failed check triggers a fresh foreground scan.

The results depend on the number of changes already in the review, Git's object storage, the filesystem and how an editor saves files. To see how verification affects sustained editing, run the 20,000-file command with `--runs 115` and inspect the slowest visible samples.

### Live reference run

Measurements on the same Windows machine with Python 3.14.5, Git 2.41.0.windows.3 and Chrome 159.0.8154.108. Each cell shows milliseconds from `5425b50` to the updated version. Each save changes one line in a file already open in the review. The last column includes the wait for PeekCub to notice the save.

| Tracked files | Already modified | First count | Open after count | Median HTTP update | Median visible update |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1 | 220 → 194 | 173 → 154 | 124 → 46 | 319 → 41 |
| 10,000 | 1 | 367 → 340 | 379 → 310 | 349 → 38 | 328 → 44 |
| 10,000 | 10,000 | 1,596 → 1,578 | 2,902 → 1,827 | 2,798 → 38 | 2,943 → 48 |
| 20,000 | 20,000 | 3,028 → 3,009 | 5,716 → 3,559 | 5,602 → 40 | 5,495 → 45 |

At 20,000 modified files, the median visible update fell from 5,494.73 to 44.51 ms (123×). The HTTP response shrank from 3,318,355 to 641 bytes. In a separate run of 115 saves crossing three background checks, the median visible update was 51 ms, the 95th percentile was 60 ms and the slowest update was 253 ms. Initial counts still require checking the whole worktree.

With 12 repositories of 100 files each, one modified file per repository and counts requested for one visible row, the median list request fell from 373.88 to 0.89 ms. First discovery took 1,140 ms before and 424 ms after the change.

## Changed-file sidebar

This development check measures the time spent in the browser after a diff arrives. It uses synthetic TypeScript files, one line per file, grouped into folders of 100. Playwright serves the local viewer bundle from the selected checkout. The benchmark runs without a live session or Git scan.

Use Python with Playwright and an installed Chromium browser. These tools stay outside the portable app. From a checkout containing the benchmark, run the same command against two source folders. For example, on Windows with Edge installed in its usual location, run the following in PowerShell.

~~~powershell
$browser = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
python -B benchmarks/sidebar.py --browser $browser --source ../PeekCub-before
python -B benchmarks/sidebar.py --browser $browser --source .
~~~

By default the benchmark runs one warm-up and seven timed trials at 1280 × 800 with reduced motion. Change the workload with `--files 10000` and `--runs 7`. Use the same browser and file count for both checkouts. Compare medians, and check the individual samples for outliers.

| Measurement | Work performed |
| --- | --- |
| open | Load the comparison, order the inventory and lay out the first file |
| viewed | Mark the first file viewed and update progress |
| next | Navigate to the next file |
| narrow | Filter to the final file by name |
| clear | Restore the full list |
| refresh | Apply a live update that changes one file and reuses the rest |
| mounted_rows | Number of file and folder controls present after opening |

Timings include synchronous JavaScript, style calculation and layout. A forced layout after each action keeps deferred layout costs in the measurement. The benchmark excludes Git, transport, JSON decoding and final screen paint. The browser tests separately check that the last file, review state, keyboard focus and scroll position remain reachable.

### Sidebar reference run

Median milliseconds before and after the sidebar change, starting at `606473f`. Both checkouts ran on the same Windows machine in Chrome 159.0.8154.108 with the default warm-up, trial count and viewport.

| Action | 100 files | 1,000 files | 10,000 files |
| --- | ---: | ---: | ---: |
| Open review | 20.2 → 5.8 | 181.6 → 6.3 | 1,685.9 → 16.3 |
| Mark viewed | 0.4 → 0.3 | 1.4 → 0.3 | 14.9 → 0.3 |
| Next file | 1.1 → 1.2 | 2.5 → 1.2 | 17.0 → 1.2 |
| Filter to one file | 1.5 → 1.0 | 6.2 → 1.0 | 45.0 → 1.6 |
| Clear filter | 17.8 → 3.9 | 162.8 → 3.5 | 1,890.5 → 4.5 |
| Apply one changed file | 18.4 → 3.9 | 168.0 → 3.7 | 1,846.3 → 4.8 |

At 10,000 files the browser mounted 24 controls instead of 10,101. The largest gains come from avoiding offscreen layout. Small differences near a millisecond can vary from run to run.
