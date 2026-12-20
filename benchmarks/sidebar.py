"""Measure the browser's changed-file workflows, independently of Git and the network."""
import argparse
import json
from pathlib import Path
import shutil
from statistics import median
import sys

from playwright.sync_api import sync_playwright


# Use the same path order and operation sequence for each checkout. Read layout
# after dispatch so the cost of creating, styling and positioning rows counts.
TRIAL = """count => {
  const paths=Array.from({length:count},(_,n)=>'src/group'+Math.floor(n/100)+'/file'+n+'.ts');
  const diff=paths.map((path,n)=>({path,version:String(n),kind:'A',added:1,removed:0,
                                   edits:[[1,1,[],['export const value = '+n+';']]]}));
  const model={labels:['HEAD','Worktree'],diff};
  const input=$('fileQuery'),list=$('changedFiles');
  const filter=query=>{
    input.value=query;
    input.dispatchEvent(new Event('input',{bubbles:true}));
  };
  function measure(fn){
    void list.scrollHeight;
    const start=performance.now();
    fn();
    void list.scrollHeight;
    return Math.round((performance.now()-start)*100)/100;
  }
  Diff.reset();
  const open=measure(()=>Diff.load(model));
  const nodes=list.querySelectorAll('[role=treeitem]').length;
  const viewed=measure(()=>$('viewFlag').click());
  if($('viewProgress').value!==1)throw Error('Missing review mark');
  const next=measure(()=>$('fileNext').click());
  if($('fileName').textContent!==paths[1])throw Error('Wrong file');
  const narrow=measure(()=>filter('file'+(count-1)+'.ts'));
  if(list.querySelector('.fileItem')?.title!==paths.at(-1))throw Error('Missing final file');
  const clear=measure(()=>filter(''));
  if($('fileCount').textContent!==String(count))throw Error('Incomplete inventory');
  const delta=diff.map(({path,version})=>({path,version,reuse:true}));
  delta[count-1]={...diff.at(-1),version:'updated',edits:[[1,1,[],['export const value = -1;']]]};
  const refresh=measure(()=>Diff.load({...model,diff:delta}));
  if($('fileName').textContent!==paths[1]||$('viewProgress').value!==1)throw Error('Lost position');
  filter('file'+(count-1)+'.ts');
  list.querySelector('.fileItem').click();
  if(!$('diffPanes').textContent.includes('value = -1;'))throw Error('Stale final file');
  return {open,viewed,next,narrow,clear,refresh,nodes};
}"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--browser", default=shutil.which("chromium") or shutil.which("google-chrome"))
    parser.add_argument("--files", type=int, default=10000)
    parser.add_argument("--runs", type=int, default=7)
    args = parser.parse_args()
    if args.files < 2 or args.runs < 1:
        parser.error("Use at least two files and one run.")
    sys.path.insert(0, str(args.source.resolve() / "scripts"))
    from viewer import render
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.browser)
        page = browser.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
        shell = b"<!doctype html>\n" + render()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=shell))
        page.goto("http://127.0.0.1/")
        page.evaluate(TRIAL, args.files)  # warm up
        runs = [page.evaluate(TRIAL, args.files) for _ in range(args.runs)]
        medians = {key: round(median(run[key] for run in runs), 2) for key in runs[0] if key != "nodes"}
        print(json.dumps(dict(browser=browser.version, files=args.files, runs=args.runs,
                              median_ms=medians, mounted_rows=median(run["nodes"] for run in runs),
                              samples=runs), indent=2))
        browser.close()


if __name__ == "__main__":
    main()
