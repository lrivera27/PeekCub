"""Measure repository history, visible change totals and a file-search round trip."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from story_load import git, server


def make_history(folder, length):
    from local_git import git_environment

    root = folder / "project"
    root.mkdir()
    git(root, "init", "-qb", "main", "--template=")
    # Every non-root commit rewrites one line in one to four files.
    # The last file is touched exactly once in each four-commit group.
    with tempfile.TemporaryFile() as history:
        for i in range(length):
            title = f"Checkpoint {i}"
            change = f"value = {i}\n"
            history.write(("commit refs/heads/main\n"
                           f"committer Local benchmark <bench@example.invalid> {1700000000+i} +0000\n"
                           f"data {len(title)}\n{title}\n").encode("ascii"))
            for n in range(i % 4 + 1):
                history.write(f"M 100644 inline src/item-{n}.py\ndata {len(change)}\n{change}\n".encode("ascii"))
            history.write(b"\n")
        history.seek(0)
        subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "fast-import", "--quiet"],
                       stdin=history, env=git_environment(), cwd=root, check=True)
    git(root, "read-tree", "-u", "--reset", "HEAD")
    (root/"draft.txt").write_bytes(b"one more change\n")
    (folder / "seed.sqlite3").touch()
    return root


PROBE = r"""
({last})=>new Promise((resolve,reject)=>{
  const results={};
  const input=document.getElementById('searchReviews');
  let start=performance.now();
  document.querySelector('.repoCard').click();
  function search(value){
    start=performance.now();
    input.value=value;
    input.dispatchEvent(new Event('input',{bubbles:true}));
  }
  function frame(){
    const elapsed=performance.now()-start;
    if(elapsed>15000){reject(Error('History did not load'));return}
    const rows=[...document.querySelectorAll('.commitRow')].filter(node=>{
      const r=node.getBoundingClientRect();
      return r.height&&r.bottom<=innerHeight&&r.top>=0;
    });
    const filtering=results.open_ms!=null&&results.search_ms==null;
    const first=filtering?last-(last+1)%4:last;
    const step=filtering?4:1;
    const titles=rows.length>=5&&rows.every((node,i)=>
      node.querySelector('.commitTitle').textContent==='Checkpoint '+(first-step*i));
    if(titles)results.titles_ms??=elapsed;
    if(titles&&rows.every((node,i)=>{
      const count=1+(first-step*i)%4;
      return node.querySelector('.commitFiles')?.textContent===count+(count===1?' file':' files')&&
        node.querySelector('.added')?.textContent==='+'+count&&
        node.querySelector('.removed')?.textContent==='−'+count;
    })){
      if(results.open_ms==null){
        results.open_ms=elapsed;
        search('item-3.py');
      }else if(filtering){
        results.search_ms=elapsed;
        search('');
      }else{
        results.clear_ms=elapsed;
        resolve(results);
        return;
      }
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})
"""


def run_browser(browser, url, length):
    page = browser.new_page(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
    errors, calls = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda r: errors.append(r.status) if not r.ok else None)
    page.on("request", lambda r: calls.append(urlsplit(r.url).path))
    try:
        page.goto(url)
        page.wait_for_selector(".repoCard[data-state=changed]")
        timings = page.evaluate(PROBE, {"last": length-1})
        if errors:
            raise RuntimeError(errors)
        return dict(timings, history_requests=calls.count("/api/graph"),
                    count_requests=calls.count("/api/graph/counts"))
    finally:
        page.close()


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--before", type=Path)
    parser.add_argument("--commits", type=int, default=2000)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if not 100 <= args.commits <= 100000 or args.runs < 1:
        parser.error("Use 100 to 100000 commits and a positive number of runs.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    builds = {"before": args.before.resolve()} if args.before else {}
    builds["after"] = args.source.resolve()
    samples = {name: [] for name in builds}
    with tempfile.TemporaryDirectory() as directory, sync_playwright() as pw:
        folder = Path(directory)
        root = make_history(folder, args.commits)
        browser = pw.chromium.launch(executable_path=args.browser)
        version = browser.version
        for n in range(args.runs):
            order = reversed(builds) if n % 2 else builds
            for name in order:
                with server(builds[name], folder, root, "repos") as url:
                    result = run_browser(browser, url, args.commits)
                    print(name, n+1, result, file=sys.stderr, flush=True)
                    samples[name].append(result)
        browser.close()
    summary = {}
    for name, trials in samples.items():
        columns = {k: [s[k] for s in trials] for k in trials[0]}
        summary[name] = {k: [min(v), median(v), max(v)] for k, v in columns.items()}
    print(json.dumps(dict(browser=version, commits=args.commits, runs=args.runs,
                          summary=summary, samples=samples), indent=2))


if __name__ == "__main__":
    main()
