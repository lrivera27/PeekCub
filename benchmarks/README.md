# PeekCub performance benchmarks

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
