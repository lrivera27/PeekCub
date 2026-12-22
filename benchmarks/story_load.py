"""Time a real click through the first frame with complete Story counts in a temporary checkout."""
import argparse
from contextlib import contextmanager, nullcontext
import http.client
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


def git(root, *args):
    from local_git import git_environment
    env = git_environment()
    for role in ("AUTHOR", "COMMITTER"):
        env["GIT_" + role + "_NAME"] = "Local benchmark"
        env["GIT_" + role + "_EMAIL"] = "benchmark@example.invalid"
    return subprocess.check_output(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.autocrlf=false",
                                    *args], cwd=root, env=env).decode().strip()


def make_story(folder, args):
    from live_git import Checkout
    from stories import StoryStore

    root = folder / "project"
    root.mkdir()
    git(root, "init", "-q", "--template=")
    git(root, "config", "core.autocrlf", "false")
    paths = [Path(f"src/group{i//100}/item{i:05d}.ts") for i in range(args.files)]
    for i, path in enumerate(paths):
        if i % 100 == 0:
            (root/path).parent.mkdir(parents=True)
        (root/path).write_bytes(f"export const item{i} = 0;\n".encode())
    git(root, "add", "-A")
    git(root, "commit", "-qm", "Start")
    store = StoryStore(folder / "seed.sqlite3")
    expected = []
    try:
        for number in range(args.pins):
            # Vary both the file and line totals so swapped responses are detected.
            count = 1 + number % args.changed
            for i in range(count):
                with (root/paths[i]).open("ab") as stream:
                    stream.write(f"// Checkpoint {number}\n".encode() * (number + 1))
            git(root, "commit", "-qam", f"Checkpoint {number}")
            key = store.add(Checkout.locate(root), title="Checkout", commit="HEAD")["id"]
            expected.append([key, count, count * (number + 1), 0])
        # Keep a real worktree change on screen in the pinned-only scenario too.
        if not args.live:
            (root/"notes.txt").write_bytes(b"untracked draft\n")
        for number in range(args.live):
            tree = root if not number else folder / f"worktree-{number}"
            if number:
                git(root, "worktree", "add", "-qb", f"draft-{number}", str(tree), "HEAD")
            count = args.changed - number % args.changed
            for i in range(count):
                with (tree/paths[i]).open("ab") as stream:
                    stream.write(f"// Draft {number}\n".encode() * (number + 1))
            key = store.add(Checkout.locate(tree), title="Checkout", name=f"Draft {number}")["id"]
            expected.append([key, count, count * (number + 1), 0])
    finally:
        store.close()
    return root, expected


@contextmanager
def server(source, folder, root, landing):
    app = folder / "state" / "PeekCub"
    app.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(folder / "seed.sqlite3", app / "stories.sqlite3")
    # With one repository and no saved tab, the dashboard opens the project.
    preferences = {} if landing == "repository" else dict(landing=landing)
    (app / "preferences.json").write_text(json.dumps(preferences), encoding="utf-8")
    env = dict(os.environ, LOCALAPPDATA=str(app.parent), HOME=str(app.parent), XDG_CONFIG_HOME=str(app.parent))
    entry = source / "scripts" / "server.py" if source.is_dir() else source
    with subprocess.Popen([sys.executable, "-I", "-S", "-B", str(entry), "--no-browser", "--no-update-check",
                           str(root)], env=env, stdout=subprocess.PIPE, encoding="utf8", cwd=folder) as process:
        try:
            if "Private local session" not in process.stdout.readline():
                raise RuntimeError("Session not started")
            url = process.stdout.readline().strip()
            yield url
            parts = urlsplit(url)
            client = http.client.HTTPConnection(parts.netloc, timeout=10)
            try:
                headers = {"Authorization": "Bearer " + parts.fragment, "Origin": "http://" + parts.netloc}
                client.request("POST", "/api/stop", headers=headers)
                response = client.getresponse()
                if response.status != 200 or not json.loads(response.read()):
                    raise RuntimeError("Server did not stop")
            finally:
                client.close()
            if process.wait(timeout=30):
                raise RuntimeError("Session failed")
        finally:
            if process.poll() is None:
                process.terminate()


