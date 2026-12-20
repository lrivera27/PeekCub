# Changed-file benchmark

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

## Reference run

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
