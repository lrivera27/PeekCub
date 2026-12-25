"""Measure Story interactions and reader frame intervals with normal motion enabled."""
import argparse
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from urllib.parse import urlsplit

from history import make_history
from story_load import git, server


def make_stories(folder, count, per_story):
    from live_git import Checkout
    from stories import StoryStore, reference, target_key

    root = make_history(folder, count + 1)
    heads = git(root, "log", "--format=%H").splitlines()
    ref, _, _ = reference(Checkout.locate(root), commit="HEAD")
    store = StoryStore(folder / "seed.sqlite3")
    try:
        # Every slice compares two real consecutive commits. Seed the private
        # database in one transaction so setup doesn't need thousands of CLIs.
        with store.transaction(True) as db:
            for first in reversed(range(0, count, per_story)):
                story = f"{first+count:016x}"
                name = f"Billing review {first//per_story}"
                db.execute("INSERT INTO stories VALUES (?,?,?)", (story, name, name.casefold()))
                for n in range(first, min(first+per_story, count)):
                    source = dict(ref, tip=heads[n], baseline=heads[n+1])
                    db.execute("INSERT INTO slices (id,story,position,title,source,target_key) VALUES (?,?,?,?,?,?)",
                               (f"{n:016x}", story, n+1-first, f"Checkpoint {count-n}",
                                json.dumps(source), target_key(source)))
        return root, store.list()
    finally:
        store.close()


# Time actual loopback requests through the first animation frame with the
# expected controls and visible totals. Keep watching through the entrance.
STORIES = r"""
async count=>{
  const frame=()=>new Promise(resolve=>requestAnimationFrame(resolve));
  const list=$('storyList'),result={};
  let animated=false;
  document.addEventListener('animationstart',e=>{
    if(e.target===$('stories')&&e.animationName==='rise')animated=true;
  });
  function ready(revised=false){
    const rows=list.querySelector('.storyRows')?.children;
    if(!rows||rows.length<8)return false;
    for(let n=0;n<8;n++){
      const expected=!n&&revised?4:(count-n)%4+1;
      const stats=rows[n].querySelector('.sliceStats'),box=stats?.getBoundingClientRect();
      if(rows[n].dataset.key!==n.toString(16).padStart(16,'0')||!box?.width||box.top<0||box.bottom>innerHeight||
         stats.querySelector('.sliceCount')?.textContent!==expected+(expected===1?' file':' files')||
         stats.querySelector('.added')?.textContent!=='+'+expected||
         stats.querySelector('.removed')?.textContent!=='−'+expected)return false;
    }
    return true;
  }
  async function measure(key,action,done,observe=0){
    await frame();
    const start=performance.now();
    let last=start,largest=0;
    action();
    do{
      await frame();
      const ok=done(),now=performance.now();
      if(ok)result[key+'_ms']??=now-start;
      largest=Math.max(largest,now-last);
      last=now;
      if(now-start>15000)throw Error('No verified result for '+key);
    }while(result[key+'_ms']==null||last-start<observe);
    if(observe)result[key+'_max_frame_ms']=largest;
  }
  await measure('stories',()=>$('browseStories').click(),()=>ready(),240);
  if(!animated||list.querySelectorAll('.sliceOpen').length!==count)throw Error('Missing motion or titles');
  await measure('picker',()=>list.querySelector('.sliceSource .endCommit').click(),
    ()=>$('storyEditor').open&&$('editCommit').options.length>2,180);
  $('editStoryTitle').value='Revised total';
  await measure('rename',()=>$('saveStoryEdit').click(),
    ()=>!$('storyEditor').open&&list.querySelector('.sliceTitle').textContent==='Revised total'&&ready(),180);
  const base=list.querySelector('.sliceSource .startCommit');
  await measure('base_picker',()=>base.click(),()=>$('storyEditor').open&&$('editBase').options.length>3);
  const option=[...$('editBase').options].find(o=>o.textContent.endsWith('  Checkpoint '+(count-2)));
  $('editBase').value=option.value;
  $('editBase').dispatchEvent(new Event('change'));
  await measure('repin',()=>$('saveStoryEdit').click(),
    ()=>!$('storyEditor').open&&list.querySelector('.startCommit').textContent===option.value.slice(0,8)&&ready(true));
  const diff=$('diffPanes');
  await measure('open',()=>list.querySelector('.sliceOpen').click(),
    ()=>$('fileName').textContent==='src/item-0.py'&&diff.textContent.includes('value = '+count));
  await measure('next',()=>$('nextSlice').click(),()=>$('storyJump').value==='0000000000000001'&&
    diff.textContent.includes('value = '+(count-1)));
  await measure('back',()=>$('backHome').click(),()=>!$('stories').hidden&&ready(true),200);
  return result;
}
"""