# Measure from the captured click (or navigation start) to an animation frame
# with real, visible counts. Playwright's actionability waits are outside it.
PROBE = r"""
({expected, worktrees, landing})=>{
  const results={};
  window.loadTimes=results;
  let start=landing==='stories'?0:null;
  const inView=n=>{const r=n.getBoundingClientRect();return r.width>0&&r.height>0&&r.bottom<=innerHeight&&r.top>=0};
  document.addEventListener('click',e=>{
    if(e.target.closest('#browseStories')&&start===null){
      if(landing==='early')results.worktrees_ready_at_click=document.querySelectorAll('.watchRow[data-state=changed]').length;
      performance.mark('story-open');
      start=performance.now();
    }
  },true);
  function frame(){
    if(start===null){
      const changed=document.querySelectorAll('.watchRow[data-state=changed]');
      if(changed.length===worktrees&&[...changed].every(n=>n.querySelector('.numstat').textContent)){
        results.worktrees_ms??=performance.now();
      }
    }else{
      const rows=document.querySelectorAll('.sliceLine');
      if(results.list_ms==null&&rows.length===expected.length&&[...rows].every((node,i)=>{
        const open=node.querySelector('.sliceOpen');
        return node.dataset.key===expected[i][0]&&open?.textContent&&inView(open);
      }))results.list_ms=performance.now()-start;
      let ready=0;
      for(const [i,node] of rows.entries()){
        const [key,count,plus,minus]=expected[i];
        const stats=node.querySelector('.sliceStats');
        if(!stats||!stats.dataset.state||!inView(stats))continue;
        if(node.dataset.key!==key||stats.dataset.state!=='changed'||
            stats.querySelector('.sliceCount')?.textContent!==count+(count===1?' file':' files')||
            stats.querySelector('.added')?.textContent!=='+'+plus||
            stats.querySelector('.removed')?.textContent!=='−'+minus){
          results.error='Incorrect slice '+i;
          return;
        }
        ready++;
      }
      if(ready)results.first_ms??=performance.now()-start;
      if(ready===expected.length&&rows.length===ready){
        if(results.list_ms==null){results.error='Expected all slice controls to be visible';return}
        results.all_ms=performance.now()-start;
        results.rows=ready;
        return;
      }
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}
"""


def run_browser(browser, url, expected, args, landing):
    page = browser.new_page(viewport=dict(width=1440, height=max(1000, 330+len(expected)*80)),
                            reduced_motion="reduce")
    page.set_default_timeout(60000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda response: errors.append(response.status) if response.status != 200 else None)
    config = dict(expected=expected, worktrees=max(1, args.live), landing=landing)
    page.add_init_script(script=f"({PROBE})({json.dumps(config)});")
    try:
        page.goto(url)
        if landing == "early":
            page.wait_for_function("()=>!document.querySelector('#browseNav').hidden")
            page.locator("#browseStories").click()
        elif landing in ("all", "repository"):
            page.wait_for_function("()=>loadTimes.worktrees_ms||loadTimes.error")
            if landing == "repository":
                page.wait_for_selector("#projectPath")
            page.locator("#browseStories").click()
        page.wait_for_function("()=>loadTimes.all_ms!=null||loadTimes.error", timeout=60000)
        results = page.evaluate("()=>loadTimes")
        if landing == "early":
            results.pop("worktrees_ms", None)
            if results.get("worktrees_ready_at_click", 0) >= config["worktrees"]:
                raise RuntimeError("All worktree counts finished before the early click")
        if results.get("error") or errors:
            raise RuntimeError(f"Incorrect response: {results}, {errors}")
        results.update(page.evaluate("""()=>{
          const start=performance.getEntriesByName('story-open')[0]?.startTime||0;
          const stories=performance.getEntriesByType('resource')
              .filter(e=>new URL(e.name).pathname.startsWith('/api/stories'));
          return {requests:stories.filter(e=>e.startTime>=start).length,
                  preview_requests:stories.filter(e=>e.startTime<start).length};
        }"""))
        if not results["requests"]:
            raise RuntimeError("No Story requests")
        # Check an actual diff from the list and a switch, separately from the list time.
        if args.diffs:
            for i, selector in enumerate([".sliceOpen", "#nextSlice"][:min(2, len(expected))]):
                control = page.locator(selector).first
                control.evaluate("""e=>e.addEventListener('click',()=>{window.diffStart=performance.now()},
                                 {capture:true,once:true})""")
                control.click()
                marker = "// Checkpoint " + str(i) if i < args.pins else "// Draft " + str(i-args.pins)
                key, count, _, _ = expected[i]
                page.wait_for_function("""([key,marker,count])=>{
                    if(document.querySelector('#storyJump').value!==key||
                       document.querySelector('#fileCount').textContent!==String(count)||
                       !document.querySelector('.reader')?.innerText.includes(marker))return false;
                    window.diffTime=performance.now()-diffStart;return true
                }""", arg=[key, marker, count])
                results["open_ms" if not i else "switch_ms"] = page.evaluate("()=>diffTime")
        if args.revisit and landing in ("all", "repository"):
            if args.diffs:
                page.locator("#backHome").click()
            if landing == "repository":
                page.wait_for_selector("#browseStories")
                page.go_back()
                page.wait_for_selector("#projectPath")
            else:
                page.locator("#browseAll").click()
            page.evaluate(PROBE, config)
            page.locator("#browseStories").click()
            page.wait_for_function("()=>loadTimes.all_ms!=null||loadTimes.error")
            returned = page.evaluate("()=>loadTimes")
            if returned.get("error"):
                raise RuntimeError(returned["error"])
            results["revisit_ms"] = returned["all_ms"]
        if errors:
            raise RuntimeError(f"Browser errors: {errors}")
        return {k: round(v, 2) for k, v in results.items()}
    finally:
        page.close()


