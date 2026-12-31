'use strict';

// One ordered list per story. The sidebar and full-file reader are shared
// with ordinary worktrees; story navigation never copies or moves a checkout.
function storyView({request,readSelection,repos,projectTrees,listen,open,active,visit,showList,home}){
  const list=$('storyList'),closed=new Set(),searchClosed=new Set(),items=new Map();
  let indexVersion='',liveCountGeneration=0,readingLiveCount=false,loadedLiveCount=0;
  const liveBadge=$('storyLiveBadge'),liveDescription=$('storyLiveDescription');
  function showLiveCount(count){
    const caption=count+' live';
    if(liveBadge.dataset.count===caption)return;
    liveBadge.dataset.count=caption;
    const description=count?count+' live '+(count===1?'slice':'slices'):'';
    text(liveDescription,description);
    liveBadge.title=description;
    liveBadge.hidden=!count;
  }
  async function refreshLiveCount(){
    if(readingLiveCount)return;
    readingLiveCount=true;
    const check=++liveCountGeneration;
    try{
      const data=await request('stories/live-count');
      if(check===liveCountGeneration&&Number.isInteger(data?.live))showLiveCount(data.live);
    }catch{/* Other tabs still work when the local Stories database is unavailable. */}
    finally{readingLiveCount=false}
  }
  const form=$('sliceForm'),dialog=$('sliceDialog'),tree=$('sliceTree'),choose=$('storySelect');
  const repository=$('sliceRepo'),sourcesById=new Map();
  const editor=$('storyEditor'),review=$('reviewSlice'),jump=$('storyJump');
  const deletion=$('deleteStoryDialog'),confirmDelete=$('confirmDeleteStory');
  let groups=[],jumpDirty=true,query='',generation=0,failed='',pin=false,commitLoad=0,editing=null;
  const readKey=()=>active()?.slice?active().id:null;
  const startText=row=>row.initial?'Empty tree':row.baseline.slice(0,8);
  const sourceText=row=>row.tip?startText(row)+' → '+row.tip.slice(0,8):
    (row.branch||'Detached HEAD')+' · from '+startText(row);
  function action(glyph,description,click,caption='',kind='tool'){
    const button=el('button',kind);
    button.title=description;
    button.setAttribute('aria-label',description);
    button.type='button';
    button.append(icon(glyph));
    if(caption)button.append(el('span','',caption));
    button.onclick=click;
    return button;
  }
  function completed(story){
    return story.slices.reduce((n,s)=>n+Number(s.reviewed),0);
  }
  // Only request counts for visible slices. Opening a diff never waits on this queue.
  const visible=new Set(),pending=new Map(),counting=new Set();
  const firstScreen=24;
  let reading=false;
  // Keep every title and its tab stop in document order. Build the extra
  // controls just ahead of scrolling, or synchronously on keyboard focus.
  // Only the viewport observer below is allowed to request counts.
  const approaching=new IntersectionObserver(entries=>{
    for(const entry of entries){
      if(!entry.isIntersecting)continue;
      const row=items.get(entry.target.dataset.key);
      if(row?.line===entry.target)showDetails(row);
    }
  },{rootMargin:'640px 0px'});
  const observer=new IntersectionObserver(entries=>{
    for(const entry of entries){
      const row=items.get(entry.target.dataset.key);
      if(!row||row.line!==entry.target)continue;
      if(entry.isIntersecting)visible.add(row);
      else visible.delete(row);
    }
    check();
  });
  function paintSummary(row){
    const data=row.summary,node=row.stats;
    if(!data||!node)return;
    const key=[data.state,data.count,data.blocked,data.skipped,data.reason,data.added,data.removed].join('|');
    if(node.dataset.summary===key)return;
    node.dataset.summary=key;
    const paused=data.state==='unavailable';
    const hint=paused?'Paused':data.blocked?data.blocked+' blocked':data.count?
      data.count+(data.count===1?' file':' files'):row.tip?'No changes':'Watching';
    node.replaceChildren(el('span','sliceCount',hint));
    node.dataset.state=paused||data.skipped?'warning':data.state;
    node.title=data.reason||(data.count?hint:row.tip?'Empty diff':'Waiting for edits or new commits');
    if(data.count){
      const delta=el('span','numstat');
      stats(delta,data.added,data.removed);
      node.append(delta);
    }
  }
  function check(force=false){
    if(active()||document.hidden||$('stories').hidden||dialog.open||editor.open||deletion.open)return;
    for(const row of visible){
      if(!force&&row.checked&&(row.tip&&row.summary?.state!=='unavailable'||Date.now()-row.checked<2200))continue;
      if(force||!counting.has(row)&&!pending.has(row))pending.set(row,force);
    }
    if(!reading)drain();
  }
  const onList=()=>!active()&&!document.hidden&&!$('stories').hidden;
  function accept(row,data){
    if(!data||!onList()||items.get(row.id)!==row)return;
    const wasPending=needsReview(row);
    row.summary=data;
    row.checked=Date.now();
    paintSummary(row);
    if(wasPending!==needsReview(row))nextAction(row.owner);
    if(row.reviewed&&data.reviewed===false)refresh();
  }
  async function counts(batch,force){
    // Keep unrelated repositories independent. One job per set of pinned
    // ranges, or per live worktree when its count could not be shared.
    const queue=[],groups=new Map();
    for(const row of batch){
      if(!row.tip){queue.push(row);continue}
      if(!groups.has(row.group)){
        const pins=[];
        groups.set(row.group,pins);
        queue.push(pins);
      }
      groups.get(row.group).push(row);
    }
    async function commits(pins){
      if(!pins.length)return;
      let ready={};
      try{ready=await readSelection('stories/counts','POST','',force,pins.map(row=>row.id))||{}}
      catch{/* Fall back to the single-slice reader. */}
      for(const row of pins){
        if(ready[row.id])accept(row,ready[row.id]);
        else queue.push(row);
      }
    }
    let cursor=0;
    async function worker(){
      while(onList()&&cursor<queue.length){
        const row=queue[cursor++];
        if(Array.isArray(row)){
          await commits(row.filter(item=>visible.has(item)));
          continue;
        }
        if(!visible.has(row))continue;
        try{accept(row,await readSelection('stories/'+row.id,'GET','',force))}
        catch{row.checked=0}
      }
    }
    // Up to four live scans and one grouped commit read. Leave a browser
    // connection available for the slice the user opens.
    const jobs=Math.min(queue.length,groups.size?5:4);
    await Promise.all(Array.from({length:jobs},worker));
  }
  async function drain(){
    reading=true;
    try{
      while(pending.size&&onList()){
        const batch=[],force=pending.values().next().value;
        for(const [row,requested] of pending){
          if(requested!==force)continue;
          pending.delete(row);
          if(!visible.has(row))continue;
          batch.push(row);
          counting.add(row);
          if(batch.length===24)break;
        }
        if(batch.length)await counts(batch,force);
        counting.clear();
      }
    }finally{counting.clear();reading=false}
    watchVisible();
  }
  async function watchVisible(){
    if(!onList())return;
    const live=[...visible].filter(row=>!row.tip&&row.checked).slice(0,firstScreen);
    if(!live.length)return;
    const signal=await listen('stories/wait',live.map(row=>row.id));
    if(!signal||!onList())return;
    const row=items.get(signal.changed);
    if(!row||!live.includes(row)||!visible.has(row)){watchVisible();return}
    row.checked=0;
    check();
  }
  function commitButton(item,side,caption){
    const button=el('button','storyCommit '+(side?'endCommit':'startCommit'),caption);
    button.type='button';
    button.title=(side?'Change ending commit':item.initial?'Change starting point':'Change starting commit')+' · '+caption;
    button.setAttribute('aria-label',button.title);
    button.setAttribute('aria-haspopup','dialog');
    button.onclick=()=>editItem(item,side?'editCommit':'editBase');
    return button;
  }
  function revision(side,caption){
    const item=active();
    if(!item?.slice)return caption;
    const editable=side?item.tip:item.scope!=='unstaged';
    return editable?commitButton(item,side,caption):caption;
  }
  function describeSlice(item,index){
    const number=String(index+1).padStart(2,'0'),button=item.node;
    const source=sourceText(item);
    text(button.firstChild,item.title);
    button.setAttribute('aria-label','Open slice '+(index+1)+', '+item.title+', '+item.project+', '+source+(item.reviewed?', reviewed':''));
    button.title=item.title+'\n'+item.project+' · '+source;
    item.line.classList.toggle('reviewed',item.reviewed);
    if(!item.edit)return;
    item.edit.title='Edit slice '+item.title;
    item.edit.setAttribute('aria-label',item.edit.title);
    item.badge.textContent=number;
    item.done.replaceChildren();
    item.done.title=item.reviewed?'Reviewed':'';
    if(item.reviewed){
      item.done.append(icon('check'));
      item.badge.append(icon('check'));
    }
  }
  function sliceRow(item){
    const line=el('div','sliceLine'),body=el('div','sliceBody'),button=el('button','sliceOpen');
    const main=el('span','sliceMain');
    line.dataset.key=item.id;
    button.append(el('span','sliceTitle'));
    main.append(button);
    body.append(main);
    line.append(body);
    item.line=line;
    item.node=button;
    button.onclick=()=>open(item);
    button.onfocus=()=>showDetails(item);
    items.set(item.id,item);
    approaching.observe(line);
  }
  function showDetails(item){
    if(item.edit)return;
    const {line,node:button}=item,body=line.firstChild;
    approaching.unobserve(line);
    button.onfocus=null;
    const meta=el('span','sliceMeta'),flag=el('span','sourceFlag',item.tip?'Commit':'Live');
    flag.dataset.type=item.tip?'commit':'live';
    const source=el('span','sliceSource');
    if(!item.tip)source.append(el('span','sliceBranch',(item.branch||'Detached HEAD')+' · from'));
    source.append(commitButton(item,0,startText(item)));
    if(item.tip)source.append(' → ',commitButton(item,1,item.tip.slice(0,8)));
    meta.append(el('strong','',item.project),icon(item.tip?'commit':'branch'),source);
    button.parentElement.append(meta);
    item.stats=el('span','sliceStats');
    item.stats.id='sliceStats-'+item.id;
    button.setAttribute('aria-describedby',item.stats.id);
    item.badge=el('span','sliceNumber');
    item.done=el('span','sliceDone');
    body.prepend(item.badge);
    body.append(item.stats,item.done,flag,icon('right'));
    item.edit=action('edit','Edit slice',()=>editItem(item));
    item.edit.setAttribute('aria-haspopup','dialog');
    item.edit.classList.add('editSlice');
    line.append(item.edit);
    describeSlice(item,item.owner.slices.indexOf(item));
    paintSummary(item);
    observer.observe(line);
  }
  function fold(story){
    const folded=(query?searchClosed:closed).has(story.id);
    if(story.body.hidden===folded&&story.toggle.hasAttribute('aria-expanded'))return;
    story.body.hidden=folded;
    story.node.classList.toggle('folded',folded);
    story.toggle.setAttribute('aria-expanded',String(!folded));
    setIcon(story.toggle.firstChild,folded?'right':'down');
  }
  function progress(story){
    const n=story.slices.length,done=completed(story);
    text(story.progress,done+' / '+n+' reviewed');
    story.progress.style.setProperty('--complete',n?100*done/n+'%':'0%');
    story.progress.classList.toggle('complete',!!n&&done===n);
  }
  function needsReview(row){
    // A slice can open before its count arrives. Once known, skip results
    // that cannot be marked reviewed until their contents change.
    const data=row.summary;
    return !row.reviewed&&(!data||data.state==='changed'&&!data.skipped&&!data.blocked);
  }
  function nextAction(story){
    const next=(story.matches||story.slices).find(needsReview);
    const button=story.reviewNext;
    const hidden=!next;
    if(button.hidden!==hidden)button.hidden=hidden;
    story.next=next;
    if(!next)return;
    const hint='Review next · '+story.title+' · '+next.title;
    if(button.title===hint)return;
    button.title=hint;
    button.setAttribute('aria-label',hint);
  }
  function card(story){
    const node=el('article','storyCard'),heading=el('div','storyHeading');
    const toggle=action('down',story.title,()=>{
      const folds=query?searchClosed:closed;
      if(folds.has(story.id))folds.delete(story.id);else folds.add(story.id);
      fold(story);
    },story.title,'storyTitle');
    const addButton=action('plus','Add slice to '+story.title,()=>add(null,story.id),'Add slice','appendSlice');
    const editButton=action('edit','Edit story '+story.title,()=>editItem(story),'Edit','tool editStory');
    const deleteButton=action('trash','Delete story '+story.title,()=>deleteStory(story),'Delete','tool deleteStory');
    for(const button of [addButton,editButton,deleteButton])button.setAttribute('aria-haspopup','dialog');
    toggle.setAttribute('aria-keyshortcuts','Delete');
    toggle.onkeydown=e=>{
      if(e.key!=='Delete'||e.repeat||e.altKey||e.ctrlKey||e.metaKey||e.shiftKey)return;
      e.preventDefault();
      deleteStory(story);
    };
    story.progress=el('span','storyProgress');
    story.reviewNext=action('arrow','Review next',()=>{
      if(story.next)open(story.next,true,story.reviewNext);
    },'Review next','reviewNext');
    heading.append(toggle,story.progress,story.reviewNext,addButton,editButton,deleteButton);
    node.dataset.key=story.id;
    const body=el('div','storyRows');
    body.id='slices-'+story.id;
    toggle.setAttribute('aria-controls',body.id);
    node.append(heading,body);
    Object.assign(story,{node,toggle,body,addButton,editButton,deleteButton});
    fold(story);
  }
  function detach(row){
    approaching.unobserve(row.line);
    observer.unobserve(row.line);
    visible.delete(row);
    pending.delete(row);
    row.line.remove();
    items.delete(row.id);
  }
  function renameStory(story,title){
    story.title=title;
    text(story.toggle.lastChild,title);
    for(const [button,label] of [[story.toggle,title],[story.addButton,'Add slice to '+title],
      [story.editButton,'Edit story '+title],[story.deleteButton,'Delete story '+title]]){
      button.title=label;
      button.setAttribute('aria-label',label);
    }
    jumpDirty=true;
  }
  function updateStory(group,data){
    const body=group.body;
    // Decide once per story. A :has() check on every row makes a long
    // story rescan its siblings on every style change.
    body.classList.toggle('manySlices',data.length>firstScreen);
    const ids=new Set(data.map(row=>row.id));
    for(const row of group.slices)if(!ids.has(row.id))detach(row);
    if(body.firstElementChild?.classList.contains('emptyStory'))body.firstChild.remove();
    let previous=null;
    group.slices=data.map((meta,index)=>{
      const prior=items.get(meta.id);
      // A changed comparison invalidates both the open diff and any pending
      // count. Never accept the old request just because the slice ID matches.
      const same=prior&&prior.baseline===meta.baseline&&prior.tip===meta.tip&&prior.initial===meta.initial&&
        prior.project===meta.project&&prior.branch===meta.branch&&prior.group===meta.group;
      if(prior&&!same)detach(prior);
      const moved=group.slices[index]?.id!==meta.id;
      const renamed=prior?.title!==meta.title;
      if(moved||renamed)jumpDirty=true;
      const row=same?prior:{};
      if(!same||moved||renamed||prior.reviewed!==meta.reviewed||prior.owner!==group){
        const search=[meta.title,meta.project,meta.branch,meta.tip,meta.baseline].join(' ').toLowerCase();
        Object.assign(row,meta,{slice:true,owner:group,record:meta,search,
          label:meta.tip?meta.tip.slice(0,10):meta.branch||'Detached HEAD',location:meta.project});
        if(!same)sliceRow(row);
        describeSlice(row,index);
      }
      // Several external moves can leave an unchanged index between two
      // moved rows. Compare actual neighbours even when its label is valid.
      const next=previous?previous.nextElementSibling:body.firstElementChild;
      if(next!==row.line)body.insertBefore(row.line,next);
      previous=row.line;
      return row;
    });
    if(!group.slices.length)body.append(el('p','emptyStory','Add a slice to start this review.'));
    progress(group);
  }
  function apply(data,liveCheck=++liveCountGeneration){
    loadedLiveCount=0;
    for(const group of data){
      for(const slice of group.slices)if(slice.tip===null)loadedLiveCount++;
    }
    if(liveCheck===liveCountGeneration)showLiveCount(loadedLiveCount);
    const focus=document.activeElement,focused=focus?.closest('[data-key]')?.dataset.key;
    const prior=new Map(groups.map(g=>[g.id,g]));
    const keep=new Set(data.map(g=>g.id));
    for(const group of groups){
      if(keep.has(group.id))continue;
      group.node.remove();
      for(const row of group.slices)detach(row);
      closed.delete(group.id);
      searchClosed.delete(group.id);
      jumpDirty=true;
    }
    let changed=!!failed||groups.length!==data.length;
    failed='';
    groups=data.map((record,index)=>{
      let group=prior.get(record.id);
      if(record===group)return group;
      const version=JSON.stringify(record);
      if(group?.stamp!==version){
        changed=true;
        if(!group){
          group={id:record.id,title:record.title,slices:[]};
          card(group);
          jumpDirty=true;
        }else if(record.title!==group.title)renameStory(group,record.title);
        if(group.slices.length!==record.slices.length)jumpDirty=true;
        updateStory(group,record.slices);
        group.stamp=version;
      }
      if(list.children[index]!==group.node){
        list.insertBefore(group.node,list.children[index]||null);
        changed=jumpDirty=true;
      }
      return group;
    });
    if(!changed)return;
    const key=readKey();
    if(key&&!items.has(key))home('This slice was removed.');
    else if(key&&items.get(key)!==active())open(items.get(key),false);
    filter(query);
    if(focused&&document.activeElement!==focus){
      const parent=items.get(focused)?.line||groups.find(g=>g.id===focused)?.node;
      [...parent?.querySelectorAll('button')||[]].find(b=>b.className===focus.className)?.focus({preventScroll:true});
    }
    if(readKey())bar(active());
  }
  let pendingIndex=0;
  function pollIndex(recount){
    // External registrations only need a database version check between
    // recounts. Never supersede a manual refresh or queue overlapping polls.
    if(!pendingIndex)refresh(false,!recount);
  }
  async function refresh(force=false,metadataOnly=false){
    const requestID=++generation,liveCheck=++liveCountGeneration;
    pendingIndex=requestID;
    try{
      const data=await request('stories','GET',force?'':indexVersion,force||metadataOnly);
      if(requestID!==generation)return;
      if(data.stories!==null)apply(data.stories||data,liveCheck);
      else if(liveCheck===liveCountGeneration)showLiveCount(loadedLiveCount);
      indexVersion=data.version||'';
      for(const [id,summary] of Object.entries(data.counts||{})){
        const row=items.get(id);
        if(row)accept(row,summary);
      }
      if(!metadataOnly)check(force);
    }catch(error){
      if(requestID!==generation)return;
      indexVersion='';
      failed=error.message;
      filter(query);
    }finally{if(pendingIndex===requestID)pendingIndex=0}
  }
  async function change(data,closeOnSave=null){
    ++generation;
    const base=indexVersion;
    const response=await request('stories','POST',base,false,data);
    ++generation;
    closeOnSave?.close();
    if(response.story||response.slice){
      const item=response.slice&&items.get(response.slice.id);
      const group=response.story?groups.find(g=>g.id===response.story.id):item?.owner;
      if(!group||indexVersion!==base){
        await refresh(true);
        return response.result;
      }
      const updated=response.story||{id:group.id,title:group.title,
        slices:group.slices.map(row=>row===item?response.slice:row.record)};
      apply(groups.map(g=>g===group?updated:g));
    }else apply(response.stories);
    indexVersion=response.version||'';
    return response.result;
  }
  function filter(value){
    if(query!==value)searchClosed.clear();
    query=value;
    if($('stories').hidden)return;
    let shown=0,remaining=firstScreen;
    const words=value.toLowerCase().trim().split(/\s+/);
    for(const story of groups){
      const name=story.title.toLowerCase();
      const missing=words.filter(w=>!name.includes(w));
      const all=!missing.length;
      const matches=all?null:story.slices.filter(item=>missing.every(w=>item.search.includes(w)));
      const hidden=!all&&!matches.length;
      if(story.node.hidden!==hidden)story.node.hidden=hidden;
      if(hidden)continue;
      shown++;
      const count=all?story.slices.length:matches.length;
      if(count!==story.shown){
        story.node.style.setProperty('--slices',String(count));
        story.shown=count;
      }
      if(!all||story.filtered){
        const selected=matches&&new Set(matches);
        for(const item of story.slices){
          const hide=!all&&!selected.has(item);
          if(item.line.hidden!==hide)item.line.hidden=hide;
        }
        story.filtered=!all;
      }
      story.matches=matches;
      nextAction(story);
      fold(story);
      if(!story.body.hidden&&remaining>0){
        const candidates=matches||story.slices;
        for(let i=0;i<Math.min(remaining,candidates.length);i++)showDetails(candidates[i]);
        remaining-=candidates.length;
      }
    }
    text($('total'),value?shown+' / '+groups.length:String(groups.length));
    $('storyEmpty').hidden=!!shown&&!failed;
    $('storyStart').hidden=!!failed||!repos.size&&!groups.length;
    $('newStory').disabled=!repos.size||!!failed;
    const empty=!groups.length;
    text($('storyPrompt'),failed?'Stories unavailable':!empty?'No matching stories':'Review related changes together');
    text($('storyHelp'),failed||(!empty?'Try a different name, repository or branch.':!repos.size?
      'Open a local repository to start a story.':
      'Start with a live worktree or a pinned commit. Add more slices in the order you want to review them.'));
    text($('storyStart'),empty?'Create your first story':'Clear search');
    $('storyStart').onclick=empty?()=>add(null,null,true):()=>$('clearSearch').click();
  }
  function option(value,caption){const o=el('option','',caption);o.value=value;return o}
  function revisions(select,history,current,automatic=''){
    const options=history.map(c=>option(c.oid,c.oid.slice(0,8)+'  '+c.subject));
    // A saved commit can be older than the history page or on another branch.
    if(current&&current!=='other'&&!history.some(c=>c.oid===current)){
      options.unshift(option(current,current.slice(0,8)));
    }
    if(automatic)options.unshift(option('',automatic));
    select.replaceChildren(...options,option('other','Other local revision…'));
    select.value=current;
  }
  function customField(select,input,enabled=true){
    const custom=enabled&&select.value==='other';
    input.parentElement.hidden=!custom;
    input.required=custom;
  }
  function selectedRevision(select,input){
    return select.value==='other'?input.value.trim():select.value||null;
  }
  function source(){
    const row=sourcesById.get(tree.value);
    $('storyNameField').hidden=!!choose.value;
    $('storyName').required=!choose.value;
    text($('saveSlice'),choose.value?'Add slice':'Create story');
    $('useLive').setAttribute('aria-pressed',String(!pin));
    $('useCommit').setAttribute('aria-pressed',String(pin));
    $('commitField').hidden=!pin||!row;
    $('sliceLabel').placeholder=pin?'Use the commit title':row?.label||'Use the branch name';
    if(!row)return;
    text($('sliceLocation'),row.location);
    $('sliceLocation').title=row.location;
    customField($('commitSelect'),$('sliceCommit'),pin);
    customField($('baseSelect'),$('sliceBase'),$('baseChoice').open);
    text($('sliceHint'),pin?'Keep this commit’s diff even if the worktree moves on.':
      'Track saved edits and future commits from '+(row.oid.slice(0,8)||'the empty tree')+'.');
  }
  async function commits(reset=false){
    const id=tree.value,row=sourcesById.get(id);
    if(!row)return;
    const visit=++commitLoad;
    const end=$('commitSelect'),base=$('baseSelect');
    const automatic=pin?'First parent of the commit':row.oid?'Current HEAD · '+row.oid.slice(0,8):'Empty tree';
    function populate(history,reset){
      // An older commit or an unmerged branch may be absent from HEAD's
      // recent history. Keep its title and exact ID in the picker.
      const chosen=row.preferred;
      const choices=chosen&&!history.some(c=>c.oid===chosen.oid)?[chosen,...history]:history;
      revisions(end,choices,reset?chosen?.oid||row.oid||'other':end.value||'other');
      revisions(base,history,reset?'':base.value,automatic);
      source();
    }
    if(reset)$('sliceBase').value=$('sliceCommit').value='';
    populate(row.history||(row.oid?[row]:[]),reset);
    if(row.history||!pin&&!$('baseChoice').open)return;
    try{
      const history=await request('stories/commits/'+id);
      if(visit!==commitLoad||tree.value!==id||!dialog.open||!history?.length)return;
      row.history=history;
      populate(history,false);
    }catch{/* A typed local revision is still available. */}
  }
  async function add(row=null,owner=null,newStory=false,preferred=null){
    if(!repos.size){notify('Open a local repository first');return}
    const origin=visit(),selection=++commitLoad;
    await refresh(false,true);
    // Opening another result or leaving the list cancels a pending picker.
    if(visit()!==origin||selection!==commitLoad||dialog.open||active())return;
    if(failed){notify(failed);return}
    const project=repos.get(row?.group);
    if(row&&!project?.members.includes(row)){notify('Worktree no longer available. Refresh the repository.');return}
    form.reset();
    pin=!!preferred;
    $('baseChoice').open=false;
    $('sliceError').textContent='';
    const allowed=groups.length&&!newStory;
    $('storyChoice').hidden=!allowed;
    choose.replaceChildren(...groups.map(g=>option(g.id,g.title)),option('','Create a new story…'));
    choose.value=owner||(allowed?groups[0].id:'');
    const projects=repos.all();
    const last=groups.find(g=>g.id===owner)?.slices.at(-1);
    const initial=project||repos.get(last?.group)||(projects.length===1?projects[0]:null);
    $('sliceRepoField').hidden=projects.length===1&&!!project;
    const byName=new Map();
    for(const repo of projects)byName.set(repo.name,(byName.get(repo.name)||0)+1);
    const choices=projects.map(repo=>{
      const entry=option(repo.id,byName.get(repo.name)>1?repo.location:repo.name);
      entry.title=repo.location;
      return entry;
    });
    if(!initial)choices.unshift(option('','Choose a repository…'));
    repository.replaceChildren(...choices);
    repository.value=initial?.id||'';
    text($('sliceDialogTitle'),allowed?'Add to story':'New story');
    dialog.showModal();
    chooseProject(row,preferred,last);
    (choose.value?row?choose:repository:$('storyName')).focus();
  }

  async function chooseProject(row=null,preferred=null,last=null){
    const group=repository.value,load=++commitLoad;
    const current=()=>dialog.open&&load===commitLoad&&repository.value===group;
    sourcesById.clear();
    tree.replaceChildren(option('',group?'Finding worktrees…':'Choose a repository first'));
    tree.disabled=$('saveSlice').disabled=$('useLive').disabled=$('useCommit').disabled=true;
    $('sliceLocation').textContent=$('sliceLocation').title=$('sliceError').textContent='';
    $('sliceHint').textContent='';
    source();
    $('customCommitField').hidden=$('baseChoice').hidden=true;
    $('commitSelect').replaceChildren();
    $('baseSelect').replaceChildren();
    if(!group)return;
    let members;
    try{
      const known=row&&repos.get(group).members;
      // A displayed branch can already open a diff while Git resolves its
      // commit. A Story must start from a confirmed baseline.
      members=known&&!known.some(item=>item.pendingTip)?known:await projectTrees(group,true);
    }catch{/* Offer another selection without losing the story name. */}
    if(!current())return;
    if(!members?.length){
      tree.replaceChildren(option('','No worktrees available'));
      text($('sliceError'),'Could not load this repository. Choose another or refresh the list.');
      return;
    }
    const sources=[...members].sort((a,b)=>Number(b.summary?.state==='changed')-Number(a.summary?.state==='changed')||
      a.label.localeCompare(b.label));
    for(const {id,label,binding,location,oid,subject} of sources)
      sourcesById.set(id,{label,binding,location,oid,subject});
    const caption=r=>[r.label,r.oid.slice(0,8)].filter(Boolean).join(' · ');
    const counts=new Map();
    for(const r of sources)counts.set(caption(r),(counts.get(caption(r))||0)+1);
    tree.replaceChildren(...sources.map(r=>{
      const text=caption(r);
      const entry=option(r.id,counts.get(text)>1?text+' · '+r.location:text);
      entry.title=r.location;
      return entry;
    }));
    const selected=row||sources.find(r=>r.binding===last?.branch);
    if(selected&&sourcesById.has(selected.id)){
      tree.value=selected.id;
      sourcesById.get(selected.id).preferred=preferred;
    }
    tree.disabled=$('saveSlice').disabled=$('useLive').disabled=$('useCommit').disabled=false;
    $('baseChoice').hidden=false;
    commits(true);
  }
  $('newStory').onclick=()=>add(null,null,true);
  repository.onchange=()=>chooseProject();
  choose.onchange=source;
  tree.onchange=()=>commits(true);
  $('useLive').onclick=()=>{if(pin){pin=false;commits()}};
  $('useCommit').onclick=()=>{if(!pin){pin=true;commits()}};
  $('baseChoice').ontoggle=()=>{if(dialog.open)commits()};
  $('baseSelect').onchange=$('commitSelect').onchange=source;
  form.onsubmit=async e=>{
    e.preventDefault();
    const row=sourcesById.get(tree.value);
    if(!row||$('saveSlice').disabled)return;
    const command={action:'add',tree:tree.value,story:choose.value||null,
      displayed:pin?null:{head:row.oid,branch:row.binding},
      title:choose.value?null:$('storyName').value.trim(),name:$('sliceLabel').value.trim()||null,
      commit:pin?selectedRevision($('commitSelect'),$('sliceCommit')):null,
      base:$('baseChoice').open?selectedRevision($('baseSelect'),$('sliceBase')):null};
    if(pin&&!command.commit||command.base===''){text($('sliceError'),'Enter a commit ID or revision.');return}
    $('saveSlice').disabled=true;
    try{
      const result=await change(command);
      if(!dialog.open)return;
      dialog.close();
      closed.delete(result.story);
      showList();
      filter('');
      const item=items.get(result.id);
      item?.node.focus({preventScroll:true});
      item?.node.scrollIntoView({block:'nearest'});
      if(item)notify(result.added?'Added to '+item.owner.title:'Already in '+item.owner.title);
    }catch(error){text($('sliceError'),error.message)}
    finally{$('saveSlice').disabled=false}
  };

  const editBase=$('editBase'),editCommit=$('editCommit');
  function editFields(){
    customField(editBase,$('editBaseRevision'),!!editing.slice);
    customField(editCommit,$('editCommitRevision'),!!editing.tip);
  }
  editBase.onchange=editCommit.onchange=editFields;
  async function editRevisions(item){
    const visit=++commitLoad;
    const automatic=item.tip?'First parent of ending commit':item.initial?'Empty tree':'';
    revisions(editBase,[],item.initial?'':item.baseline,automatic);
    if(item.tip)revisions(editCommit,[],item.tip);
    const hint=item.tip?'':('Ends at the live worktree on '+(item.branch||'detached HEAD')+'.');
    text($('editComparisonHint'),[hint,item.reviewed?'Changing commits clears the reviewed mark.':''].filter(Boolean).join(' '));
    try{
      const history=await request('stories/commits/'+item.id);
      if(visit!==commitLoad||editing!==item||!editor.open||!history?.length)return;
      revisions(editBase,history,editBase.value,automatic);
      if(item.tip)revisions(editCommit,history,editCommit.value);
    }catch{
      if(visit===commitLoad&&editor.open)text($('editComparisonHint'),'History unavailable. You can still enter a local revision.');
    }
  }
  function editItem(item,focus=null){
    editing=item;
    text($('editHeading'),item.slice?'Edit slice':'Edit story');
    $('editStoryTitle').value=item.title;
    $('positionField').hidden=!item.slice;
    editBase.parentElement.hidden=$('editComparisonHint').hidden=!item.slice;
    editCommit.parentElement.hidden=!item.tip;
    $('editBaseRevision').value=$('editCommitRevision').value='';
    if(item.slice){
      $('slicePosition').replaceChildren(...item.owner.slices.map((_,n)=>option(String(n+1),String(n+1))));
      $('slicePosition').value=String(item.owner.slices.indexOf(item)+1);
      editRevisions(item);
    }
    editFields();
    text($('removeStoryItem'),item.slice?'Remove slice':'Delete story');
    $('removeWarning').hidden=true;
    $('editStoryError').textContent='';
    editor.showModal();
    if(focus)$(focus).focus();
    else $('editStoryTitle').select();
  }
  $('storyEditForm').onsubmit=async e=>{
    e.preventDefault();
    const item=editing,position=Number($('slicePosition').value);
    const title=$('editStoryTitle').value.trim();
    const base=item.slice?selectedRevision(editBase,$('editBaseRevision')):null;
    const commit=item.tip?selectedRevision(editCommit,$('editCommitRevision')):null;
    if(base===''||commit===''){text($('editStoryError'),'Enter a commit ID or revision.');return}
    // Send only the fields the user changed. Another window can rename or
    // reorder this slice while the commit picker is open.
    const value={};
    if(title!==item.title)value.title=title;
    if(item.slice&&position!==item.owner.slices.indexOf(item)+1)value.position=position;
    if(item.slice&&(base!==(item.initial?null:item.baseline)||commit!==item.tip)){
      value.comparison={base,commit,original:[item.baseline,item.tip]};
    }
    $('saveStoryEdit').disabled=true;
    try{
      if(!Object.keys(value).length)editor.close();
      else if(item.slice)await change({action:'edit-slice',id:item.id,value},editor);
      else await change({action:'rename-story',id:item.id,value:title},editor);
      if(readKey())$('sliceKind').focus();
      else if(item.slice)items.get(item.id)?.node.focus();
      else groups.find(group=>group.id===item.id)?.toggle.focus();
    }catch(error){text($('editStoryError'),error.message)}
    finally{$('saveStoryEdit').disabled=false}
  };
  function deleteStory(story){
    const {id,title}=story,count=story.slices.length;
    const scope=count===1?'1 slice':'all '+count+' slices';
    text($('deleteStoryTitle'),'Delete “'+title+'”?');
    text($('deleteStoryHint'),(count?'This removes '+scope+' from PeekCub. ':'')+'Your files and Git commits stay in place.');
    $('deleteStoryError').textContent='';
    confirmDelete.disabled=false;
    confirmDelete.onclick=async function submit(){
      const index=groups.filter(g=>!g.node.hidden).indexOf(story);
      confirmDelete.disabled=true;
      try{
        await change({action:'delete-story',id,value:{title,count}});
        if(confirmDelete.onclick!==submit||!deletion.open)return;
        deletion.close();
        if(editor.open&&editing===story)editor.close();
        const remaining=groups.filter(g=>!g.node.hidden);
        const adjacent=remaining[index]||remaining.at(-1);
        const fallback=query||$('newStory').disabled?$('searchReviews'):$('newStory');
        (adjacent?.toggle||fallback).focus();
        notify('Story deleted');
      }catch(error){
        if(confirmDelete.onclick!==submit||!deletion.open)return;
        text($('deleteStoryError'),error.message);
        confirmDelete.disabled=false;
      }
    };
    deletion.showModal();
  }
  deletion.onclose=()=>{if(!deletion.open)confirmDelete.onclick=null};
  $('removeStoryItem').onclick=async()=>{
    const warning=$('removeWarning'),item=editing;
    if(!item.slice)return deleteStory(item);
    if(warning.hidden){
      warning.hidden=false;
      text(warning,'Remove this slice from the story? Git files and commits stay in place.');
      text($('removeStoryItem'),'Confirm removal');
      return;
    }
    try{
      await change({action:'remove',id:item.id});
      editor.close();
      notify('Slice removed');
    }catch(error){text($('editStoryError'),error.message)}
  };

  function reviewState(row){
    const summary=row.summary;
    review.disabled=!row.version||row.scope!=='saved'||summary?.state!=='changed'||summary.skipped;
    review.title=row.scope!=='saved'?'Choose All changes to review the whole slice':
      summary?.skipped?'Resolve blocked files before marking this slice':'Mark this entire slice reviewed';
    review.setAttribute('aria-pressed',String(row.reviewed));
  }
  function bar(row){
    $('storyBar').hidden=!row?.slice;
    if(!row?.slice)return;
    const group=row.owner,index=group.slices.indexOf(row);
    text($('readingStory'),group.title);
    $('readingStory').title=group.title;
    if(jumpDirty){
      jump.replaceChildren(...groups.filter(g=>g.slices.length).map(g=>{
        const section=el('optgroup');
        section.label=g.title;
        section.append(...g.slices.map((s,n)=>option(s.id,(n+1)+'. '+s.title)));
        return section;
      }));
      jumpDirty=false;
    }
    if(jump.value!==row.id)jump.value=row.id;
    jump.title=group.title+' · '+row.title+'\nSwitch slices or stories';
    text($('sliceKind').firstElementChild,row.tip?'Commit':'Live worktree');
    $('sliceKind').dataset.type=row.tip?'commit':'live';
    text($('sliceIndex'),(index+1)+' / '+group.slices.length);
    $('prevSlice').disabled=index===0;
    $('nextSlice').disabled=index===group.slices.length-1;
    reviewState(row);
    document.title=row.title+' · '+group.title+' · PeekCub';
  }
  function sync(row,summary){
    if(!row.slice)return;
    if(row.scope==='saved'){
      row.summary=summary;
      row.checked=0;
      paintSummary(row);
    }
    if('reviewed' in summary&&row.reviewed!==!!summary.reviewed){
      row.reviewed=row.record.reviewed=!!summary.reviewed;
      row.owner.stamp=null;
      describeSlice(row,row.owner.slices.indexOf(row));
      progress(row.owner);
    }
    reviewState(row);
  }
  function step(by){
    const row=active(),group=row.owner.slices;
    const next=group[group.indexOf(row)+by];
    if(next)open(next);
  }
  $('prevSlice').onclick=()=>step(-1);
  $('nextSlice').onclick=()=>step(1);
  $('sliceKind').onclick=()=>editItem(active(),'editBase');
  jump.onchange=()=>{if(items.has(jump.value))open(items.get(jump.value))};
  review.onclick=async()=>{
    const row=active();
    if(!row?.version)return;
    review.disabled=true;
    try{await change({action:'review',id:row.id,value:row.reviewed?null:row.version})}
    catch(err){notify(err.message)}
    finally{if(readKey()===row.id)reviewState(row)}
  };
  return {add,filter,refresh,pollIndex,refreshLiveCount,bar,sync,revision,get:id=>items.get(id),
    results:()=>list.querySelectorAll('.storyCard:not([hidden]) .storyRows:not([hidden]) .sliceLine:not([hidden]) .sliceOpen')};
}