# Measure just the viewer on a page without a session. The same full, public
# snapshot reaches both builds. Copying a network response is outside the timer.
RENDER = r"""
async groups=>{
  const frame=()=>new Promise(resolve=>requestAnimationFrame(resolve));
  const list=$('storyList'),dashboard=$('dashboard');
  $('stories').hidden=false;
  dashboard.dataset.view='stories';
  let data;
  const stories=storyView({request:async()=>data,rows:new Map(),active:()=>({})});
  async function cost(operation){
    void dashboard.scrollHeight;
    const start=performance.now();
    await operation();
    void dashboard.scrollHeight;
    return performance.now()-start;
  }
  data=structuredClone(groups);
  const render_ms=await cost(()=>stories.refresh());
  await frame();await frame();
  const edit=[],clear=[];
  for(let n=0;n<5;n++){
    data=structuredClone(groups);
    const title='New name '+n;
    data[0].slices[0].title=title;
    edit.push(await cost(()=>stories.refresh()));
    if(list.querySelector('.sliceTitle').textContent!==title)throw Error('Stale slice title');
    await frame();
    await cost(()=>stories.filter('no-such-slice'));
    clear.push(await cost(()=>stories.filter('')));
    if(list.querySelectorAll('.storyCard:not([hidden])').length!==groups.length)throw Error('Lost a story');
    await frame();
  }
  return {render_ms,render_edit_ms:edit.sort((a,b)=>a-b)[2],clear_ms:clear.sort((a,b)=>a-b)[2]};
}
"""


READER = r"""
async count=>{
  const frame=()=>new Promise(resolve=>requestAnimationFrame(resolve));
  const result={},base=[],edits=[],panes=$('diffPanes');
  for(let n=0;n<count;n++){
    const line='\t\t\t\t\texport const amount'+n+'=calculate(value);';
    base.push(line);
    if(n%2===0)edits.push([n+1,n+1,1,[line.replace('amount','savings')]]);
  }
  const file={path:'src/billing.ts',kind:'M',version:'initial',added:edits.length,removed:edits.length,base,edits};
  Diff.settings({layout:'split',wrap:'on'},()=>{});
  Diff.load({labels:['Before','After'],diff:[file]});
  const [a,b]=panes.querySelectorAll('.reader');
  async function trial(key,steps,move){
    for(let n=0;n<4;n++)await frame();
    const times=[],gaps=[];
    let last=performance.now();
    for(let i=0;i<steps;i++){
      const start=performance.now();
      move(i);
      void panes.offsetHeight;
      times.push(performance.now()-start);
      await frame();
      const now=performance.now();
      gaps.push(now-last);
      last=now;
    }
    for(let n=0;n<3;n++)await frame();
    if(!a.scrollTop||Math.abs(a.scrollTop-b.scrollTop)>1)throw Error('Readers out of sync');
    result[key+'_p95_frame_ms']=gaps.sort((a,b)=>a-b)[Math.ceil(.95*steps)-1];
    if(key==='match'){
      times.sort((a,b)=>a-b);
      result.match_ms=(times[steps/2-1]+times[steps/2])/2;
    }
  }
  await trial('scroll',64,()=>a.scrollTop+=210);
  await trial('resize',64,i=>{
    $('fileArea').style.setProperty('--file-width',Math.round(295+70*Math.sin(i/10))+'px');
  });
  $('findBtn').click();
  $('findQuery').value='calculate';
  $('findQuery').dispatchEvent(new Event('input'));
  const timeout=performance.now()+5000;
  while(!panes.querySelector('.activeHit')){
    if(performance.now()>timeout)throw Error('No match');
    await frame();
  }
  const first=$('matchCount').textContent;
  await trial('match',24,()=>$('matchNext').click());
  if(first===$('matchCount').textContent||panes.querySelector('.activeHit')?.textContent!=='calculate')
    throw Error('Incorrect search result');
  return result;
}
"""