def measure(browser, source, args, mode, folder, seed):
    session = tempfile.TemporaryDirectory() if seed is None else nullcontext(folder)
    with session as directory:
        trial = Path(directory)
        root, expected = seed or make_story(trial, args)
        with server(source, trial, root, "all" if mode == "early" else mode) as url:
            return run_browser(browser, url, expected, args, mode)


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--before", type=Path, help="Optional original source or portable app")
    parser.add_argument("--browser", required=True)
    parser.add_argument("--files", type=int, default=100)
    parser.add_argument("--changed", type=int, default=10)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--live", type=int, default=8)
    parser.add_argument("--pins", type=int, default=0)
    parser.add_argument("--landing", choices=["all", "repository", "early", "stories", "both"], default="both")
    parser.add_argument("--fresh-checkouts", action="store_true",
                        help="Recreate the checkout for each side to include first-access directory events")
    parser.add_argument("--diffs", action="store_true")
    parser.add_argument("--revisit", action="store_true")
    args = parser.parse_args()
    if (not 1 <= args.changed <= args.files or args.runs < 1 or min(args.live, args.pins) < 0
            or not 1 <= args.live+args.pins <= 32):
        parser.error("Use 1 to 32 slices, 1 <= changed <= files and a positive number of runs.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    builds = {"before": args.before.resolve()} if args.before else {}
    builds["after"] = args.source.resolve()
    modes = ["all", "stories"] if args.landing == "both" else [args.landing]
    trials = {mode: {name: [] for name in builds} for mode in modes}
    with tempfile.TemporaryDirectory() as directory, sync_playwright() as pw:
        folder = Path(directory)
        seed = None if args.fresh_checkouts else make_story(folder, args)
        browser = pw.chromium.launch(executable_path=args.browser)
        version = browser.version
        for n in range(args.runs):
            for mode in modes:
                order = reversed(builds) if n % 2 else builds
                for name in order:
                    sample = measure(browser, builds[name], args, mode, folder, seed)
                    print(mode, name, n+1, sample, file=sys.stderr, flush=True)
                    trials[mode][name].append(sample)
        browser.close()
    summary = {}
    for mode, runs in trials.items():
        summary[mode] = {}
        for name, samples in runs.items():
            columns = {k: [s[k] for s in samples] for k in samples[0]}
            summary[mode][name] = {k: [min(v), round(median(v), 3), max(v)] for k, v in columns.items()}
        if args.before:
            before, after = summary[mode]["before"], summary[mode]["after"]
            summary[mode]["all_speedup"] = round(before["all_ms"][1] / after["all_ms"][1], 2)
    print(json.dumps(dict(browser=version, live=args.live, pins=args.pins, files=args.files,
                          changed=args.changed, runs=args.runs, fresh_checkouts=args.fresh_checkouts,
                          summary=summary, samples=trials), indent=2))


if __name__ == "__main__":
    main()
