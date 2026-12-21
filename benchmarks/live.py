"""Measure a complete live save over loopback in a disposable Git checkout."""
import argparse
import http.client
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import threading
from time import perf_counter


def fixture(root, files, changed):
    from local_git import git_environment

    env = git_environment()
    for role in ("AUTHOR", "COMMITTER"):
        for field, default in (("NAME", "Benchmark"), ("EMAIL", "benchmark@example.invalid")):
            key = "GIT_" + role + "_" + field
            env[key] = os.environ.get(key, default)

    def git(*args):
        subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, *args],
                       cwd=root, env=env, check=True)

    git("init", "-q", "--template=")
    git("config", "core.autocrlf", "false")
    paths = [root / f"src/group{i//100}/file{i}.ts" for i in range(files)]
    for i, path in enumerate(paths):
        if i % 100 == 0:
            path.parent.mkdir(parents=True)
        path.write_bytes(f"export const value{i} = 0;\n".encode())
    git("add", "-A")
    git("commit", "-qm", "Synthetic base " + root.name)
    for i, path in enumerate(paths[:changed]):
        path.write_bytes(f"export const value{i} = 1;\n".encode())
    return paths[0]


def fetch(server, route, version="", force=False):
    headers = {"Authorization": "Bearer " + server.token,
               "X-PeekCub-Delta": "1" if route == "worktrees" else "2"}
    if version:
        headers["X-PeekCub-Version"] = version
    if force:
        headers["X-PeekCub-Refresh"] = "1"
    start = perf_counter()
    conn = http.client.HTTPConnection(*server.server_address, timeout=60)
    try:
        conn.request("GET", "/api/" + route, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        data = json.loads(raw)
    finally:
        conn.close()
    elapsed = round(1000 * (perf_counter() - start), 2)
    if response.status != 200 or isinstance(data, dict) and data.get("state") == "unavailable":
        raise RuntimeError(f"Unexpected server response for {route}")
    return data, elapsed, len(raw)


def measure(server, path, args):
    trees, discovery, _ = fetch(server, "worktrees")
    if len(trees) != args.repositories:
        raise RuntimeError("Incomplete repository discovery")
    tree = trees[0]
    route = "worktrees/" + tree["id"]
    summary, counts, _ = fetch(server, route)
    # A filtered list only requests counts for its visible row.
    polls = []
    if len(trees) > 1:
        for _ in range(args.runs):
            rows, elapsed, _ = fetch(server, "worktrees")
            if [r["id"] for r in rows] != [r["id"] for r in trees]:
                raise RuntimeError("List order or checkout identity changed")
            polls.append(elapsed)
    route += "/view"
    current, opening, _ = fetch(server, route)
    if summary["count"] != args.changed or len(current["model"]["diff"]) != args.changed:
        raise RuntimeError("Incomplete initial inventory")
    samples = []
    for i in range(args.runs + 1):
        line = f"export const value0 = {i+2};"
        path.write_bytes((line + "\n").encode())
        current, elapsed, size = fetch(server, route, current["version"])
        items = current["model"]["diff"]
        edit, = [f for f in items if not f.get("reuse")]
        if (current["count"] != args.changed or edit["path"] != "src/group0/file0.ts"
                or edit["edits"] != [[1, 1, 1, [line]]] or not edit.get("reuseBase")):
            raise RuntimeError("Stale contents or incorrect file reuse")
        if i:  # One warm-up save
            samples.append(dict(ms=elapsed, bytes=size, entries=len(items)))
    # A fresh comparison must have the same full fingerprint, not just the same totals.
    fresh, _, _ = fetch(server, route, current["version"], force=True)
    if fresh != {k: v for k, v in current.items() if k != "model"}:
        raise RuntimeError("Result differs from a full scan")
    results = dict(discover_ms=discovery, summary_ms=counts, open_ms=opening,
                   save_ms=median(s["ms"] for s in samples), save_bytes=median(s["bytes"] for s in samples),
                   samples=samples)
    if polls:
        results.update(filtered_list_ms=median(polls), list_samples=polls)
    return results


def browser_saves(server, path, args):
    """Include the refresh delay and the first frame that contains the saved line."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.browser)
        page = browser.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
        page.set_default_timeout(60000)
        page.goto(server.origin + "/#" + server.token)
        if args.repositories > 1:
            page.locator(".repoCard").first.click()
        page.locator(".watchOpen:visible").first.click()
        visible = "line => document.querySelector('#diffPanes').innerText.includes(line)"
        page.wait_for_function(visible, arg="export const value0 =")
        samples = []
        for i in range(args.runs + 1):
            # Vary the typing interval to avoid synchronizing with the polling timer.
            page.wait_for_timeout(120 + i*121 % 400)
            line = f"export const value0 = {args.runs+10+i};"
            start = perf_counter()
            path.write_bytes((line + "\n").encode())
            page.wait_for_function(visible, arg=line)
            if i:
                samples.append(round(1000 * (perf_counter() - start), 2))
        results = dict(browser=browser.version, visible_ms=median(samples), visible_samples=samples)
        browser.close()
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--files", type=int, default=10000)
    parser.add_argument("--changed", type=int, help="Modified files per repository (default: all)")
    parser.add_argument("--repositories", type=int, default=1)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--browser", help="Optional Chromium executable for measuring visible updates")
    args = parser.parse_args()
    if args.changed is None:
        args.changed = args.files
    if not 1 <= args.changed <= args.files or min(args.runs, args.repositories) < 1:
        parser.error("Use 1 <= changed <= files and at least one run and repository.")
    sys.path.insert(0, str(args.source.resolve() / "scripts"))
    from dashboard import Dashboard

    with tempfile.TemporaryDirectory() as folder:
        roots = [Path(folder) / f"sample{i:04}" for i in range(args.repositories)]
        for root in roots:
            root.mkdir()
        paths = [fixture(root, args.files, args.changed) for root in roots]
        with Dashboard(roots=roots) as server:
            thread = threading.Thread(target=server.run)
            thread.start()
            try:
                results = measure(server, paths[0], args)
                if args.browser:
                    results.update(browser_saves(server, paths[0], args))
            finally:
                server.stopping.set()
                thread.join()
    print(json.dumps(dict(repositories=args.repositories, files=args.files, changed=args.changed, **results), indent=2))


if __name__ == "__main__":
    main()