SAVES = r"""
async count=>{
  const labels=['HEAD','Worktree'];
  const diff=Array.from({length:count},(_,n)=>({path:'src/group'+Math.floor(n/100)+'/file'+n+'.ts',
    version:'file'+n,kind:'A',added:1,removed:0,edits:[[1,1,[],['const total = '+n]]]}));
  Diff.load({labels,diff});
  $('fileName').click();
  const cursor=document.activeElement.title;
  if(cursor!==diff[0].path)throw Error('Wrong selection');
  function saves(index,extra){
    const times=[];
    for(let n=0;n<30;n++){
      const added=2+n%2;
      const edits=[[1,1,[],Array.from({length:added},(_,i)=>'Revision '+n+' line '+i)]];
      const update={...diff[index],version:'version'+n,edits,added};
      const start=performance.now();
      Diff.load({labels,partial:true,diff:[update]});
      void $('diffPanes').offsetHeight;
      times.push(performance.now()-start);
      if(document.activeElement.title!==cursor||$('overallStats').firstChild.textContent!=='+'+(count-1+added+extra))
        throw Error('Lost focus or incorrect line count');
    }
    return times.reduce((a,b)=>a+b)/times.length;
  }
  const other_file_ms=saves(count-1,0);
  if($('fileName').textContent!==cursor||!$('diffPanes').textContent.includes('const total = 0'))throw Error('Lost selection');
  const selected_file_ms=saves(0,2);
  if(!$('diffPanes').textContent.includes('Revision 29'))throw Error('Stale selection');
  $('fileBack').click();
  if(!$('diffPanes').textContent.includes('Revision 29'))throw Error('Stale last file');
  return {other_file_ms,selected_file_ms};
}
"""


def measure(browser, url, args, groups):
    errors, replies = [], []

    def response(reply):
        if not reply.ok:
            errors.append(reply.status)
        if reply.request.method == "POST" and urlsplit(reply.url).path == "/api/stories":
            replies.append(int(reply.headers["content-length"]))

    results = {}
    for probe, data in [(STORIES, args.slices), (RENDER, groups), (READER, args.lines), (SAVES, args.files)]:
        page = browser.new_page(viewport={"width": 1440, "height": 1000 if probe == STORIES else 900},
                                reduced_motion="no-preference")
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", response)
        try:
            page.goto(url if probe == STORIES else url.split("#")[0])
            if probe == STORIES:
                page.wait_for_selector(".watchRow[data-state=changed]")
            results.update(page.evaluate(probe, data))
            if errors:
                raise RuntimeError(errors)
        finally:
            page.close()
    results["rename_bytes"], results["repin_bytes"] = replies
    return {key: round(value, 4) for key, value in results.items()}


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--before", type=Path)
    parser.add_argument("--slices", type=int, default=2000)
    parser.add_argument("--per-story", type=int, default=20)
    parser.add_argument("--lines", type=int, default=60000)
    parser.add_argument("--files", type=int, default=20000)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.slices < 20 or args.slices % 20 or not 8 <= args.per_story <= args.slices:
        parser.error("Use a positive multiple of 20 slices and between 8 and that many slices per Story.")
    if args.lines < 2000 or args.files < 2 or args.runs < 1:
        parser.error("Use at least 2000 lines, two files and one run.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    builds = {"before": args.before.resolve()} if args.before else {}
    builds["after"] = args.source.resolve()
    samples = {key: [] for key in builds}
    with tempfile.TemporaryDirectory() as directory, sync_playwright() as pw:
        folder = Path(directory)
        root, groups = make_stories(folder, args.slices, args.per_story)
        browser = pw.chromium.launch(executable_path=args.browser)
        version = browser.version
        for trial in range(args.runs):
            for key in reversed(builds) if trial % 2 else builds:
                with server(builds[key], folder, root, "all") as url:
                    sample = measure(browser, url, args, groups)
                samples[key].append(sample)
                print(key, trial+1, sample, file=sys.stderr, flush=True)
        browser.close()
    summary = {}
    for key, trials in samples.items():
        columns = {name: [trial[name] for trial in trials] for name in trials[0]}
        summary[key] = {name: [min(v), median(v), max(v)] for name, v in columns.items()}
    print(json.dumps(dict(browser=version, slices=args.slices, per_story=args.per_story, lines=args.lines, files=args.files,
                          runs=args.runs, summary=summary, samples=samples), indent=2))


if __name__ == "__main__":
    main()
